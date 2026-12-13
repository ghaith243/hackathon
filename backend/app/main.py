"""Backend Rafik : endpoint WebSocket /ws, salles par course, déclencheurs de démo.

Le premier message d'une connexion doit être `join` (contrat v1 : course_id + rôle). Ensuite, chaque
message est validé avec le contrat (app/protocol.py) puis traité par `handle_message` : il est publié sur le
bus d'événements quand il en produit un (déclaration du chauffeur, choc), puis relayé aux autres clients
de la salle. Les agents viendront se brancher à cet endroit.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass

import os
from collections.abc import Mapping

from fastapi import FastAPI, Header, HTTPException, Request, WebSocket
from fastapi.responses import HTMLResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, ValidationError

from .agents.journal import DecisionJournal
from .agents.orchestrator import Orchestrator
from .core.events import (
    DistressReceivedEvent,
    DriverDeclaredEvent,
    Event,
    EventBus,
    PassengerAnsweredEvent,
    ShockSuspectedEvent,
)
from .core.escalation import Link
from .core.ride import RideRegistry, UnknownRide
from .assembly import (
    ORCHESTRATED_MESSAGE_TYPES,
    Orchestration,
    SafetyAgents,
    build_app_concierge,
    build_orchestration,
    build_safety_agents,
)
from .agents.llm.base import LLMClient
from .agents.orchestrator import Worker
from .agents.speech import SpeechService
from .agents.speech_routes import speech_router
from .agents.demo_room import demo_room_router
from .core.envfile import load_env_file
from .core.pairing import PairingError, PairingService
from .core.rooms import Connection, RoomManager
from .core.store import Store
from .core.sharing import ShareMode, ShareSettings as ShareState, SharingPolicy
from .geo.approach import ApproachTracker
from .demo_watch import DemoWatch
from .geo.demo import DemoController, DemoOptions, DemoScenario
from .geo.filtering import Verdict
from .geo.live import LiveGeo
from .geo.providers import get_provider
from .geo.routing import RoutePlanner
from .nlu.concierge import PassengerChannel, wire_concierge
from .nlu.config import build_pipeline, build_stt, load_gateway
from .nlu.routes import Dispatch, voice_router
from .nlu.stt.base import SpeechToText
from .platforms.simulator import SimulatorPlatform
from .safety.config import SafetySettings, load_settings
from .safety.guard import EmergencyGuard
from .safety.operator import OperatorChannel
from .safety.supervisor import SafetySupervisor
from .protocol import (
    MAX_MESSAGE_BYTES,
    PROTOCOL_VERSION,
    ROLE_PERMISSIONS,
    AnyClientMessage,
    DemoTrigger,
    ContactCode,
    ContactCodeRequest,
    ContactRevoke,
    Distress,
    DriverDeclaration,
    EscalationAck,
    ErrorCode,
    ErrorMessage,
    Ident,
    ImpactHint,
    Join,
    Joined,
    PassengerAnswer,
    Position,
    RideConfirm,
    Role,
    RideState,
    ShareSettings,
    Spoken,
    UserRequest,
    dump,
    parse_client_message,
)

def _show_rafik_logs() -> None:
    """Affiche les journaux `rafik.*` (INFO et plus) dans la console du serveur.

    Sans cela, uvicorn n'affiche que ses propres journaux : « persistance PostgreSQL active » ou « 1 course restaurée »
    resteraient invisibles et on croirait la base non lue. N'ajoute un affichage qu'une fois, et seulement si
    personne n'en a configuré un (les tests et un `logging.basicConfig` externe restent maîtres). Jamais de
    mot de passe dans ces messages (cf. core/pg_store.py)."""
    base = logging.getLogger("rafik")
    if base.handlers or logging.getLogger().handlers:
        return
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(levelname)s:     [%(name)s] %(message)s"))
    base.addHandler(handler)
    base.setLevel(logging.INFO)


_show_rafik_logs()
logger = logging.getLogger("rafik.ws")

# Au-dessus de cette accélération, un `impact_hint` devient un événement `ShockSuspectedEvent`.
# VALEUR PROVISOIRE, non tirée d'une source : valeur de repli si `config/safety.json` est absent (cf. safety/config.py).
DEFAULT_SHOCK_THRESHOLD_G = 3.0

JOIN_TIMEOUT_S = 10  # délai pour envoyer `join` avant fermeture de la connexion
WS_POLICY_VIOLATION = 1008  # code de fermeture WebSocket standard : « message non conforme à la politique »


class _Closed(Exception):
    """Le client a fermé la connexion."""


async def _read_text(ws: WebSocket) -> str | None:
    """Prochaine trame texte ; None pour une trame binaire ; _Closed si le client est parti."""
    frame = await ws.receive()
    if frame["type"] == "websocket.disconnect":
        raise _Closed
    return frame.get("text")


def _error(code: ErrorCode, message: str, detail: str | None = None) -> ErrorMessage:
    return ErrorMessage(code=code, message=message, detail=detail)


def _summarize(exc: ValidationError) -> str:
    """Les 3 premiers champs fautifs, sans jamais recopier la valeur reçue (audio, position…)."""
    errors = exc.errors(include_input=False, include_url=False, include_context=False)[:3]
    return "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in errors)


def _parse(raw: str | None) -> AnyClientMessage | ErrorMessage:
    """Valide une trame avec le contrat. Retourne le message, ou l'`error` à renvoyer."""
    if raw is None:
        return _error("invalid_message", "Les trames binaires ne sont pas supportées")
    if len(raw.encode()) > MAX_MESSAGE_BYTES:
        return _error("payload_too_large", "Message trop volumineux")
    try:
        return parse_client_message(raw)
    except ValidationError as exc:
        if any(e["type"] == "json_invalid" for e in exc.errors()):
            return _error("invalid_json", "JSON mal formé")
        return _error("invalid_message", "Message invalide", _summarize(exc))


