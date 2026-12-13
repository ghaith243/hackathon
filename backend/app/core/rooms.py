"""Salles de course : qui est connecté, avec quel rôle, et comment lui écrire.

Une salle = une course (`ride_id`). Ce module ne connaît ni FastAPI ni la logique de la course :
il sait seulement garder la liste des connexions et leur envoyer des messages du contrat.

A-10 · Reprise après reconnexion : il garde aussi, PAR COURSE et indépendamment des connexions, ce qu'un
téléphone qui revient doit retrouver (dernière position du véhicule, alertes au proche ouvertes, question du
gardien sans réponse). Cette mémoire est remplie à l'ENVOI, même si personne n'est connecté : une salle vide
est supprimée, la mémoire de la course reste.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from pydantic import BaseModel

from ..protocol import GuardianQuestion, Role, TrustedAlert, VehiclePosition, dump

logger = logging.getLogger("rafik.rooms")

DEFAULT_MAX_OPEN_ALERTS = 20  # alertes gardées par course ; au-delà, les plus anciennes sont oubliées


class Sender(Protocol):
    """Ce qu'on exige d'une socket : pouvoir envoyer du texte (WebSocket FastAPI, ou fausse socket en test)."""

    async def send_text(self, data: str) -> None: ...


OutboundFilter = Callable[[str, Role, BaseModel], bool]  # (ride_id, rôle destinataire, message) -> livrer ?
# Observateur de la démo : (ride_id, rôle destinataire ou None pour toute la salle, message). Lecture seule.
Tap = Callable[[str, "Role | None", BaseModel], None]


@dataclass(eq=False)  # eq=False : comparaison par identité, nécessaire pour vivre dans un set
class Connection:
    ws: Sender
    ride_id: str
    role: Role
    user_id: str | None = None  # identifiant du téléphone (join.user_id) : sert à lier passager et proche (A-14)
    # Un seul écrivain à la fois sur une même socket (agents et boucle de réception peuvent envoyer en parallèle).
    _send_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

    async def send_text(self, text: str) -> None:
        async with self._send_lock:
            await self.ws.send_text(text)


@dataclass
class _OpenQuestion:
    message: GuardianQuestion
    asked_at: float  # horloge monotone : sert à calculer le temps restant à la reprise


@dataclass
class _RideMemory:
    position: VehiclePosition | None = None
    question: _OpenQuestion | None = None
    alerts: list[TrustedAlert] = field(default_factory=list)


class RoomManager:
    """Annuaire en mémoire : ride_id -> connexions, plus la mémoire de reprise de chaque course.

    Plusieurs connexions par rôle sont autorisées : un téléphone qui se reconnecte après une coupure
    ne doit pas être refusé parce que son ancienne socket n'est pas encore détectée comme morte,
    et il peut y avoir plusieurs proches de confiance.
    """

    def __init__(
        self,
        *,
        max_open_alerts: int = DEFAULT_MAX_OPEN_ALERTS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if isinstance(max_open_alerts, bool) or not isinstance(max_open_alerts, int) or max_open_alerts < 1:
            raise ValueError(f"max_open_alerts doit être un entier >= 1, reçu {max_open_alerts!r}")
        self._rooms: dict[str, set[Connection]] = {}
        self._memory: dict[str, _RideMemory] = {}
        self._max_open_alerts = max_open_alerts
        self._clock = clock
        self._outbound_filter: OutboundFilter | None = None
        self._taps: list[Tap] = []

    def add_tap(self, tap: Tap) -> None:
        """Copie chaque message ENVOYÉ par le serveur vers un observateur (page de suivi de la démo). Sans effet sur la
        livraison : l'observateur voit le message avant le filtre de partage, même si personne ne l'écoute, et un
        observateur qui plante ne perturbe jamais les salles. À réserver à la démo (RAFIK_DEMO=1)."""
        self._taps.append(tap)

    def _observe(self, ride_id: str, role: Role | None, message: BaseModel) -> None:
        for tap in self._taps:
            try:
                tap(ride_id, role, message)
            except Exception:  # noqa: BLE001
                logger.exception("observateur de démo en échec")

    def set_outbound_filter(self, outbound_filter: OutboundFilter | None) -> None:
        """Filtre appliqué à CHAQUE livraison (direct et reprise) : sert au contrôle du partage (A-13).
        Un filtre qui plante ne coupe jamais la livraison aux autres rôles : voir `_permitted`."""
        self._outbound_filter = outbound_filter

    def _permitted(self, ride_id: str, role: Role, message: BaseModel) -> bool:
        if self._outbound_filter is None:
            return True
        try:
            return bool(self._outbound_filter(ride_id, role, message))
        except Exception:  # noqa: BLE001
            # Vie privée d'abord : un filtre défaillant ne laisse passer ni vers le proche, ni (par prudence) ailleurs
            # que vers le passager et le chauffeur, qui ne sont jamais concernés par le partage.
            logger.exception("filtre de partage en échec : message retenu pour %s", role.value)
            return role is not Role.TRUSTED_CONTACT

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

    async def evict(self, ride_id: str, role: Role) -> int:
        """Retire ET ferme les connexions d'un rôle (code 1008) : le proche que le passager vient de retirer ne doit
        plus rien recevoir, même socket déjà ouverte. Retourne le nombre de connexions coupées."""
        victims = self.connections(ride_id, role)
        for conn in victims:
            self.leave(conn)
            close = getattr(conn.ws, "close", None)
            if close is not None:
                try:
                    await close(code=1008)
                except Exception:  # noqa: BLE001 — déjà fermée : rien à faire
                    pass
        return len(victims)

    def connections(self, ride_id: str, role: Role | None = None) -> list[Connection]:
        room = self._rooms.get(ride_id, set())
        return [c for c in room if role is None or c.role == role]

    def ride_ids(self) -> list[str]:
        return list(self._rooms)

    # ------------------------------------------------------------------ mémoire de reprise (A-10)

    def _remember(self, ride_id: str, message: BaseModel) -> None:
        """Retient ce qui doit survivre à une déconnexion. Appelé AVANT la livraison, même salle vide."""
        if isinstance(message, VehiclePosition):
            self._memory.setdefault(ride_id, _RideMemory()).position = message.model_copy(deep=True)
        elif isinstance(message, GuardianQuestion):
            # « La dernière question » : une nouvelle question remplace la précédente.
            self._memory.setdefault(ride_id, _RideMemory()).question = _OpenQuestion(
                message.model_copy(deep=True), self._clock()
            )
        elif isinstance(message, TrustedAlert):
            alerts = self._memory.setdefault(ride_id, _RideMemory()).alerts
            alerts.append(message.model_copy(deep=True))
            del alerts[: -self._max_open_alerts]  # plafond : on garde les plus récentes

    def last_position(self, ride_id: str) -> VehiclePosition | None:
        """Dernière position du véhicule émise pour cette course (copie), ou None."""
        memory = self._memory.get(ride_id)
        if memory is None or memory.position is None:
            return None
        return memory.position.model_copy(deep=True)

    def answer_question(self, ride_id: str, question_id: str) -> bool:
        """Le passager a répondu : la question n'est plus à rejouer. Une réponse à une ANCIENNE question
        (autre `question_id`) ne ferme pas la question courante. Retourne True si une question a été fermée."""
        memory = self._memory.get(ride_id)
        if memory is None or memory.question is None or memory.question.message.question_id != question_id:
            return False
        memory.question = None
        return True

    def close_alerts(self, ride_id: str) -> None:
        """Ferme les alertes ouvertes (pour le futur superviseur : le contrat n'a pas de message « résolue »)."""
        memory = self._memory.get(ride_id)
        if memory is not None:
            memory.alerts.clear()

    def end_of_ride(self, ride_id: str) -> None:
        """Course terminée (arrivée ou annulée) : plus d'alerte ni de question à rejouer. La dernière position reste."""
        memory = self._memory.get(ride_id)
        if memory is not None:
            memory.alerts.clear()
            memory.question = None

    def forget(self, ride_id: str) -> None:
        """Oublie tout de la course (remise à zéro de la démo)."""
        self._memory.pop(ride_id, None)

    def resume_messages(self, ride_id: str, role: Role) -> list[BaseModel]:
        """Ce que `role` doit recevoir pour reprendre la course. Synchrone, donc instantané cohérent.

        Mêmes destinataires qu'en direct : la question du gardien va au passager seul, les alertes au proche
        seul ; la position du véhicule va à tous. Ordre : position, alertes, question.
        """
        memory = self._memory.get(ride_id)
        if memory is None:
            return []
        out: list[BaseModel] = []
        if memory.position is not None and self._permitted(ride_id, role, memory.position):
            out.append(memory.position.model_copy(deep=True))
        if role == Role.TRUSTED_CONTACT:
            out.extend(alert.model_copy(deep=True) for alert in memory.alerts if self._permitted(ride_id, role, alert))
        if role == Role.PASSENGER and memory.question is not None:
            question = memory.question
            # Le décompte du téléphone repart de zéro : on lui donne le temps RESTANT. Délai écoulé : 1 s
            # (la valeur doit être > 0). La sûreté a déjà escaladé de son côté ; le passager peut répondre quand même.
            remaining = question.message.timeout_s - (self._clock() - question.asked_at)
            out.append(question.message.model_copy(deep=True, update={"timeout_s": max(1, math.ceil(remaining))}))
        return out

    async def join_with_welcome(self, conn: Connection, build_welcome: Callable[[], list[BaseModel]]) -> bool:
        """Inscrit la connexion et lui envoie son message d'accueil (`joined` + reprise), sans trou ni désordre.

        Le verrou d'envoi de la connexion est tenu pendant l'inscription, l'instantané (`build_welcome`, synchrone)
        et l'envoi : un message en direct émis après l'instantané attend le verrou et arrive donc APRÈS l'accueil,
        jamais avant (sinon une vieille position pourrait écraser une récente). Retourne False (et retire la
        connexion) si l'envoi échoue.
        """
        async with conn._send_lock:
            self.join(conn)
            messages = build_welcome()
            try:
                for message in messages:
                    await conn.ws.send_text(dump(message))
            except Exception as exc:  # noqa: BLE001 — socket déjà partie
                logger.info("accueil impossible (%s) : connexion %s retirée", type(exc).__name__, conn.role)
                self.leave(conn)
                return False
        return True

    # ------------------------------------------------------------------ envoi

    async def send_to(self, conn: Connection, message: BaseModel) -> bool:
        """Envoie à une seule connexion. Retourne False (et la retire) si l'envoi échoue."""
        self._remember(conn.ride_id, message)
        self._observe(conn.ride_id, conn.role, message)
        if not self._permitted(conn.ride_id, conn.role, message):
            return False
        return await self._deliver([conn], dump(message)) == 1

    async def broadcast(
        self, ride_id: str, message: BaseModel, *, exclude: Connection | None = None
    ) -> int:
        """Envoie à toute la salle (sauf `exclude`, typiquement l'expéditeur). Retourne le nombre de livraisons."""
        self._remember(ride_id, message)
        self._observe(ride_id, None, message)
        targets = [
            c for c in self.connections(ride_id) if c is not exclude and self._permitted(ride_id, c.role, message)
        ]
        return await self._deliver(targets, dump(message))

    async def send_to_role(
        self, ride_id: str, role: Role, message: BaseModel, *, exclude: Connection | None = None, remember: bool = True
    ) -> int:
        """Envoie seulement aux connexions de ce rôle (ex. le proche seul)."""
        if remember:
            self._remember(ride_id, message)
        self._observe(ride_id, role, message)
        targets = [c for c in self.connections(ride_id, role) if c is not exclude and self._permitted(ride_id, role, message)]
        return await self._deliver(targets, dump(message))

    async def send_to_passenger(self, ride_id: str, message: BaseModel) -> int:
        """Envoie au PASSAGER seul (ni chauffeur ni proche). Alias de `send_to_role(..., Role.PASSENGER, ...)`.

        Retourne le nombre de livraisons (0 si le passager est hors ligne : une `guardian_question` est alors
        gardée en mémoire et rejouée à sa reconnexion, cf. reprise A-10)."""
        return await self.send_to_role(ride_id, Role.PASSENGER, message)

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
