"""Backend Rafik : endpoint WebSocket /ws et salles par course.

Le premier message d'une connexion doit être `join` (contrat v1 : course_id + rôle). Ensuite, chaque
message est validé avec le contrat (app/protocol.py) puis traité par `handle_message`, qui pour
l'instant relaie simplement aux autres clients de la salle. La logique de course et les agents
viendront se brancher à cet endroit.
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import FastAPI, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from pydantic import ValidationError

from .core.events import EventBus
from .core.ride import RideRegistry
from .core.rooms import Connection, RoomManager
from .protocol import (
    MAX_MESSAGE_BYTES,
    PROTOCOL_VERSION,
    ROLE_PERMISSIONS,
    AnyClientMessage,
    ErrorCode,
    ErrorMessage,
    Join,
    Joined,
    RideState,
    dump,
    parse_client_message,
)

logger = logging.getLogger("rafik.ws")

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


async def handle_message(rooms: RoomManager, conn: Connection, msg: AnyClientMessage) -> None:
    """Point d'accroche : ce qui se passe quand un message valide arrive.

    Pour l'instant : relais aux autres clients de la salle. L'orchestrateur et les agents
    viendront s'y brancher ; `rooms.send_to_role` servira par exemple à écrire au proche seul.
    """
    msg.sender_role = conn.role  # on ne fait jamais confiance au client pour dire qui il est
    await rooms.broadcast(conn.ride_id, msg, exclude=conn)


async def serve_connection(ws: WebSocket, rooms: RoomManager) -> None:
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
    rooms.join(conn)
    try:
        logger.info("join ride=%s role=%s", conn.ride_id, conn.role)
        # L'état réel viendra de la machine à états de la course ; en attendant, valeur de départ.
        await rooms.send_to(
            conn, Joined(course_id=conn.ride_id, role=conn.role, state=RideState.REQUESTED)
        )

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
                await handle_message(rooms, conn, msg)
    except _Closed:
        pass  # déconnexion normale
    finally:
        # Couvre déconnexion normale, coupure réseau et erreur imprévue : la salle reste saine.
        rooms.leave(conn)


def create_app(rooms: RoomManager | None = None, bus: EventBus | None = None) -> FastAPI:
    """Fabrique : chaque test peut avoir son application, ses salles et son bus. `app` ci-dessous sert à uvicorn."""
    app = FastAPI(title="Rafik backend")
    app.state.rooms = rooms if rooms is not None else RoomManager()
    # Une seule instance du bus, partagée par toute l'application (app.state.bus) : les services s'y
    # abonnent (orchestrateur, agents) et y publient. Le registre des courses y publie chaque changement d'état.
    app.state.bus = bus if bus is not None else EventBus()
    app.state.rides = RideRegistry(app.state.rooms, publish=app.state.bus.publish)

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
        await serve_connection(ws, app.state.rooms)

    return app


app = create_app()