async def _reject_and_close(ws: WebSocket, error: ErrorMessage) -> None:
    """Explique le refus au client, puis ferme proprement (la socket a pu partir entre-temps)."""
    try:
        await ws.send_text(dump(error))
        await ws.close(code=WS_POLICY_VIOLATION)
    except Exception:  # noqa: BLE001 — déjà fermée : rien à faire
        pass


class PairingBody(BaseModel):
    code: str = Field(max_length=16)
    contact_id: Ident  # identifiant fixe du téléphone du proche (le même d'une course à l'autre)
    name: str | None = Field(default=None, max_length=80)


@dataclass
class AppContext:
    """Les services partagés par toutes les connexions."""

    rooms: RoomManager
    bus: EventBus
    rides: RideRegistry
    shock_threshold_g: float = DEFAULT_SHOCK_THRESHOLD_G
    demos: DemoController | None = None  # None : démo désactivée
    safety: SafetySupervisor | None = None  # None : superviseur de sûreté non démarré (tests)
    approach: ApproachTracker | None = None  # positions du chauffeur -> driver_approaching
    guard: EmergencyGuard | None = None  # garde d'urgence (mots-clés), appliquée avant tout relais
    sharing: SharingPolicy | None = None  # ce que le proche a le droit de recevoir
    operator: OperatorChannel | None = None  # file d'incidents de l'opérateur humain (N4)
    live_geo: LiveGeo | None = None  # positions d'un vrai téléphone de chauffeur : filtre GPS puis moniteur d'écart
    platform: SimulatorPlatform | None = None  # toute commande de course passe par une plateforme (A-13)
    pairing: PairingService | None = None  # lien permanent passager ↔ proche (A-14) ; None : le rôle proche n'exige rien
    orchestrator: Orchestrator | None = None  # UN seul orchestrateur : concierge seul, ou tous les agents (agents=True)
    orchestration: Orchestration | None = None  # le détail quand tous les agents sont branchés (None : concierge seul)
    passenger_channel: PassengerChannel | None = None


def events_for_message(ride_id: str, msg: AnyClientMessage, shock_threshold_g: float) -> list[Event]:
    """Événements du bus produits par un message client. Même chemin pour un vrai téléphone et pour la démo.

    Le message dit un FAIT (le chauffeur déclare une panne, le capteur a mesuré N g) ; l'événement est ce que
    les services écoutent. Un choc sous le seuil reste un simple message relayé.
    """
    if isinstance(msg, DriverDeclaration):
        return [DriverDeclaredEvent(ride_id=ride_id, kind=msg.kind, details=msg.details)]
    if isinstance(msg, ImpactHint) and msg.magnitude_g >= shock_threshold_g:
        return [ShockSuspectedEvent(ride_id=ride_id, at=msg.ts, magnitude_g=msg.magnitude_g)]
    if isinstance(msg, PassengerAnswer) and msg.sender_role == Role.PASSENGER:
        return [PassengerAnsweredEvent(ride_id=ride_id, question_id=msg.question_id, choice_id=msg.choice_id, text=msg.text)]
    return []


async def handle_message(ctx: AppContext, conn: Connection, msg: AnyClientMessage, *, relay: bool = True) -> None:
    """Ce qui se passe quand un message valide (et autorisé) arrive.

    1. `demo_trigger` : commande, traitée à part et jamais relayée ;
    2. sinon : événements éventuels publiés sur le bus, puis relais aux autres clients de la salle.
    Les demandes de course sont également transmises au concierge après la garde d'urgence.
    """
    msg.sender_role = conn.role  # on ne fait jamais confiance au client pour dire qui il est
    _close_answered_question(ctx, conn, msg)
    if isinstance(msg, DemoTrigger):
        await _handle_demo_trigger(ctx, conn, msg)
        return
    if isinstance(msg, Distress):
        await _handle_distress(ctx, conn, msg)
        return  # JAMAIS relayée : le chauffeur ne doit pas apprendre qu'une alerte silencieuse a été lancée
    if isinstance(msg, ShareSettings):
        _handle_share_settings(ctx, conn, msg)
        return  # le réglage ne concerne que le serveur
    if isinstance(msg, ContactCodeRequest):
        await _handle_contact_code_request(ctx, conn, msg)
        return  # le code ne va qu'au passager : jamais relayé
    if isinstance(msg, ContactRevoke):
        await _handle_contact_revoke(ctx, conn)
        return
    if isinstance(msg, EscalationAck):
        await _handle_escalation_ack(ctx, conn, msg)
        return
    if ctx.guard is not None and await _handle_help_keyword(ctx, conn, msg):
        return  # un appel à l'aide dit à voix haute ou écrit est traité comme une détresse silencieuse : jamais relayé
    await _route_to_agents(ctx, conn, msg)
    if isinstance(msg, Position) and conn.role == Role.DRIVER and not await _ingest_driver_position(ctx, conn, msg):
        return  # position rejetée par le filtre GPS : ni relayée ni utilisée (A-12)
    for event in events_for_message(conn.ride_id, msg, ctx.shock_threshold_g):
        try:
            await ctx.bus.publish(event)
        except Exception:  # noqa: BLE001 — le relais à la salle ne dépend pas du bus
            logger.exception("publication de %s en échec (ride=%s)", event.type, conn.ride_id)
    if relay:
        await _relay(ctx, conn, msg)


