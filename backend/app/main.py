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

from fastapi import FastAPI, Header, HTTPException, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ValidationError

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
from .core.envfile import load_env_file
from .core.rooms import Connection, RoomManager
from .core.store import Store
from .core.sharing import ShareMode, ShareSettings as ShareState, SharingPolicy
from .geo.approach import ApproachTracker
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
    orchestrator: Orchestrator | None = None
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
    if isinstance(msg, EscalationAck):
        await _handle_escalation_ack(ctx, conn, msg)
        return
    if ctx.guard is not None and await _handle_help_keyword(ctx, conn, msg):
        return  # un appel à l'aide dit à voix haute ou écrit est traité comme une détresse silencieuse : jamais relayé
    if conn.role == Role.PASSENGER and ctx.orchestrator is not None:
        if isinstance(msg, Position) and ctx.passenger_channel is not None:
            ctx.passenger_channel.update_position(conn.ride_id, msg)
        if isinstance(msg, (UserRequest, RideConfirm, PassengerAnswer)):
            await ctx.orchestrator.handle_message(conn.ride_id, conn.role.value, msg)
    if isinstance(msg, Position) and conn.role == Role.DRIVER and not await _ingest_driver_position(ctx, conn, msg):
        return  # position rejetée par le filtre GPS : ni relayée ni utilisée (A-12)
    for event in events_for_message(conn.ride_id, msg, ctx.shock_threshold_g):
        try:
            await ctx.bus.publish(event)
        except Exception:  # noqa: BLE001 — le relais à la salle ne dépend pas du bus
            logger.exception("publication de %s en échec (ride=%s)", event.type, conn.ride_id)
    if relay:
        await ctx.rooms.broadcast(conn.ride_id, msg, exclude=conn)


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

    # Une salle par course (`course_id` dans le contrat v1, `ride_id` dans le vocabulaire des salles).
    conn = Connection(ws=ws, ride_id=first.course_id, role=first.role)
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
    *,
    voice_engine: SpeechToText | None = None,
    dispatch_voice: Dispatch | None = None,
    concierge_journal: DecisionJournal | None = None,
) -> FastAPI:
    """Fabrique : chaque test peut avoir son application, ses salles et son bus. `app` ci-dessous sert à uvicorn.

    `demo` : options des déclencheurs de démo (par défaut lues dans l'environnement : RAFIK_DEMO, RAFIK_DEMO_SPEED).
    `safety` : démarre le superviseur de sûreté (bus → matrice → question au passager, alerte au proche).
    `settings` : réglages de sûreté (par défaut `config/safety.json`, cf. safety/config.py). `shock_threshold_g`,
    s'il est donné, prime sur le fichier (les tests s'en servent).
    `store` : persistance (PostgreSQL via `open_store()` pour l'application réelle). Par défaut AUCUNE : les tests et
    les usages simples restent en mémoire et ne touchent jamais une base par accident.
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
    if safety:
        ctx.safety = SafetySupervisor(
            bus, rooms, rides, config=settings.supervisor, sharing=ctx.sharing, operator=ctx.operator
        )
        ctx.safety.start()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        gateway = load_gateway(os.environ)
        try:
            _app.state.voice_engine = voice_engine if voice_engine is not None else build_stt(os.environ, gateway)
            _app.state.darija = await asyncio.to_thread(build_pipeline, gateway)
            ctx.passenger_channel = PassengerChannel(rooms)
            ctx.orchestrator = wire_concierge(
                _app.state.darija, ctx.passenger_channel, platform, rides, bus,
                help_keywords=frozenset(settings.help_keywords),
                journal=concierge_journal,
            )
            yield
        finally:
            if ctx.demos is not None:
                await ctx.demos.shutdown()
            if ctx.orchestrator is not None:
                await ctx.orchestrator.drain()
            if ctx.safety is not None:
                await ctx.safety.shutdown()
            if gateway is not None:
                await gateway.aclose()
            if store is not None:
                store.flush()
                store.close()

    app = FastAPI(title="Rafik backend", lifespan=lifespan)
    app.state.rooms, app.state.bus, app.state.rides, app.state.demos = rooms, bus, rides, ctx.demos
    app.state.safety, app.state.store = ctx.safety, store
    app.state.sharing, app.state.operator, app.state.platform = ctx.sharing, ctx.operator, ctx.platform
    app.state.live_geo, app.state.settings = ctx.live_geo, settings

    async def forward_voice(ride_id: str, role: str, message: UserRequest) -> None:
        conn = Connection(ws=_NullSocket(), ride_id=ride_id, role=Role(role))
        await handle_message(ctx, conn, message, relay=False)

    app.include_router(voice_router(lambda: app.state.voice_engine, dispatch_voice or forward_voice))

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

    if ctx.demos is not None:
        # Déclencheurs de démo. Pas d'authentification : hackathon uniquement (RAFIK_DEMO=0 les retire).
        @app.post("/demo/{ride_id}/{scenario}")
        async def demo_trigger(ride_id: Ident, scenario: DemoScenario) -> dict[str, str | bool]:
            return (await ctx.demos.trigger(ride_id, scenario)).as_dict()

    return app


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
            _app = create_app(store=open_store())
        return _app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
