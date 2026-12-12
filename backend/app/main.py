"""Squelette FastAPI : endpoint WebSocket /ws.

Une connexion rejoint une course avec `join`, puis chaque message est validé avec le contrat
(app/protocol.py) et relayé à tous les clients de la même course (expéditeur compris).

Squelette : le routage par rôle, l'orchestrateur et les agents viendront ensuite.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

from fastapi import FastAPI, WebSocket
from pydantic import ValidationError

from .protocol import (
    MAX_MESSAGE_BYTES,
    PROTOCOL_VERSION,
    ROLE_PERMISSIONS,
    ErrorCode,
    ErrorMessage,
    Join,
    Joined,
    Role,
    RideState,
    dump,
    parse_client_message,
)

logger = logging.getLogger("rafik.ws")

app = FastAPI(title="Rafik backend")


@dataclass(eq=False)  # eq=False : comparaison par identité, nécessaire pour vivre dans un set
class Connection:
    ws: WebSocket
    course_id: str
    role: Role
    user_id: str


@dataclass
class CourseHub:
    """Annuaire en mémoire : course_id -> connexions. (Observer simplifié ; à déplacer dans core/.)"""

    rooms: dict[str, set[Connection]] = field(default_factory=dict)
    states: dict[str, RideState] = field(default_factory=dict)

    def join(self, conn: Connection) -> None:
        self.rooms.setdefault(conn.course_id, set()).add(conn)
        self.states.setdefault(conn.course_id, RideState.REQUESTED)

    def leave(self, conn: Connection) -> None:
        room = self.rooms.get(conn.course_id)
        if room is None:
            return
        room.discard(conn)
        if not room:  # dernière personne partie : on libère la course
            del self.rooms[conn.course_id]
            self.states.pop(conn.course_id, None)

    async def broadcast(self, course_id: str, text: str) -> None:
        """Envoie `text` à toute la course. Un client en échec n'empêche pas les autres de recevoir."""
        room = list(self.rooms.get(course_id, ()))
        results = await asyncio.gather(*(c.ws.send_text(text) for c in room), return_exceptions=True)
        for conn, result in zip(room, results):
            if isinstance(result, Exception):
                logger.info("envoi impossible à %s (%s) : connexion retirée", conn.user_id, type(result).__name__)
                self.leave(conn)


hub = CourseHub()


async def send_error(ws: WebSocket, code: ErrorCode, message: str, detail: str | None = None) -> None:
    await ws.send_text(dump(ErrorMessage(code=code, message=message, detail=detail)))


def summarize_errors(exc: ValidationError) -> str:
    """Les 3 premiers champs fautifs, sans jamais recopier la valeur reçue (audio, position…)."""
    errors = exc.errors(include_input=False, include_url=False, include_context=False)[:3]
    return "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in errors)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket) -> None:
    await ws.accept()
    conn: Connection | None = None
    try:
        while True:
            frame = await ws.receive()
            if frame["type"] == "websocket.disconnect":
                break
            raw = frame.get("text")
            if raw is None:
                await send_error(ws, "invalid_message", "Les trames binaires ne sont pas supportées")
                continue
            if len(raw.encode()) > MAX_MESSAGE_BYTES:
                await send_error(ws, "payload_too_large", "Message trop volumineux")
                continue

            try:
                msg = parse_client_message(raw)
            except ValidationError as exc:
                is_bad_json = any(e["type"] == "json_invalid" for e in exc.errors())
                await send_error(
                    ws,
                    "invalid_json" if is_bad_json else "invalid_message",
                    "JSON mal formé" if is_bad_json else "Message invalide",
                    None if is_bad_json else summarize_errors(exc),
                )
                continue

            # --- Pas encore dans une course : seul `join` est accepté ---
            if conn is None:
                if not isinstance(msg, Join):
                    await send_error(ws, "not_joined", "Envoyez d'abord un message join")
                    continue
                if msg.protocol_version != PROTOCOL_VERSION:
                    await send_error(
                        ws, "unsupported_version", f"Version supportée : {PROTOCOL_VERSION}"
                    )
                    continue
                conn = Connection(ws=ws, course_id=msg.course_id, role=msg.role, user_id=msg.user_id)
                hub.join(conn)
                await ws.send_text(
                    dump(Joined(course_id=conn.course_id, role=conn.role, state=hub.states[conn.course_id]))
                )
                logger.info("join course=%s role=%s", conn.course_id, conn.role)
                continue

            # --- Déjà dans une course ---
            if isinstance(msg, Join):
                await send_error(ws, "already_joined", "Cette connexion a déjà rejoint une course")
                continue
            if conn.role not in ROLE_PERMISSIONS[msg.type]:
                await send_error(ws, "forbidden", f"Le rôle {conn.role} ne peut pas envoyer {msg.type}")
                continue

            # On ne fait jamais confiance au client pour dire qui il est : le rôle vient de la connexion.
            msg.sender_role = conn.role
            logger.info("relais type=%s course=%s", msg.type, conn.course_id)  # jamais le contenu
            await hub.broadcast(conn.course_id, dump(msg))
    finally:
        # Couvre déconnexion normale, coupure réseau et erreur inattendue.
        if conn is not None:
            hub.leave(conn)