def _relay_roles(conn: Connection, msg: AnyClientMessage) -> frozenset[Role] | None:
    """Qui peut recevoir la copie d'un message client. None = toute la salle (comportement d'origine).

    - Texte libre du PROCHE : il s'adresse au copilote, jamais relayé (ni au passager, ni au chauffeur).
    - Réponse du PASSAGER à une question (bouton ou voix avec `reply_to`) : jamais au chauffeur. Si le danger vient
      de lui, il ne doit pas apprendre que le passager a demandé de l'aide. Le proche la reçoit (filtre de partage).
    """
    if conn.role == Role.TRUSTED_CONTACT and isinstance(msg, UserRequest):
        return frozenset()
    if conn.role == Role.PASSENGER and (
        isinstance(msg, PassengerAnswer) or (isinstance(msg, UserRequest) and msg.reply_to is not None)
    ):
        return frozenset({Role.TRUSTED_CONTACT})
    return None


async def _relay(ctx: AppContext, conn: Connection, msg: AnyClientMessage) -> None:
    roles = _relay_roles(conn, msg)
    if roles is None:
        await ctx.rooms.broadcast(conn.ride_id, msg, exclude=conn)
        return
    for role in roles:
        await ctx.rooms.send_to_role(conn.ride_id, role, msg, exclude=conn)


async def _route_to_agents(ctx: AppContext, conn: Connection, msg: AnyClientMessage) -> None:
    """Donne à l'orchestrateur les messages qu'il sait router, avec le RÔLE DE LA CONNEXION (jamais celui déclaré).

    Concierge seul (agents=False) : seuls les messages du PASSAGER lui sont transmis. Tous les agents (agents=True) :
    chaque rôle, car le copilote du proche et le gardien lisent aussi les messages (table de routage de B).
    L'agent tourne dans sa propre tâche : on n'attend rien ici, le WebSocket n'est jamais bloqué par un agent ou un LLM.
    Un échec est journalisé et ne coupe ni le relais ni la connexion."""
    if ctx.orchestrator is None:
        return
    if conn.role == Role.PASSENGER and isinstance(msg, Position) and ctx.passenger_channel is not None:
        ctx.passenger_channel.update_position(conn.ride_id, msg)
    if msg.type not in ORCHESTRATED_MESSAGE_TYPES or (ctx.orchestration is None and conn.role != Role.PASSENGER):
        return
    try:
        await ctx.orchestrator.handle_message(conn.ride_id, conn.role.value, msg)
    except Exception:  # noqa: BLE001
        logger.exception("orchestrateur en échec (ride=%s, %s)", conn.ride_id, msg.type)


def _close_answered_question(ctx: AppContext, conn: Connection, msg: AnyClientMessage) -> None:
    """Le passager répond à une question du gardien : elle ne sera plus rejouée à une reconnexion.

    Seul le PASSAGER ferme la question : `user_request` est permis à tous les rôles, et un chauffeur ne doit
    pas pouvoir faire disparaître la question posée au passager. Fermer la question n'arrête aucune escalade.
    """
    if conn.role != Role.PASSENGER:
        return
    if isinstance(msg, PassengerAnswer):
        ctx.rooms.answer_question(conn.ride_id, msg.question_id)
    elif isinstance(msg, UserRequest) and msg.reply_to is not None:
        ctx.rooms.answer_question(conn.ride_id, msg.reply_to)


def _welcome(ctx: AppContext, conn: Connection) -> list[BaseModel]:
    """Accueil d'une connexion : `joined`, puis de quoi reprendre une course commencée (A-10).

    Ordre : joined, ride_state, vehicle_position, alertes (proche), question du gardien (passager).
    Synchrone : l'instantané est cohérent. Course inconnue ou jamais changée : `joined` seul.
    """
    try:
        state = ctx.rides.get(conn.ride_id).state
    except UnknownRide:
        state = RideState.REQUESTED
    messages: list[BaseModel] = [Joined(course_id=conn.ride_id, role=conn.role, state=state)]
    last_change = ctx.rides.last_change(conn.ride_id)
    if last_change is not None:
        messages.append(last_change)  # sérialisé aussitôt : aucune copie utile
    messages.extend(ctx.rooms.resume_messages(conn.ride_id, conn.role))
    return messages


