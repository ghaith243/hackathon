"""Salles de course : qui est connecté, avec quel rôle, et comment lui écrire.

Une salle = une course (`ride_id`). Ce module ne connaît ni FastAPI ni la logique de la course :
il sait seulement garder la liste des connexions et leur envoyer des messages du contrat.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Protocol

from pydantic import BaseModel

from ..protocol import Role, dump

logger = logging.getLogger("rafik.rooms")


class Sender(Protocol):
    """Ce qu'on exige d'une socket : pouvoir envoyer du texte (WebSocket FastAPI, ou fausse socket en test)."""

    async def send_text(self, data: str) -> None: ...


@dataclass(eq=False)  # eq=False : comparaison par identité, nécessaire pour vivre dans un set
class Connection:
    ws: Sender
    ride_id: str
    role: Role
    # Un seul écrivain à la fois sur une même socket (agents et boucle de réception peuvent envoyer en parallèle).
    _send_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

    async def send_text(self, text: str) -> None:
        async with self._send_lock:
            await self.ws.send_text(text)


class RoomManager:
    """Annuaire en mémoire : ride_id -> connexions.

    Plusieurs connexions par rôle sont autorisées : un téléphone qui se reconnecte après une coupure
    ne doit pas être refusé parce que son ancienne socket n'est pas encore détectée comme morte,
    et il peut y avoir plusieurs proches de confiance.
    """

    def __init__(self) -> None:
        self._rooms: dict[str, set[Connection]] = {}

    # ------------------------------------------------------------------ présence

    def join(self, conn: Connection) -> None:
        self._rooms.setdefault(conn.ride_id, set()).add(conn)

    def leave(self, conn: Connection) -> None:
        """Retire la connexion ; sans effet si elle est déjà partie. Une salle vide est supprimée."""
        room = self._rooms.get(conn.ride_id)
        if room is None:
            return
        room.discard(conn)
        if not room:
            del self._rooms[conn.ride_id]

    def connections(self, ride_id: str, role: Role | None = None) -> list[Connection]:
        room = self._rooms.get(ride_id, set())
        return [c for c in room if role is None or c.role == role]

    def ride_ids(self) -> list[str]:
        return list(self._rooms)

    # ------------------------------------------------------------------ envoi

    async def send_to(self, conn: Connection, message: BaseModel) -> bool:
        """Envoie à une seule connexion. Retourne False (et la retire) si l'envoi échoue."""
        return await self._deliver([conn], dump(message)) == 1

    async def broadcast(
        self, ride_id: str, message: BaseModel, *, exclude: Connection | None = None
    ) -> int:
        """Envoie à toute la salle (sauf `exclude`, typiquement l'expéditeur). Retourne le nombre de livraisons."""
        targets = [c for c in self.connections(ride_id) if c is not exclude]
        return await self._deliver(targets, dump(message))

    async def send_to_role(
        self, ride_id: str, role: Role, message: BaseModel, *, exclude: Connection | None = None
    ) -> int:
        """Envoie seulement aux connexions de ce rôle (ex. le proche seul)."""
        targets = [c for c in self.connections(ride_id, role) if c is not exclude]
        return await self._deliver(targets, dump(message))

    async def _deliver(self, targets: list[Connection], text: str) -> int:
        """Le message est sérialisé une fois par l'appelant, puis envoyé à tous en parallèle.

        Un envoi qui échoue (téléphone parti sans prévenir) retire seulement cette connexion :
        les autres reçoivent le message et la salle continue de fonctionner.
        """
        results = await asyncio.gather(*(c.send_text(text) for c in targets), return_exceptions=True)
        delivered = 0
        for conn, result in zip(targets, results):
            if isinstance(result, BaseException):
                logger.info("envoi impossible (%s) : connexion %s retirée", type(result).__name__, conn.role)
                self.leave(conn)
            else:
                delivered += 1
        return delivered
