"""Approche du chauffeur : publie `driver_approaching` sous 200 m (`early_trigger_m`) puis sous 50 m (`trigger_m`).

Calcul déterministe (distance grand cercle, sans LLM) : c'est le déclencheur du « dernier mètre » de
l'orchestrateur. Deux sources de positions alimentent le même calcul : les `position` envoyées par le
téléphone du chauffeur, et le rejeu GPS de démo (`vehicle_position`).

Règles :
- UN événement par seuil et par approche. Une fois publié, le moniteur n'en émet plus pour ce seuil tant que
  le chauffeur reste en dessous ; il est ré-armé quand le chauffeur repasse AU-DELÀ du seuil + `rearm_margin_m`
  (la marge évite qu'un GPS qui oscille autour du seuil fasse clignoter l'événement) ;
- si la première position connue est déjà sous le seuil le plus court, seul celui-là est publié (pas de doublon) ;
- seulement avant la prise en charge (`driver_assigned`, `driver_en_route`) et seulement si la course connaît
  son point de prise en charge (`Ride.pickup`, renseigné à la création) ;
- un nouveau chauffeur (remplacement) ou une course remise à zéro repart d'un moniteur neuf, donc ré-armé.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from ..core.events import DriverApproachingEvent, Event
from ..core.ride import Ride, RideRegistry, UnknownRide
from ..protocol import RideState
from .replay import GpsSample, Point, haversine_m

logger = logging.getLogger("rafik.approach")

Publisher = Callable[[Event], Awaitable[None]]

# États où l'approche a un sens : le passager n'est pas encore dans la voiture.
APPROACH_STATES = frozenset({RideState.DRIVER_ASSIGNED, RideState.DRIVER_EN_ROUTE})


class ApproachError(ValueError):
    """Paramètre d'approche invalide."""


@dataclass(frozen=True, kw_only=True)
class ApproachConfig:
    trigger_m: float = 50.0  # seuil « il est là » demandé par l'orchestrateur ; paramétrable
    # Seuil « il approche » (A-12 : 200 m puis 50 m). None : un seul seuil, comme avant.
    early_trigger_m: float | None = None
    rearm_margin_m: float = 30.0  # PROVISOIRE : marge avant de ré-armer l'événement

    def __post_init__(self) -> None:
        if not (math.isfinite(self.trigger_m) and self.trigger_m > 0):
            raise ApproachError("trigger_m doit être un nombre fini > 0")
        if self.early_trigger_m is not None and not (
            math.isfinite(self.early_trigger_m) and self.early_trigger_m > self.trigger_m
        ):
            raise ApproachError("early_trigger_m doit être un nombre fini strictement supérieur à trigger_m")
        if not (math.isfinite(self.rearm_margin_m) and self.rearm_margin_m >= 0):
            raise ApproachError("rearm_margin_m doit être un nombre fini >= 0")

    @property
    def rearm_m(self) -> float:
        return self.trigger_m + self.rearm_margin_m

    @property
    def early_rearm_m(self) -> float | None:
        return None if self.early_trigger_m is None else self.early_trigger_m + self.rearm_margin_m


class ApproachMonitor:
    """Surveille UNE course et UN chauffeur : publie `driver_approaching` une fois par approche."""

    def __init__(self, ride_id: str, pickup: Point, publish: Publisher, config: ApproachConfig | None = None) -> None:
        self._ride_id = ride_id
        self._pickup = pickup
        self._publish = publish
        self._cfg = config or ApproachConfig()
        self._armed = True  # seuil « il est là » (trigger_m)
        self._early_armed = self._cfg.early_trigger_m is not None  # seuil « il approche » (early_trigger_m)

    @property
    def armed(self) -> bool:
        return self._armed

    @property
    def early_armed(self) -> bool:
        return self._early_armed

    async def ingest(self, lat: float, lon: float, at: datetime | None = None) -> bool:
        """Traite une position. Retourne True si un événement vient d'être publié."""
        cfg = self._cfg
        distance = haversine_m((lat, lon), self._pickup)
        # Ré-armement d'abord : chaque seuil a sa propre marge.
        if not self._armed and distance > cfg.rearm_m:
            self._armed = True
        if cfg.early_trigger_m is not None and not self._early_armed and distance > cfg.early_rearm_m:
            self._early_armed = True

        threshold: float | None = None
        if self._armed and distance <= cfg.trigger_m:
            threshold = cfg.trigger_m
            self._armed = False  # d'abord : un échec de publication ne doit pas le republier à chaque position
            self._early_armed = False  # déjà tout près : « il approche » serait un doublon
        elif cfg.early_trigger_m is not None and self._early_armed and distance <= cfg.early_trigger_m:
            threshold = cfg.early_trigger_m
            self._early_armed = False
        if threshold is None:
            return False
        await self._publish(
            DriverApproachingEvent(
                ride_id=self._ride_id,
                lat=lat,
                lon=lon,
                distance_m=distance,
                threshold_m=threshold,
                at=at or datetime.now(timezone.utc),
            )
        )
        return True


@dataclass
class _Entry:
    ride: Ride  # identité de la course : une remise à zéro en crée une autre
    driver_id: str | None  # un remplacement donne un autre chauffeur
    monitor: ApproachMonitor


class ApproachTracker:
    """Un `ApproachMonitor` par course, créé à la demande à partir de `Ride.pickup`."""

    def __init__(self, rides: RideRegistry, publish: Publisher, config: ApproachConfig | None = None) -> None:
        self._rides = rides
        self._publish = publish
        self._cfg = config or ApproachConfig()
        self._entries: dict[str, _Entry] = {}

    def forget(self, ride_id: str) -> None:
        self._entries.pop(ride_id, None)

    async def ingest(self, ride_id: str, lat: float, lon: float, at: datetime | None = None) -> bool:
        """Position du chauffeur de cette course. Ignorée (False) si la course est inconnue, hors approche ou sans pickup."""
        try:
            ride = self._rides.get(ride_id)
        except UnknownRide:
            return False
        if ride.state not in APPROACH_STATES or ride.pickup is None:
            return False
        entry = self._entries.get(ride_id)
        if entry is None or entry.ride is not ride or entry.driver_id != ride.driver_id:
            entry = _Entry(
                ride=ride,
                driver_id=ride.driver_id,
                monitor=ApproachMonitor(ride_id, (ride.pickup.lat, ride.pickup.lon), self._publish, self._cfg),
            )
            self._entries[ride_id] = entry  # course neuve ou nouveau chauffeur : moniteur neuf, donc ré-armé
        return await entry.monitor.ingest(lat, lon, at)

    async def ingest_sample(self, sample: GpsSample) -> None:
        """Branchement du rejeu GPS (`PositionSink`)."""
        await self.ingest(sample.ride_id, sample.lat, sample.lon, sample.ts)