async def _handle_distress(ctx: AppContext, conn: Connection, msg: Distress) -> None:
    """Bouton d'urgence : publie `distress_received` sur le bus, sans aucun écho ni relais.

    Sans position dans le message, on prend la dernière position connue du véhicule. Rien n'est renvoyé au
    passager (alerte silencieuse) : le contrat v1 n'a pas d'accusé. Le contenu n'est jamais journalisé.
    """
    lat, lon = msg.lat, msg.lon
    if lat is None or lon is None:
        last = ctx.rooms.last_position(conn.ride_id)
        lat, lon = (last.lat, last.lon) if last is not None else (None, None)
    logger.warning("distress reçue ride=%s", conn.ride_id)
    try:
        await ctx.bus.publish(DistressReceivedEvent(ride_id=conn.ride_id, lat=lat, lon=lon))
    except Exception:  # noqa: BLE001 — l'échec ne doit pas couper la connexion, mais il doit se voir
        logger.exception("publication de distress_received en échec (ride=%s)", conn.ride_id)


async def _handle_contact_code_request(ctx: AppContext, conn: Connection, msg: ContactCodeRequest) -> None:
    """Le passager veut donner un code à son proche. Réponse : `contact_code`, à lui seul. Jamais journalisé en clair."""
    if ctx.pairing is None:
        await ctx.rooms.send_to(conn, _error("forbidden", "L'appariement du proche n'est pas activé sur ce serveur"))
        return
    if conn.user_id is None:
        await ctx.rooms.send_to(conn, _error("forbidden", "Identité du passager inconnue"))
        return
    issued = ctx.pairing.issue(conn.user_id, renew=msg.renew)
    await ctx.rooms.send_to(conn, ContactCode(code=issued.code, expires_in_s=issued.expires_in_s))


async def _handle_contact_revoke(ctx: AppContext, conn: Connection) -> None:
    """Le passager retire ses proches : jetons annulés, connexions déjà ouvertes fermées, confirmation vocale."""
    if ctx.pairing is None or conn.user_id is None:
        await ctx.rooms.send_to(conn, _error("forbidden", "L'appariement du proche n'est pas activé sur ce serveur"))
        return
    count = ctx.pairing.revoke_all(conn.user_id)
    for ride in ctx.pairing.owned_rides(conn.user_id):
        await ctx.rooms.evict(ride, Role.TRUSTED_CONTACT)
    text = "Vos proches de confiance ont été retirés." if count else "Aucun proche n'était lié."
    await ctx.rooms.send_to(conn, Spoken(phrase_id="contact_revoked", text=text))


def _handle_share_settings(ctx: AppContext, conn: Connection, msg: ShareSettings) -> None:
    """Réglage de partage du passager (A-13). Inscrit au journal par `SharingPolicy`. Rien n'est renvoyé."""
    if ctx.sharing is None:
        return
    ctx.sharing.set(conn.ride_id, ShareState(mode=ShareMode(msg.mode), share_position=msg.share_position), by=conn.role.value)


async def _handle_escalation_ack(ctx: AppContext, conn: Connection, msg: EscalationAck) -> None:
    """Accusé du chauffeur (N2) ou du proche (N3) : transmis au superviseur, jamais relayé."""
    if ctx.safety is None:
        return
    link = Link.DRIVER if conn.role == Role.DRIVER else Link.TRUSTED_CONTACT
    try:
        await ctx.safety.acknowledge(conn.ride_id, link, false_alarm=msg.false_alarm)
    except Exception:  # noqa: BLE001 — un accusé raté ne coupe pas la connexion
        logger.exception("accusé d'escalade en échec (ride=%s)", conn.ride_id)


async def _handle_help_keyword(ctx: AppContext, conn: Connection, msg: AnyClientMessage) -> bool:
    """Mot-clé d'aide dans un texte du PASSAGER : détresse silencieuse sur le bus. Retourne True si le message est consommé."""
    if conn.role != Role.PASSENGER or not isinstance(msg, (UserRequest, PassengerAnswer)):
        return False
    urgency = ctx.guard.check_message(conn.ride_id, conn.role, msg)  # type: ignore[union-attr]
    if urgency is None or urgency.kind != "help_keyword":
        return False
    last = ctx.rooms.last_position(conn.ride_id)
    logger.warning("appel à l'aide détecté ride=%s", conn.ride_id)  # jamais le texte
    try:
        await ctx.bus.publish(
            DistressReceivedEvent(
                ride_id=conn.ride_id, lat=None if last is None else last.lat, lon=None if last is None else last.lon
            )
        )
    except Exception:  # noqa: BLE001
        logger.exception("publication de distress_received en échec (ride=%s)", conn.ride_id)
    return True


async def _ingest_driver_position(ctx: AppContext, conn: Connection, msg: Position) -> bool:
    """Position d'un vrai téléphone de chauffeur : filtre GPS, puis moniteur d'écart et approche.

    Retourne True si la position doit être relayée à la salle (comme avant), False si le filtre l'écarte : un point
    imprécis ou un saut isolé ne déclenche ni écart ni approche et n'est pas montré au passager (A-12).
    Un échec ici ne coupe jamais le relais (on relaie alors comme avant)."""
    try:
        if ctx.live_geo is not None:
            verdict = await ctx.live_geo.ingest(
                conn.ride_id, msg.lat, msg.lon, msg.ts, speed_mps=msg.speed_mps, heading_deg=msg.heading_deg, accuracy_m=msg.accuracy_m
            )
            if verdict is not Verdict.ACCEPTED:
                return False
        if ctx.approach is not None:
            await ctx.approach.ingest(conn.ride_id, msg.lat, msg.lon, msg.ts)
    except Exception:  # noqa: BLE001
        logger.exception("traitement de la position du chauffeur en échec (ride=%s)", conn.ride_id)
    return True


