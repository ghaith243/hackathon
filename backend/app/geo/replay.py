"""Rejeu GPS : fait avancer une voiture simulée sur un trajet, pour la démo (A-05).

Une tâche asyncio par course émet un point du trajet toutes les `interval_s / facteur` secondes :
  - un message `vehicle_position` part vers la salle de la course (mobiles) ;
  - le même échantillon est transmis au service géo (A-06) par un appel `on_position`.

Ce module ne calcule AUCUN écart à l'itinéraire, arrêt ou approche : c'est le rôle du service géo.
Il ne change pas non plus l'état de la course (passer à `arrived` à la fin du trajet est l'affaire
de l'orchestrateur de démo).

Pourquoi un appel direct (et pas le bus d'événements) pour le service géo : le calcul d'écart ou d'arrêt
prolongé dépend de l'ORDRE des positions, et le bus ne garantit pas l'ordre pour un abonné lent.
Les données brutes passent donc par un appel attendu point par point ; les faits dérivés (écart, arrêt)
seront, eux, publiés sur le bus par le service géo.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path

from ..core.rooms import RoomManager
from ..protocol import VehiclePosition

logger = logging.getLogger("rafik.replay")

DATA_DIR = Path(__file__).parent / "data"
DEFAULT_INTERVAL_S = 1.5  # entre 1 et 2 s, comme demandé
ALLOWED_FACTORS = (1, 2, 5)  # x1 / x2 / x5 pour raccourcir la démo
EARTH_RADIUS_M = 6_371_000.0
SAME_SPOT_M = 1.0  # sous cette distance, deux points sont « au même endroit »

Point = tuple[float, float]  # (latitude, longitude)


class RouteError(ValueError):
    """Trajet illisible ou invalide."""


class ReplayError(ValueError):
    """Paramètre de rejeu invalide (facteur de vitesse, intervalle)."""


# --------------------------------------------------------------------------- #
# Géométrie minimale : distance et cap entre DEUX points (pour la vitesse et la flèche de la carte)
# --------------------------------------------------------------------------- #


def haversine_m(a: Point, b: Point) -> float:
    """Distance en mètres entre deux points GPS (grand cercle sur une sphère)."""
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(h)))


def bearing_deg(a: Point, b: Point) -> float:
    """Cap initial de a vers b, en degrés [0, 360), 0 = nord."""
    lat1, lat2, dlon = math.radians(a[0]), math.radians(b[0]), math.radians(b[1] - a[1])
    y = math.sin(dlon) * math.cos(lat2)
    x = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dlon)
    return math.degrees(math.atan2(y, x)) % 360


# --------------------------------------------------------------------------- #
# Trajet
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Route:
    name: str
    points: tuple[Point, ...]

    def __post_init__(self) -> None:
        if len(self.points) < 2:
            raise RouteError(f"trajet {self.name!r} : il faut au moins 2 points")
        for i, p in enumerate(self.points):
            _check_point(self.name, i, p)


def _check_point(name: str, index: int, p: object) -> None:
    if (
        not isinstance(p, tuple | list)
        or len(p) != 2
        or any(isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v) for v in p)
    ):
        raise RouteError(f"trajet {name!r} : le point {index} doit être [latitude, longitude] (nombres)")
    if not -90 <= p[0] <= 90 or not -180 <= p[1] <= 180:
        raise RouteError(f"trajet {name!r} : le point {index} est hors limites (lat ∈ [-90, 90], lon ∈ [-180, 180])")


def load_route(path: str | Path) -> Route:
    """Charge un trajet depuis un JSON `{"name": ..., "points": [[lat, lon], ...]}`."""
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise RouteError(f"trajet illisible : {path.name} ({type(exc).__name__})") from exc
    except ValueError as exc:  # JSON mal formé
        raise RouteError(f"trajet {path.name} : JSON invalide") from exc
    if not isinstance(data, dict) or not isinstance(data.get("points"), list):
        raise RouteError(f"trajet {path.name} : il faut un objet avec une liste « points »")
    name = data.get("name")
    return Route(
        name=name if isinstance(name, str) and name else path.stem,
        points=tuple((p[0], p[1]) if isinstance(p, list) and len(p) == 2 else p for p in data["points"]),
    )


# --------------------------------------------------------------------------- #
# Rejeu
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class GpsSample:
    """Ce que reçoit le service géo à chaque nouvelle position."""

    ride_id: str
    lat: float
    lon: float
    # Vitesse du véhicule (indépendante du facteur de rejeu). None si la source ne la fournit pas
    # (téléphone réel) : le service géo la dérive alors des positions.
    speed_mps: float | None
    heading_deg: float | None  # None tant qu'on n'a pas bougé
    ts: datetime  # instant de la mesure (rejeu : instant réel de l'émission)
    # Facteur de rejeu : à x5, les durées réelles sont 5 fois plus courtes que celles du véhicule.
    # Le service géo multiplie les durées par ce facteur ; 1 pour une vraie position.
    speed_factor: int = 1


PositionSink = Callable[[GpsSample], Awaitable[None]]


class ReplayState(StrEnum):
    """États du rejeu (distincts de ceux de la course)."""

    IDLE = "idle"
    RUNNING = "running"
    PAUSED = "paused"
    STOPPED = "stopped"
    FINISHED = "finished"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class GpsReplayer:
    """Rejeu d'un trajet pour UNE course. Les commandes sont idempotentes (double clic sans effet)."""

    def __init__(
        self,
        ride_id: str,
        route: Route,
        rooms: RoomManager,
        *,
        on_position: PositionSink | None = None,
        interval_s: float = DEFAULT_INTERVAL_S,
        speed_factor: int = 1,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not interval_s > 0:
            raise ReplayError("interval_s doit être strictement positif")
        self._ride_id = ride_id
        self._route = route
        self._rooms = rooms
        self._on_position = on_position
        self._interval_s = interval_s
        self._factor = self._check_factor(speed_factor)
        self._sleep = sleep  # injectable : les tests vérifient les délais sans attendre
        self._clock = clock or _utcnow  # injectable : horodatages reproductibles en test

        self._state = ReplayState.IDLE
        self._task: asyncio.Task[None] | None = None
        self._holding = False  # véhicule immobilisé (panne, choc) : on répète la position, vitesse 0
        self._gate = asyncio.Event()  # levé = le rejeu avance ; baissé = en pause
        self._next_index = 0  # prochain point à émettre dans la route courante
        self._last: Point | None = None  # dernière position émise
        self._last_heading: float | None = None

    # ------------------------------------------------------------------ lecture

    @property
    def state(self) -> ReplayState:
        return self._state

    @property
    def speed_factor(self) -> int:
        return self._factor

    @property
    def route(self) -> Route:
        return self._route

    @property
    def holding(self) -> bool:
        return self._holding

    # ------------------------------------------------------------------ commandes

    def start(self) -> None:
        """Démarre depuis le premier point (aussi après un arrêt ou une fin). Sans effet si déjà en cours."""
        if self._state in (ReplayState.RUNNING, ReplayState.PAUSED):
            return
        self._next_index = 0
        self._last = None
        self._last_heading = None
        self._holding = False
        self._gate.set()
        self._state = ReplayState.RUNNING
        self._task = asyncio.get_running_loop().create_task(self._run(), name=f"gps-replay-{self._ride_id}")

    def pause(self) -> None:
        if self._state is ReplayState.RUNNING:
            self._state = ReplayState.PAUSED
            self._gate.clear()

    def resume(self) -> None:
        if self._state is ReplayState.PAUSED:
            self._state = ReplayState.RUNNING
            self._gate.set()

    def hold(self) -> None:
        """Immobilise le véhicule (panne, choc) : la position est répétée à chaque tick avec une vitesse de 0.

        Ce n'est pas une pause : en pause plus aucune position n'est émise, donc le service géo ne verrait
        jamais d'arrêt prolongé. Sans effet si le rejeu n'est pas en cours."""
        if self._state in (ReplayState.RUNNING, ReplayState.PAUSED):
            self._holding = True

    def release(self) -> None:
        """Le véhicule repart du point où il s'est arrêté (rien n'est sauté ni répété)."""
        self._holding = False

    async def stop(self) -> None:
        """Arrête le rejeu et attend la fin de la tâche : plus rien n'est émis après le retour."""
        task = self._task
        if self._state in (ReplayState.RUNNING, ReplayState.PAUSED):
            self._state = ReplayState.STOPPED
            if task is not None and not task.done():
                task.cancel()
        if task is not None:
            await asyncio.wait({task})
            self._task = None

    async def wait(self) -> None:
        """Rend la main quand le rejeu est terminé ou arrêté (utile pour les tests et la démo)."""
        if self._task is not None:
            await asyncio.wait({self._task})

    def set_speed(self, factor: int) -> None:
        """Change le facteur (1, 2 ou 5) ; pris en compte dès l'attente suivante."""
        self._factor = self._check_factor(factor)

    def switch_route(self, route: Route) -> None:
        """Bascule sur un autre trajet (déviation). En marche, la voiture continue depuis le point du
        nouveau trajet le plus proche de sa dernière position (pas de saut au début du nouveau trajet)."""
        if self._state not in (ReplayState.RUNNING, ReplayState.PAUSED):
            self._route = route  # sera utilisé au prochain start()
            return
        index = 0
        if self._last is not None:
            distances = [haversine_m(self._last, p) for p in route.points]
            index = min(range(len(distances)), key=distances.__getitem__)
            if distances[index] < SAME_SPOT_M:
                index += 1  # on est déjà sur ce point : l'émettre à nouveau ferait un faux arrêt
        self._route = route
        self._next_index = index

    # ------------------------------------------------------------------ boucle

    @staticmethod
    def _check_factor(factor: int) -> int:
        if isinstance(factor, bool) or factor not in ALLOWED_FACTORS:
            raise ReplayError(f"facteur de vitesse non autorisé : {factor!r} (permis : {ALLOWED_FACTORS})")
        return int(factor)

    async def _run(self) -> None:
        try:
            while True:
                await self._gate.wait()  # point de pause : rien n'est émis tant que le rejeu est en pause
                if self._holding and self._last is not None:
                    await self._emit(self._advance(self._last))  # même point : vitesse 0, cap conservé
                    await self._sleep(self._interval_s / self._factor)
                    continue
                points = self._route.points
                if self._next_index >= len(points):
                    break
                sample = self._advance(points[self._next_index])
                self._next_index += 1  # avant tout await : l'état reste cohérent si on bascule de trajet
                await self._emit(sample)
                if self._next_index >= len(self._route.points):
                    break
                await self._sleep(self._interval_s / self._factor)
            self._state = ReplayState.FINISHED
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # un bug ici ne doit pas faire de bruit dans la boucle d'événements
            logger.error("rejeu GPS interrompu (%s) pour la course %s", type(exc).__name__, self._ride_id)
            self._state = ReplayState.FINISHED

    def _advance(self, point: Point) -> GpsSample:
        """Construit l'échantillon pour `point` : vitesse et cap calculés depuis la position précédente."""
        previous = self._last
        if previous is None:
            speed, heading = 0.0, None
        else:
            distance = haversine_m(previous, point)
            speed = distance / self._interval_s  # vitesse du véhicule, pas de la lecture
            heading = bearing_deg(previous, point) if distance > 0 else self._last_heading
        if heading is not None:
            heading = round(heading, 1) % 360  # 359.97 arrondi donnerait 360.0, interdit par le contrat
        self._last, self._last_heading = point, heading
        return GpsSample(
            ride_id=self._ride_id,
            lat=point[0],
            lon=point[1],
            speed_mps=round(speed, 2),
            heading_deg=heading,
            ts=self._clock(),
            speed_factor=self._factor,
        )

    async def _emit(self, sample: GpsSample) -> None:
        """Mobiles d'abord, puis service géo. Une panne de l'un ne bloque ni l'autre ni le rejeu."""
        message = VehiclePosition(
            lat=sample.lat, lon=sample.lon, speed_mps=sample.speed_mps, heading_deg=sample.heading_deg, ts=sample.ts
        )
        try:
            await self._rooms.broadcast(self._ride_id, message)
        except Exception as exc:
            logger.warning("diffusion de la position impossible (%s) pour la course %s", type(exc).__name__, self._ride_id)
        if self._on_position is not None:
            try:
                await self._on_position(sample)
            except Exception as exc:
                logger.warning(
                    "service géo en erreur (%s) pour la course %s", type(exc).__name__, self._ride_id
                )
