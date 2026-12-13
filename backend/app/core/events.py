"""Bus d'événements en mémoire (pattern Observer).

Les services se préviennent sans s'appeler directement : celui qui détecte quelque chose publie un
événement, ceux que ça concerne (orchestrateur, agents, journal) y sont abonnés. L'émetteur ne connaît
aucun abonné, et un abonné peut être ajouté ou retiré sans toucher à l'émetteur.

Pas de dépendance externe (ni Redis, ni autre) : tout se passe dans le processus.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, ClassVar, Literal, TypeVar

from ..protocol import RideState

logger = logging.getLogger("rafik.events")

# --------------------------------------------------------------------------- #
# Événements typés (immuables : plusieurs abonnés reçoivent le même objet)
# --------------------------------------------------------------------------- #


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True, kw_only=True)
class Event:
    """Base de tous les événements. S'abonner à `Event` donne tous les événements (journal, trace)."""

    type: ClassVar[str] = "event"
    ride_id: str
    at: datetime = field(default_factory=_utcnow)


@dataclass(frozen=True, kw_only=True)
class RideStateChangedEvent(Event):
    type: ClassVar[str] = "ride_state_changed"
    previous: RideState
    new: RideState
    reason: str | None = None


@dataclass(frozen=True, kw_only=True)
class RouteDeviationEvent(Event):
    """Le véhicule s'écarte de l'itinéraire prévu."""

    type: ClassVar[str] = "route_deviation"
    lat: float
    lon: float
    distance_m: float  # écart à l'itinéraire prévu
    distance_to_destination_m: float | None = None  # contexte pour le gardien


@dataclass(frozen=True, kw_only=True)
class DestinationMovingAwayEvent(Event):
    """Le véhicule s'éloigne de la destination (la distance a augmenté plusieurs positions de suite)."""

    type: ClassVar[str] = "destination_moving_away"
    lat: float
    lon: float
    distance_to_destination_m: float
    delta_m: float  # augmentation TOTALE de la distance sur la série de positions
    consecutive_positions: int = 1  # longueur de la série (la « tendance »)


@dataclass(frozen=True, kw_only=True)
class ProlongedStopEvent(Event):
    """Le véhicule est à l'arrêt depuis trop longtemps."""

    type: ClassVar[str] = "prolonged_stop"
    lat: float
    lon: float
    stopped_for_s: float
    distance_to_destination_m: float | None = None  # contexte pour le gardien


@dataclass(frozen=True, kw_only=True)
class ShockSuspectedEvent(Event):
    """Un choc est suspecté (la règle d'urgence a jugé l'indice du capteur suffisant)."""

    type: ClassVar[str] = "shock_suspected"
    magnitude_g: float
    lat: float | None = None
    lon: float | None = None


@dataclass(frozen=True, kw_only=True)
class DriverDeclaredEvent(Event):
    type: ClassVar[str] = "driver_declared"
    kind: Literal["traffic", "detour", "breakdown", "accident"]
    details: str | None = None


@dataclass(frozen=True, kw_only=True)
class PassengerAnsweredEvent(Event):
    type: ClassVar[str] = "passenger_answered"
    question_id: str
    choice_id: str | None = None
    text: str | None = None


@dataclass(frozen=True, kw_only=True)
class DriverApproachingEvent(Event):
    """Le chauffeur est tout près du point de prise en charge : déclenche le « dernier mètre ».

    Publié UNE fois par approche (le service géo ré-arme l'événement si le chauffeur s'éloigne puis revient)."""

    type: ClassVar[str] = "driver_approaching"
    lat: float
    lon: float
    distance_m: float  # distance restante jusqu'au point de prise en charge
    # Seuil franchi (200 m « il approche », 50 m « il est là ») ; None si le seuil n'est pas précisé.
    threshold_m: float | None = None


@dataclass(frozen=True, kw_only=True)
class DistressReceivedEvent(Event):
    """Alerte silencieuse du passager."""

    type: ClassVar[str] = "distress_received"
    lat: float | None = None
    lon: float | None = None


ALL_EVENT_TYPES: tuple[type[Event], ...] = (
    RideStateChangedEvent,
    RouteDeviationEvent,
    DestinationMovingAwayEvent,
    ProlongedStopEvent,
    ShockSuspectedEvent,
    DriverDeclaredEvent,
    PassengerAnsweredEvent,
    DistressReceivedEvent,
    DriverApproachingEvent,
)

# --------------------------------------------------------------------------- #
# Bus
# --------------------------------------------------------------------------- #

E = TypeVar("E", bound=Event)


class EventBus:
    """publish / subscribe asynchrone.

    - Un abonné est un callback `async def cb(event)`, lié à une classe d'événement
      (les sous-classes comprises : `Event` = tout).
    - `publish` lance chaque callback dans sa propre tâche et rend la main tout de suite :
      un abonné lent (un agent qui appelle un LLM) ne bloque ni l'émetteur ni les autres abonnés.
    - Un callback qui lève une exception est journalisé, rien d'autre ne change.
    - Pas de garantie d'ordre entre deux callbacks d'un même abonné s'il est lent : à lui de
      sérialiser son traitement s'il en a besoin.
    """

    def __init__(self) -> None:
        self._subscribers: list[tuple[type[Event], Callable[[Any], Awaitable[None]]]] = []
        self._tasks: set[asyncio.Task[None]] = set()

    def subscribe(
        self, event_type: type[E], callback: Callable[[E], Awaitable[None]]
    ) -> Callable[[], None]:
        """Abonne `callback` à `event_type`. Retourne une fonction qui se désabonne."""
        if not (isinstance(event_type, type) and issubclass(event_type, Event)):
            raise TypeError(f"subscribe attend une classe d'événement, pas {event_type!r}")
        if not inspect.iscoroutinefunction(callback):
            raise TypeError("Le callback d'un abonné doit être asynchrone (async def)")

        entry = (event_type, callback)
        self._subscribers.append(entry)

        def unsubscribe() -> None:
            try:
                self._subscribers.remove(entry)
            except ValueError:  # déjà désabonné
                pass

        return unsubscribe

    async def publish(self, event: Event) -> None:
        """Prévient tous les abonnés concernés, sans attendre qu'ils aient fini."""
        loop = asyncio.get_running_loop()
        for event_type, callback in list(self._subscribers):  # copie : on peut (dés)abonner pendant l'envoi
            if isinstance(event, event_type):
                task = loop.create_task(self._run(callback, event))
                self._tasks.add(task)  # référence forte : sinon la tâche peut être ramassée avant la fin
                task.add_done_callback(self._tasks.discard)

    async def drain(self) -> None:
        """Attend la fin de tous les callbacks en cours, y compris ceux lancés entre-temps.
        Utile pour les tests et l'arrêt propre de l'application."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
            # `gather` d'une tâche DÉJÀ terminée ne rend pas la main à la boucle : sans ce `sleep(0)`, le callback qui
            # retire la tâche de `_tasks` n'a jamais son tour et cette boucle tourne à vide (bogue vu en Python 3.13).
            await asyncio.sleep(0)

    @staticmethod
    async def _run(callback: Callable[[Any], Awaitable[None]], event: Event) -> None:
        try:
            await callback(event)
        except Exception:  # noqa: BLE001 — un abonné défaillant ne doit jamais gêner les autres
            # Seulement le type et la course dans le journal, jamais le contenu de l'événement.
            logger.exception(
                "abonné %s en échec sur %s (ride=%s)",
                getattr(callback, "__qualname__", repr(callback)),
                event.type,
                event.ride_id,
            )