async def _handle_demo_trigger(ctx: AppContext, conn: Connection, msg: DemoTrigger) -> None:
    if ctx.demos is None:
        await ctx.rooms.send_to(conn, _error("forbidden", "La démo est désactivée sur ce serveur"))
        return
    try:
        await ctx.demos.trigger(conn.ride_id, DemoScenario(msg.scenario))
    except Exception as exc:  # noqa: BLE001 — une démo ratée ne doit pas couper la connexion
        logger.error("scénario de démo %s en échec (%s) ride=%s", msg.scenario, type(exc).__name__, conn.ride_id)
        await ctx.rooms.send_to(conn, _error("invalid_message", "Scénario de démo impossible"))


class _NullSocket:
    """Socket de la connexion virtuelle de la démo : elle n'est dans aucune salle, on n'y écrit jamais."""

    async def send_text(self, data: str) -> None:
        return None


def _make_injector(ctx: AppContext):
    """Fonction donnée à la démo : envoie un message client au nom d'un rôle, par `handle_message`."""

    async def inject(ride_id: str, role: Role, msg: AnyClientMessage) -> None:
        if role not in ROLE_PERMISSIONS[msg.type]:  # mêmes droits qu'un vrai client
            raise PermissionError(f"le rôle {role} ne peut pas envoyer {msg.type}")
        await handle_message(ctx, Connection(ws=_NullSocket(), ride_id=ride_id, role=role), msg)

    return inject


async def serve_connection(ws: WebSocket, ctx: AppContext) -> None:
    rooms = ctx.rooms
    await ws.accept()

    # --- 1. Le premier message doit être un `join` valide, reçu dans les temps ---
    try:
        first = _parse(await asyncio.wait_for(_read_text(ws), JOIN_TIMEOUT_S))
    except asyncio.TimeoutError:
        await _reject_and_close(ws, _error("not_joined", f"join attendu dans les {JOIN_TIMEOUT_S} secondes"))
        return
    except _Closed:
        return

    if isinstance(first, ErrorMessage):
        await _reject_and_close(ws, first)
        return
    if not isinstance(first, Join):
        await _reject_and_close(ws, _error("not_joined", "Envoyez d'abord un message join"))
        return
    if first.protocol_version != PROTOCOL_VERSION:
        await _reject_and_close(
            ws, _error("unsupported_version", f"Version supportée : {PROTOCOL_VERSION}")
        )
        return

    # Lien permanent (A-14) : le proche ne rejoint que les courses de SON passager, avec le jeton remis à l'appariement.
    if first.role == Role.TRUSTED_CONTACT and ctx.pairing is not None and not ctx.pairing.verify(first.course_id, first.pair_token):
        await _reject_and_close(
            ws, _error("forbidden", "Vous n'êtes pas lié à cette course : demandez un code à votre proche")
        )
        return
    if first.role == Role.PASSENGER and ctx.pairing is not None:
        ctx.pairing.note_passenger(first.course_id, first.user_id)  # ses proches liés pourront rejoindre cette course

    # Une salle par course (`course_id` dans le contrat v1, `ride_id` dans le vocabulaire des salles).
    conn = Connection(ws=ws, ride_id=first.course_id, role=first.role, user_id=first.user_id)
    try:
        logger.info("join ride=%s role=%s", conn.ride_id, conn.role)
        # Inscription + accueil (joined, puis reprise de la course) sous le verrou d'envoi de la connexion.
        if not await rooms.join_with_welcome(conn, lambda: _welcome(ctx, conn)):
            return

        # --- 2. Boucle de réception : une erreur renvoie `error` mais ne coupe pas la connexion ---
        while True:
            msg = _parse(await _read_text(ws))
            if isinstance(msg, ErrorMessage):
                await rooms.send_to(conn, msg)
            elif isinstance(msg, Join):
                await rooms.send_to(conn, _error("already_joined", "Cette connexion a déjà rejoint une course"))
            elif conn.role not in ROLE_PERMISSIONS[msg.type]:
                await rooms.send_to(
                    conn, _error("forbidden", f"Le rôle {conn.role} ne peut pas envoyer {msg.type}")
                )
            else:
                logger.info("message type=%s ride=%s", msg.type, conn.ride_id)  # jamais le contenu
                await handle_message(ctx, conn, msg)
    except _Closed:
        pass  # déconnexion normale
    finally:
        # Couvre déconnexion normale, coupure réseau et erreur imprévue : la salle reste saine.
        rooms.leave(conn)
        if conn.role == Role.PASSENGER and ctx.passenger_channel is not None:
            ctx.passenger_channel.drop_position_if_disconnected(conn.ride_id)


