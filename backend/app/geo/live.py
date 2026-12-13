"""Positions d'un VRAI téléphone de chauffeur (A-12) : filtrer, puis surveiller.

    position (téléphone) → filtre GPS → [position acceptée] → moniteur d'écart (Shapely/UTM, itinéraires alternatifs)

Le rejeu GPS de démo ne passe pas ici : il est propre et alimente directement le moniteur de la démo. Ce service
est PAR COURSE : filtre et moniteur sont recréés quand la course change (remise à zéro, remplacement de chauffeur).
Rien ici n'appelle un service externe ni un LLM.
"""

from __future__ import annotations

import logging
from datetime import datetime

from ..core.ride import RideRegistry, UnknownRide
from ..protocol import RideState
from .filtering import GpsFilter, GpsFilterConfig, Verdict
from .monitor import MonitorConfig, Publisher, RideMonitor
from .replay import GpsSample

logger = logging.getLogger("rafik.live")

# La surveillance d'écart n'a de sens que passager à bord.
MONITORED_STATES = frozenset({RideState.PICKED_UP, RideState.IN_PROGRESS})


class LiveGeo:
    def __init__(
        self,
        rides: RideRegistry,
        publish: Publisher,
        *,
        filter_config: GpsFilterConfig | None = None,
        monitor_config: MonitorConfig | None = None,
    ) -> None:
        self._rides = rides
        self._publish = publish
        self._filter_config = filter_config or GpsFilterConfig()
        self._monitor_config = monitor_config or MonitorConfig()
        self._filters: dict[str, GpsFilter] = {}
        self._monitors: dict[str, tuple[object, str | None, RideMonitor]] = {}  # (course, chauffeur, moniteur)

    def forget(self, ride_id: str) -> None:
        self._filters.pop(ride_id, None)
        self._monitors.pop(ride_id, None)

    def accept(self, ride_id: str, lat: float, lon: float, ts: datetime, accuracy_m: float | None = None) -> Verdict:
        """Filtre seulement (sans surveillance). Un filtre par course."""
        gps_filter = self._filters.setdefault(ride_id, GpsFilter(self._filter_config))
        return gps_filter.accept(lat, lon, ts, accuracy_m)

    async def ingest(
        self,
        ride_id: str,
        lat: float,
        lon: float,
        ts: datetime,
        *,
        speed_mps: float | None = None,
        heading_deg: float | None = None,
        accuracy_m: float | None = None,
    ) -> Verdict:
        """Filtre la position ; si elle est acceptée et que la course est surveillable, la donne au moniteur.
        Retourne le verdict du filtre (l'appelant ne relaie que les positions `ACCEPTED`)."""
        verdict = self.accept(ride_id, lat, lon, ts, accuracy_m)
        if verdict is not Verdict.ACCEPTED:
            logger.debug("position ignorée (%s) ride=%s", verdict.value, ride_id)
            return verdict
        try:
            ride = self._rides.get(ride_id)
        except UnknownRide:
            return verdict
        if ride.state not in MONITORED_STATES or len(ride.planned_route) < 2:
            return verdict
        entry = self._monitors.get(ride_id)
        if entry is None or entry[0] is not ride or entry[1] != ride.driver_id:
            entry = (ride, ride.driver_id, RideMonitor.from_ride(ride, self._publish, self._monitor_config))
            self._monitors[ride_id] = entry
        sample = GpsSample(
            ride_id=ride_id, lat=lat, lon=lon, speed_mps=speed_mps, heading_deg=heading_deg, ts=ts, speed_factor=1
        )
        await entry[2].ingest(sample)
        return verdict
