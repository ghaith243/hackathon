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

from fastapi import FastAPI, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ValidationError

from .core.events import (
    DistressReceivedEvent,
    DriverDeclaredEvent,
    Event,
    EventBus,
    PassengerAnsweredEvent,
    ShockSuspectedEvent,
)
from .core.ride import RideRegistry, UnknownRide
from .core.rooms import Connection, RoomManager
from .geo.approach import ApproachTracker
from .geo.demo import DemoController, DemoOptions, DemoScenario
from .safety.supervisor import SafetySupervisor
from .protocol import (
    MAX_MESSAGE_BYTES,
    PROTOCOL_VERSION,
    ROLE_PERMISSIONS,
    AnyClientMessage,
    DemoTrigger,
    Distress,
    DriverDeclaration,
    ErrorCode,
    ErrorMessage,
    Ident,
    ImpactHint,
    Join,
    Joined,
    PassengerAnswer,
    Position,
    Role,
    RideState,
    UserRequest,
    dump,
    parse_client_message,
)

logger = logging.getLogger("rafik.ws")

# Au-dessus de cette accélération, un `impact_hint` devient un événement `ShockSuspectedEvent`.
# VALEUR PROVISOIRE, non tirée d'une source : à valider avec la règle d'urgence (A, safety/).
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


async def handle_message(ctx: AppContext, conn: Connection, msg: AnyClientMessage) -> None:
    """Ce qui se passe quand un message valide (et autorisé) arrive.

    1. `demo_trigger` : commande, traitée à part et jamais relayée ;
    2. sinon : événements éventuels publiés sur le bus, puis relais aux autres clients de la salle.
    L'orchestrateur et les agents viendront s'y brancher ; `rooms.send_to_role` servira par exemple à écrire au proche seul.
    """
    msg.sender_role = conn.role  # on ne fait jamais confiance au client pour dire qui il est
    _close_answered_question(ctx, conn, msg)
    if isinstance(msg, DemoTrigger):
        await _handle_demo_trigger(ctx, conn, msg)
        return
    if isinstance(msg, Distress):
        await _handle_distress(ctx, conn, msg)
        return  # JAMAIS relayée : le chauffeur ne doit pas apprendre qu'une alerte silencieuse a été lancée
    if isinstance(msg, Position) and conn.role == Role.DRIVER and ctx.approach is not None:
        try:
            await ctx.approach.ingest(conn.ride_id, msg.lat, msg.lon, msg.ts)
        except Exception:  # noqa: BLE001 — le relais de la position ne dépend pas du service d'approche
            logger.exception("service d'approche en échec (ride=%s)", conn.ride_id)
    for event in events_for_message(conn.ride_id, msg, ctx.shock_threshold_g):
        try:
            await ctx.bus.publish(event)
        except Exception:  # noqa: BLE001 — le relais à la salle ne dépend pas du bus
            logger.exception("publication de %s en échec (ride=%s)", event.type, conn.ride_id)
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


def create_app(
    rooms: RoomManager | None = None,
    bus: EventBus | None = None,
    demo: DemoOptions | None = None,
    shock_threshold_g: float = DEFAULT_SHOCK_THRESHOLD_G,
    safety: bool = True,
) -> FastAPI:
    """Fabrique : chaque test peut avoir son application, ses salles et son bus. `app` ci-dessous sert à uvicorn.

    `demo` : options des déclencheurs de démo (par défaut lues dans l'environnement : RAFIK_DEMO, RAFIK_DEMO_SPEED).
    `safety` : démarre le superviseur de sûreté (bus → matrice → question au passager, alerte au proche).
    """
    rooms = rooms if rooms is not None else RoomManager()
    # Une seule instance du bus, partagée par toute l'application (app.state.bus) : les services s'y
    # abonnent (orchestrateur, agents) et y publient. Le registre des courses y publie chaque changement d'état.
    bus = bus if bus is not None else EventBus()
    rides = RideRegistry(rooms, publish=bus.publish)
    ctx = AppContext(rooms=rooms, bus=bus, rides=rides, shock_threshold_g=shock_threshold_g)
    ctx.approach = ApproachTracker(rides, bus.publish)
    demo = demo if demo is not None else DemoOptions.from_env()
    if demo.enabled:
        ctx.demos = DemoController(rooms, rides, bus.publish, _make_injector(ctx), demo, approach=ctx.approach)
    if safety:
        ctx.safety = SafetySupervisor(bus, rooms, rides)
        ctx.safety.start()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        if ctx.demos is not None:
            await ctx.demos.shutdown()  # plus de tâche de rejeu orpheline à l'arrêt
        if ctx.safety is not None:
            await ctx.safety.shutdown()

    app = FastAPI(title="Rafik backend", lifespan=lifespan)
    app.state.rooms, app.state.bus, app.state.rides, app.state.demos = rooms, bus, rides, ctx.demos
    app.state.safety = ctx.safety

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

    if ctx.demos is not None:
        # Déclencheurs de démo. Pas d'authentification : hackathon uniquement (RAFIK_DEMO=0 les retire).
        @app.post("/demo/{ride_id}/{scenario}")
        async def demo_trigger(ride_id: Ident, scenario: DemoScenario) -> dict[str, str | bool]:
            return (await ctx.demos.trigger(ride_id, scenario)).as_dict()

    return app


app = create_app()