def create_app(
    rooms: RoomManager | None = None,
    bus: EventBus | None = None,
    demo: DemoOptions | None = None,
    shock_threshold_g: float | None = None,
    safety: bool = True,
    settings: SafetySettings | None = None,
    store: Store | None = None,
    agents: bool = False,
    llm: LLMClient | None = None,
    workers: Mapping[str, Worker] | None = None,
    pairing: bool = False,
    *,
    voice_engine: SpeechToText | None = None,
    dispatch_voice: Dispatch | None = None,
    concierge_journal: DecisionJournal | None = None,
    speech_service: SpeechService | None = None,
    speech_prewarm: bool = True,
) -> FastAPI:
    """Fabrique : chaque test peut avoir son application, ses salles et son bus. `app` ci-dessous sert à uvicorn.

    `demo` : options des déclencheurs de démo (par défaut lues dans l'environnement : RAFIK_DEMO, RAFIK_DEMO_SPEED).
    `safety` : démarre le superviseur de sûreté (bus → matrice → question au passager, alerte au proche).
    `settings` : réglages de sûreté (par défaut `config/safety.json`, cf. safety/config.py). `shock_threshold_g`,
    s'il est donné, prime sur le fichier (les tests s'en servent).
    `store` : persistance (PostgreSQL via `open_store()` pour l'application réelle). Par défaut AUCUNE : les tests et
    les usages simples restent en mémoire et ne touchent jamais une base par accident.
    `speech_service` : voix darija (route POST /speech, agents/speech.py). Absente par défaut : la route répond 503
    et le téléphone parle avec sa propre voix. L'application réelle la lit dans l'environnement (RAFIK_TTS_ENGINE).
    `speech_prewarm` : prépare au démarrage, en arrière-plan, l'audio des phrases fixes.
    `pairing` : le rôle proche exige le jeton obtenu avec le code du passager (A-14). Désactivé par défaut (les tests) ;
    l'application réelle l'active (RAFIK_PAIRING=0 pour le couper, ex. démo à une seule `course_id`).
    `agents` : branche l'orchestrateur (routage des messages et des événements vers les agents de B). Désactivé par
    défaut (les tests) ; l'application réelle l'active (RAFIK_AGENTS=0 pour le couper). `llm` et `workers` remplacent
    le LLM de l'environnement et les coquilles d'agents (tests, vrais agents de B).
    """
    settings = settings if settings is not None else load_settings()
    if shock_threshold_g is None:
        shock_threshold_g = settings.shock_threshold_g
    rooms = rooms if rooms is not None else RoomManager()
    # Une seule instance du bus, partagée par toute l'application (app.state.bus) : les services s'y
    # abonnent (orchestrateur, agents) et y publient. Le registre des courses y publie chaque changement d'état.
    bus = bus if bus is not None else EventBus()
    rides = RideRegistry(rooms, publish=bus.publish, store=store)
    rides.restore()  # courses d'avant un redémarrage (sans effet si aucun `Store`)
    ctx = AppContext(rooms=rooms, bus=bus, rides=rides, shock_threshold_g=shock_threshold_g)
    ctx.approach = ApproachTracker(rides, bus.publish, settings.approach)
    ctx.guard = EmergencyGuard(settings.help_keywords, shock_threshold_g=shock_threshold_g)
    # Partage : le filtre de sortie des salles s'applique à TOUT envoi, y compris les alertes du superviseur.
    ctx.sharing = SharingPolicy(ShareState(mode=ShareMode(settings.default_share_mode)), store=store)
    ctx.sharing.restore()  # le choix du passager (ex. « never ») survit à un redémarrage
    rooms.set_outbound_filter(ctx.sharing.allows)
    if pairing:
        ctx.pairing = PairingService(
            store=store, is_active=lambda ride_id: bool(rooms.connections(ride_id, Role.PASSENGER))
        )
        ctx.pairing.restore()  # un proche déjà lié le reste après un redémarrage
    ctx.operator = OperatorChannel(store=store)
    ctx.operator.purge_old(settings.incident_retention_days)
    for incident in ctx.operator.restore():  # incident ouvert avant l'arrêt : reste ouvert, visible de l'opérateur
        ctx.sharing.open_incident(incident.ride_id)  # et le proche, s'il y a droit, continue de recevoir
    ctx.live_geo = LiveGeo(rides, bus.publish, filter_config=settings.gps_filter, monitor_config=settings.monitor)
    ctx.platform = platform = SimulatorPlatform(rides, planner=RoutePlanner(get_provider()))
    demo = demo if demo is not None else DemoOptions.from_env()
    if demo.enabled:
        ctx.demos = DemoController(
            rooms, rides, bus.publish, _make_injector(ctx), demo, approach=ctx.approach, monitor_config=settings.monitor
        )
    journal = concierge_journal if concierge_journal is not None else DecisionJournal()
    safety_agents: SafetyAgents | None = None
    if agents:
        # Gardien et dernier mètre : construits ICI (pas dans le lifespan) pour qu'une configuration LLM incomplète
        # fasse échouer le démarrage tout de suite, et pour que le superviseur puisse prendre le gardien comme conseiller.
        safety_agents = build_safety_agents(
            rooms=rooms, bus=bus, rides=rides, operator=ctx.operator, safety=lambda: ctx.safety, llm=llm, journal=journal
        )
    if safety:
        ctx.safety = SafetySupervisor(
            bus, rooms, rides, config=settings.supervisor, sharing=ctx.sharing, operator=ctx.operator
        )
        if safety_agents is not None:
            ctx.safety.set_advisor(safety_agents.guardian)  # avis par règles, sans LLM : le superviseur n'attend pas
        ctx.safety.start()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        gateway = load_gateway(os.environ)
        prewarm: asyncio.Task[None] | None = None
        try:
            _app.state.voice_engine = voice_engine if voice_engine is not None else build_stt(os.environ, gateway)
            _app.state.darija = await asyncio.to_thread(build_pipeline, gateway)
            ctx.passenger_channel = PassengerChannel(rooms)
            if safety_agents is None:
                # Concierge seul (défaut des tests) : le raccord de C, ses messages passager.
                ctx.orchestrator = wire_concierge(
                    _app.state.darija, ctx.passenger_channel, platform, rides, bus,
                    help_keywords=frozenset(settings.help_keywords),
                    journal=journal,
                )
            else:
                ctx.orchestration = build_orchestration(
                    rooms=rooms,
                    bus=bus,
                    agents=safety_agents,
                    concierge=build_app_concierge(
                        _app.state.darija, ctx.passenger_channel, platform, rides, bus, safety_agents
                    ),
                    help_keywords=settings.help_keywords,
                    workers=workers,
                )
                ctx.orchestrator = ctx.orchestration.orchestrator
            _app.state.orchestrator, _app.state.orchestration = ctx.orchestrator, ctx.orchestration
            if speech_service is not None and speech_prewarm:
                # En arrière-plan : le serveur répond tout de suite, les phrases fixes arrivent au fil de l'eau.
                prewarm = asyncio.create_task(speech_service.prewarm())
            yield
        finally:
            if prewarm is not None:
                prewarm.cancel()
            if speech_service is not None:
                await speech_service.aclose()
            if ctx.demos is not None:
                await ctx.demos.shutdown()  # plus de tâche de rejeu orpheline à l'arrêt
            if ctx.orchestrator is not None:
                await ctx.orchestrator.close()  # les agents en cours finissent (5 s), les suspendus sont annulés
            if ctx.safety is not None:
                await ctx.safety.shutdown()
            if gateway is not None:
                await gateway.aclose()
            if safety_agents is not None:
                await _close_quietly(safety_agents.llm)
            if store is not None:
                store.flush()  # les dernières écritures partent avant l'arrêt
                store.close()

    app = FastAPI(title="Rafik backend", lifespan=lifespan)
    app.state.rooms, app.state.bus, app.state.rides, app.state.demos = rooms, bus, rides, ctx.demos
    app.state.safety, app.state.store = ctx.safety, store
    app.state.orchestrator, app.state.orchestration = None, None  # posés au démarrage (lifespan), une fois le pipeline prêt
    app.state.sharing, app.state.operator, app.state.platform = ctx.sharing, ctx.operator, ctx.platform
    app.state.pairing = ctx.pairing
    app.state.live_geo, app.state.settings = ctx.live_geo, settings

    async def forward_voice(ride_id: str, role: str, message: UserRequest) -> None:
        conn = Connection(ws=_NullSocket(), ride_id=ride_id, role=Role(role))
        await handle_message(ctx, conn, message, relay=False)

    app.include_router(voice_router(lambda: app.state.voice_engine, dispatch_voice or forward_voice))
    app.state.speech = speech_service
    app.include_router(speech_router(lambda: app.state.speech))

    # CORS ouvert pour le hackathon. `*` interdit les credentials, donc allow_credentials reste False.
    # (CORS concerne le navigateur — aperçu web, upload de voix ; pas les WebSockets natives des téléphones.)
    app.add_middleware(
        CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"]
    )

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket) -> None:
        await serve_connection(ws, ctx)

    def _check_operator(token: str | None) -> None:
        """Jeton optionnel (RAFIK_OPERATOR_TOKEN) : sans lui, l'API opérateur est ouverte (hackathon uniquement)."""
        expected = os.environ.get("RAFIK_OPERATOR_TOKEN")
        if expected and token != expected:
            raise HTTPException(status_code=401, detail="jeton opérateur invalide")

    @app.get("/operator/incidents")
    async def operator_incidents(open_only: bool = False, x_operator_token: str | None = Header(default=None)) -> list[dict]:
        _check_operator(x_operator_token)
        return [i.as_dict() for i in ctx.operator.incidents(open_only=open_only)]

    @app.post("/operator/incidents/{ride_id}/close")
    async def operator_close(ride_id: Ident, x_operator_token: str | None = Header(default=None)) -> dict:
        """Seul l'opérateur humain clôt un incident : ni l'IA ni un retour à la normale ne le font."""
        _check_operator(x_operator_token)
        if ctx.safety is None:
            raise HTTPException(status_code=409, detail="superviseur désactivé")
        if not await ctx.safety.close_incident(ride_id, by="operator"):
            raise HTTPException(status_code=404, detail="aucun incident ouvert pour cette course")
        return {"ride_id": ride_id, "status": "closed"}

    @app.post("/pairing")
    async def pairing_route(body: PairingBody, request: Request) -> dict[str, str]:
        """Le proche échange le code du passager contre un jeton durable (lien permanent). Essais limités par appelant."""
        if ctx.pairing is None:
            raise HTTPException(status_code=404, detail="appariement désactivé")
        client = request.client.host if request.client else "inconnu"
        try:
            paired = ctx.pairing.pair(body.code, client, body.contact_id, body.name)
        except PairingError as exc:
            if exc.reason == "rate_limited":
                raise HTTPException(status_code=429, detail="Trop d'essais. Réessayez dans quelques minutes.") from None
            raise HTTPException(status_code=404, detail="Code inconnu ou expiré.") from None
        for ride in ctx.pairing.owned_rides(paired.passenger_id):  # le passager entend que c'est fait
            await ctx.rooms.send_to_role(
                ride, Role.PASSENGER, Spoken(phrase_id="contact_paired", text="Votre proche est connecté."), remember=False
            )
        return {"token": paired.token, "link_id": paired.link_id}

    @app.get("/links/active")
    async def links_active(x_contact_token: str | None = Header(default=None)) -> dict:
        """Courses en cours du passager lié à ce jeton : l'application du proche les rejoint toute seule."""
        if ctx.pairing is None:
            raise HTTPException(status_code=404, detail="appariement désactivé")
        if ctx.pairing.authenticate(x_contact_token) is None:
            raise HTTPException(status_code=401, detail="lien retiré ou inconnu")
        return {"rides": [{"course_id": ride} for ride in ctx.pairing.active_rides(x_contact_token)]}

    @app.delete("/links")
    async def links_leave(x_contact_token: str | None = Header(default=None)) -> dict[str, bool]:
        """Le proche quitte le lien (son jeton cesse de valoir)."""
        if ctx.pairing is None:
            raise HTTPException(status_code=404, detail="appariement désactivé")
        return {"left": ctx.pairing.leave(x_contact_token)}

    if ctx.demos is not None:
        # Déclencheurs de démo. Pas d'authentification : hackathon uniquement (RAFIK_DEMO=0 les retire).
        @app.post("/demo/{ride_id}/{scenario}")
        async def demo_trigger(ride_id: Ident, scenario: DemoScenario) -> dict[str, str | bool]:
            return (await ctx.demos.trigger(ride_id, scenario)).as_dict()

        # Salle de contrôle projetée (carte OSM, agents, escalade) et interrupteur « couper l'IA » (agents/demo_room.py).
        app.include_router(demo_room_router(lambda: ctx.safety))
        # Page de suivi pour le jury (carte, décisions des agents, escalade) : lecture seule, même condition que la démo.
        watch = DemoWatch()
        rooms.add_tap(watch.publish)

        @app.get("/demo/watch", response_class=HTMLResponse)
        async def demo_watch_page() -> str:
            return watch.page()

        @app.get("/demo/watch/route/{ride_id}")
        async def demo_watch_route(ride_id: Ident) -> dict:
            """Trajet prévu et état d'une course (pour tracer la carte). Vide tant que la course n'existe pas."""
            if not rides.has(ride_id):
                return {"route": [], "state": None}
            ride = rides.get(ride_id)
            return {"route": [[lat, lon] for lat, lon in ride.planned_route], "state": ride.state.value}

        @app.websocket("/demo/watch/ws")
        async def demo_watch_ws(ws: WebSocket, ride_id: Ident) -> None:
            await ws.accept()
            queue = watch.subscribe(ride_id)
            try:
                last = rooms.last_position(ride_id)
                if last is not None:  # une page ouverte en cours de route voit tout de suite le véhicule
                    watch.publish(ride_id, None, last)
                while True:
                    await ws.send_json(await queue.get())
            except Exception:  # noqa: BLE001 — page fermée
                pass
            finally:
                watch.unsubscribe(queue)

    return app


