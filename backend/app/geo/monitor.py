"""Détection d'écart, d'éloignement et d'arrêt (A-06).

À chaque position reçue du rejeu GPS (ou, plus tard, d'un vrai téléphone), on calcule par simple géométrie :
  - la distance à l'itinéraire prévu,
  - la distance à la destination,
  - la durée d'arrêt (vitesse proche de zéro),
et on publie sur le bus d'événements `route_deviation`, `destination_moving_away` et `prolonged_stop`.

Tout est déterministe : aucun appel à un LLM, aucun réseau, aucun coût. Le résultat ne dépend que des
positions reçues et des seuils de `MonitorConfig`. C'est ce qui permet de garantir la sûreté même quand
l'IA est indisponible : le gardien (LLM) reçoit des FAITS déjà calculés, il ne les calcule pas.

Les coordonnées sont d'abord projetées en mètres (UTM 32 N via pyproj, cf. projection.py) : Shapely travaille
en géométrie plane, il ne sait pas ce qu'est un degré de longitude.

Itinéraires alternatifs (A-12) : une position proche de l'une des alternatives calculées à la création de la course
n'est PAS un écart (le chauffeur a pris une autre route raisonnable) ; seul l'écart au plus proche de tous les
itinéraires compte. Confirmation : `deviation_confirm_positions` positions consécutives au-delà du seuil avant de
publier (1 = comme avant).
"""

from __future__ import annotations

import logging
import math
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from shapely.geometry import LineString, Point

from ..core.events import (
    DestinationMovingAwayEvent,
    Event,
    ProlongedStopEvent,
    RouteDeviationEvent,
)
from .projection import LocalProjection, make_projection  # noqa: F401 — LocalProjection reste importable d'ici
from .replay import GpsSample

if TYPE_CHECKING:
    from ..core.ride import Ride

logger = logging.getLogger("rafik.monitor")

LatLon = tuple[float, float]
Publisher = Callable[[Event], Awaitable[None]]


class MonitorError(ValueError):
    """Configuration ou itinéraire invalide."""


# --------------------------------------------------------------------------- #
# Seuils (tous des paramètres)
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, kw_only=True)
class MonitorConfig:
    deviation_threshold_m: float = 300.0  # écart à l'itinéraire au-delà duquel on publie route_deviation
    # Anti-répétition : l'écart est « terminé » quand la voiture repasse sous seuil × ratio. Sans cette marge,
    # une voiture qui oscille autour du seuil republierait l'événement à chaque franchissement.
    deviation_clear_ratio: float = 0.8
    # Nombre de positions consécutives au-delà du seuil avant de publier route_deviation. 1 = immédiat (rejeu de
    # démo, propre) ; plus pour un vrai GPS, en complément du filtre `GpsFilter`.
    deviation_confirm_positions: int = 1
    moving_away_streak: int = 5  # nombre de hausses consécutives de la distance à la destination
    # Hausse totale minimale sur la série : sans elle, le bruit GPS d'une voiture à l'arrêt ferait
    # régulièrement 5 hausses de suite par hasard.
    moving_away_min_delta_m: float = 50.0
    stop_speed_mps: float = 0.5  # en dessous, le véhicule est considéré à l'arrêt (≈ 1,8 km/h)
    stop_duration_s: float = 180.0  # durée d'arrêt (temps véhicule) au-delà de laquelle on publie prolonged_stop

    def __post_init__(self) -> None:
        if not self.deviation_threshold_m > 0:
            raise MonitorError("deviation_threshold_m doit être strictement positif")
        if not 0 < self.deviation_clear_ratio < 1:
            raise MonitorError("deviation_clear_ratio doit être strictement entre 0 et 1")
        if (
            isinstance(self.deviation_confirm_positions, bool)
            or not isinstance(self.deviation_confirm_positions, int)
            or self.deviation_confirm_positions < 1
        ):
            raise MonitorError("deviation_confirm_positions doit être un entier ≥ 1")
        if isinstance(self.moving_away_streak, bool) or not isinstance(self.moving_away_streak, int) or self.moving_away_streak < 1:
            raise MonitorError("moving_away_streak doit être un entier ≥ 1")
        if not self.moving_away_min_delta_m >= 0:
            raise MonitorError("moving_away_min_delta_m doit être positif ou nul")
        if not self.stop_speed_mps >= 0:
            raise MonitorError("stop_speed_mps doit être positif ou nul")
        if not self.stop_duration_s > 0:
            raise MonitorError("stop_duration_s doit être strictement positif")


# --------------------------------------------------------------------------- #
# Moniteur d'une course
# --------------------------------------------------------------------------- #