async def _close_quietly(client: object) -> None:
    """Ferme un client LLM s'il sait se fermer ; l'arrêt de l'application ne doit jamais échouer pour si peu."""
    close = getattr(client, "aclose", None)
    if close is None:
        return
    try:
        await close()
    except Exception:  # noqa: BLE001
        logger.exception("fermeture du client LLM en échec")


_app: FastAPI | None = None


def __getattr__(name: str):
    """`app` (pour `uvicorn app.main:app`) est construite à la PREMIÈRE lecture, pas à l'import du module.

    Ainsi les tests qui importent `create_app` ne lisent jamais `.env` et ne se connectent jamais à la base. Ici on lit
    `backend/.env` (sans écraser les variables déjà définies : `--env-file` ou le shell gagnent), puis on ouvre la base :
    `RAFIK_DATABASE_URL` absent = aucune persistance, tout en mémoire."""
    global _app
    if name == "app":
        if _app is None:
            from .core.pg_store import open_store

            load_env_file()
            _app = create_app(
                store=open_store(),
                agents=os.environ.get("RAFIK_AGENTS", "1").strip() != "0",
                speech_service=SpeechService.from_env(os.environ),  # voix darija : RAFIK_TTS_ENGINE=gemini
                pairing=os.environ.get("RAFIK_PAIRING", "1").strip() != "0",
            )
        return _app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