class RideMonitor:
    """Surveille UNE course. `ingest` a la signature du `on_position` du rejeu GPS (A-05).

    Chaque anomalie est publiée UNE fois par « épisode » : l'événement n'est republié qu'une fois la situation
    revenue à la normale (écart refermé, série brisée, véhicule reparti).
    """

    def __init__(
        self,
        ride_id: str,
        planned_route: Sequence[LatLon],
        destination: LatLon,
        publish: Publisher,
        config: MonitorConfig | None = None,
        alternatives: Sequence[Sequence[LatLon]] = (),
    ) -> None:
        if len(planned_route) < 2:
            # Une vérification de sûreté qui se désactiverait en silence serait pire qu'une erreur franche.
            raise MonitorError("l'itinéraire prévu doit avoir au moins 2 points")
        self._ride_id = ride_id
        self._publish = publish
        self.config = config or MonitorConfig()

        lat0 = sum(p[0] for p in planned_route) / len(planned_route)
        lon0 = sum(p[1] for p in planned_route) / len(planned_route)
        self._proj = make_projection(lat0, lon0)
        self._route = LineString([self._proj.to_xy(*p) for p in planned_route])
        # Alternatives : une polyligne de moins de 2 points est ignorée (rien à mesurer), jamais une erreur.
        self._alternatives = [
            LineString([self._proj.to_xy(*p) for p in alt]) for alt in alternatives if len(alt) >= 2
        ]
        self._dest = Point(self._proj.to_xy(*destination))

        # État entre deux positions
        self._prev_xy: tuple[float, float] | None = None
        self._prev_ts = None
        self._prev_dest_distance: float | None = None
        self._deviation_active = False
        self._deviation_streak = 0
        self._away_streak = 0
        self._away_start_distance = 0.0
        self._away_reported = False
        self._stopped_s = 0.0
        self._stop_reported = False

    @classmethod
    def from_ride(cls, ride: Ride, publish: Publisher, config: MonitorConfig | None = None) -> RideMonitor:
        return cls(
            ride.ride_id,
            ride.planned_route,
            (ride.destination.lat, ride.destination.lon),
            publish,
            config,
            alternatives=ride.alternative_routes,
        )

    # ------------------------------------------------------------------ entrée

    async def ingest(self, sample: GpsSample) -> None:
        """Traite une position : met à jour l'état, puis publie les événements déclenchés (dans cet ordre :
        écart, éloignement, arrêt)."""
        events = self._update(sample)
        for event in events:
            try:
                await self._publish(event)
            except Exception as exc:  # noqa: BLE001 — la détection continue même si le bus est en panne
                logger.error(
                    "publication de %s impossible (%s) pour la course %s", event.type, type(exc).__name__, self._ride_id
                )

    # ------------------------------------------------------------------ calcul (synchrone)

    def _update(self, s: GpsSample) -> list[Event]:
        cfg = self.config
        if self._prev_ts is not None and s.ts < self._prev_ts:
            logger.debug("position antérieure à la précédente ignorée (course %s)", self._ride_id)
            return []

        xy = self._proj.to_xy(s.lat, s.lon)
        point = Point(xy)
        # Distance au tracé (segments, pas au sommet le plus proche), le plus proche de TOUS les itinéraires connus.
        route_distance = min(line.distance(point) for line in (self._route, *self._alternatives))
        dest_distance = point.distance(self._dest)

        # Temps « véhicule » écoulé : l'écart entre les horodatages multiplié par le facteur de rejeu.
        elapsed = 0.0
        if self._prev_ts is not None:
            elapsed = (s.ts - self._prev_ts).total_seconds() * s.speed_factor
        speed = s.speed_mps
        if speed is None and self._prev_xy is not None and elapsed > 0:
            speed = math.dist(self._prev_xy, xy) / elapsed  # la source ne la donne pas : on la dérive

        events: list[Event] = []

        # --- écart à l'itinéraire -------------------------------------------------
        if not self._deviation_active:
            if route_distance > cfg.deviation_threshold_m:
                self._deviation_streak += 1
            else:
                self._deviation_streak = 0
            if self._deviation_streak >= cfg.deviation_confirm_positions:
                self._deviation_active = True
                self._deviation_streak = 0
                events.append(
                    RouteDeviationEvent(
                        ride_id=self._ride_id,
                        at=s.ts,
                        lat=s.lat,
                        lon=s.lon,
                        distance_m=round(route_distance, 1),
                        distance_to_destination_m=round(dest_distance, 1),
                    )
                )
        elif route_distance <= cfg.deviation_threshold_m * cfg.deviation_clear_ratio:
            self._deviation_active = False
            self._deviation_streak = 0

        # --- éloignement de la destination ---------------------------------------
        if self._prev_dest_distance is not None:
            if dest_distance > self._prev_dest_distance:
                if self._away_streak == 0:
                    self._away_start_distance = self._prev_dest_distance
                self._away_streak += 1
            else:
                self._away_streak = 0
                self._away_reported = False
            total_increase = dest_distance - self._away_start_distance
            if (
                self._away_streak >= cfg.moving_away_streak
                and not self._away_reported
                and total_increase >= cfg.moving_away_min_delta_m
            ):
                self._away_reported = True
                events.append(
                    DestinationMovingAwayEvent(
                        ride_id=self._ride_id,
                        at=s.ts,
                        lat=s.lat,
                        lon=s.lon,
                        distance_to_destination_m=round(dest_distance, 1),
                        delta_m=round(total_increase, 1),
                        consecutive_positions=self._away_streak,
                    )
                )

        # --- arrêt prolongé --------------------------------------------------------
        if speed is not None:  # vitesse inconnue (première position sans vitesse) : on ne conclut rien
            if speed < cfg.stop_speed_mps:
                self._stopped_s += elapsed
            else:
                self._stopped_s = 0.0
                self._stop_reported = False
            if self._stopped_s >= cfg.stop_duration_s and not self._stop_reported:
                self._stop_reported = True
                events.append(
                    ProlongedStopEvent(
                        ride_id=self._ride_id,
                        at=s.ts,
                        lat=s.lat,
                        lon=s.lon,
                        stopped_for_s=round(self._stopped_s, 1),
                        distance_to_destination_m=round(dest_distance, 1),
                    )
                )

        self._prev_xy, self._prev_ts, self._prev_dest_distance = xy, s.ts, dest_distance
        return events
