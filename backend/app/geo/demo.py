"""Déclencheurs de démo : rejouer à la demande les scénarios déviation, panne, choc, et remettre à zéro (A-07).

Scénario `approach` (dernier mètre) : la course repart à `driver_en_route` et le véhicule rejoue un trajet d'approche
qui converge vers le point de prise en charge ; `driver_approaching` est publié par le service d'approche
(geo/approach.py), comme avec un vrai chauffeur. Un autre scénario, ou `reset`, ramène la course en trajet normal.

Règle : AUCUN raccourci. Un scénario ne publie jamais lui-même sur le bus les événements de panne ou de choc :
  - `breakdown` et `shock` fabriquent le message qu'un vrai téléphone enverrait (`driver_declaration`,
    `impact_hint`) et le font passer par `inject`, c'est-à-dire par `handle_message` de main.py : mêmes contrôles
    de droits, même relais à la salle, mêmes événements publiés que pour un vrai message ;
  - `deviation` change seulement le trajet rejoué : `route_deviation` puis `destination_moving_away` sont
    publiés par le moniteur (A-06), comme en vrai ;
  - `reset` fait passer la course par de vraies transitions du registre (donc de vrais `ride_state`).
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path

from ..core.ride import RideRegistry
from ..core.rooms import RoomManager
from ..protocol import AnyClientMessage, DriverDeclaration, ImpactHint, Place, Role, RideState
from .approach import ApproachTracker
from .monitor import MonitorConfig, Publisher, RideMonitor
from .replay import ALLOWED_FACTORS, DATA_DIR, DEFAULT_INTERVAL_S, GpsReplayer, Route, load_route

logger = logging.getLogger("rafik.demo")

NORMAL_ROUTE_FILE = "route_normal.json"
DEVIATED_ROUTE_FILE = "route_deviated.json"  # s'éloigne de l'itinéraire puis de la destination
APPROACH_ROUTE_FILE = "route_approach.json"  # converge vers le point de prise en charge (= début de route_normal)

DEMO_PASSENGER_ID = "demo-passenger"
DEMO_DRIVER_ID = "demo-driver"
DEMO_PRICE_MILLIMES = 14_500  # valeur de l'exemple du contrat (14,5 TND)
DEMO_SHOCK_G = 4.7  # choc fort : valeur de l'exemple du contrat
DEMO_BREAKDOWN_DETAILS = "Panne moteur (démo)"
DEMO_RESET_REASON = "demo_reset"

# Montée de la course jusqu'au trajet en cours, par de vraies transitions de la machine à états.
_APPROACH_PROGRESS = (
    RideState.DRIVER_ASSIGNED,
    RideState.DRIVER_EN_ROUTE,
)
_RIDE_PROGRESS = (
    RideState.DRIVER_ASSIGNED,
    RideState.DRIVER_EN_ROUTE,
    RideState.DRIVER_ARRIVED,
    RideState.PICKED_UP,
    RideState.IN_PROGRESS,
)


class DemoScenario(StrEnum):
    DEVIATION = "deviation"
    BREAKDOWN = "breakdown"
    SHOCK = "shock"
    APPROACH = "approach"
    RESET = "reset"


# Envoie un message client au nom d'un rôle, par le chemin réel (droits, relais, événements).
Inject = Callable[[str, Role, AnyClientMessage], Awaitable[None]]


@dataclass(frozen=True)
class DemoResult:
    ride_id: str
    scenario: DemoScenario
    applied: bool  # False : scénario déjà actif, rien n'a été rejoué
    replay_state: str
    ride_state: str

    def as_dict(self) -> dict[str, str | bool]:
        return {
            "ride_id": self.ride_id,
            "scenario": self.scenario.value,
            "applied": self.applied,
            "replay_state": self.replay_state,
            "ride_state": self.ride_state,
        }


@dataclass(frozen=True)
class DemoOptions:
    enabled: bool = True
    speed_factor: int = 1
    interval_s: float = DEFAULT_INTERVAL_S
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    clock: Callable[[], datetime] | None = None
    routes_dir: Path = DATA_DIR

    @classmethod
    def from_env(cls) -> DemoOptions:
        """RAFIK_DEMO=0 désactive les déclencheurs ; RAFIK_DEMO_SPEED = 1, 2 ou 5 (raccourcit la démo)."""
        enabled = os.environ.get("RAFIK_DEMO", "1").strip() != "0"
        raw = os.environ.get("RAFIK_DEMO_SPEED", "1").strip()
        try:
            speed = int(raw)
        except ValueError:
            raise ValueError(f"RAFIK_DEMO_SPEED doit être l'un de {ALLOWED_FACTORS}, pas {raw!r}") from None
        if speed not in ALLOWED_FACTORS:
            raise ValueError(f"RAFIK_DEMO_SPEED doit être l'un de {ALLOWED_FACTORS}, pas {raw!r}")
        return cls(enabled=enabled, speed_factor=speed)


@dataclass
class _Session:
    replayer: GpsReplayer
    monitor: RideMonitor | None  # None pendant l'approche (pas encore de trajet à surveiller)
    active: set[DemoScenario]
    approach: bool = False  # session « chauffeur en route vers le passager » plutôt que « trajet en cours »


class DemoController:
    """Une session de démo par course : course du registre + rejeu GPS + moniteur."""

    def __init__(
        self,
        rooms: RoomManager,
        rides: RideRegistry,
        publish: Publisher,
        inject: Inject,
        options: DemoOptions | None = None,
        approach: ApproachTracker | None = None,
        monitor_config: MonitorConfig | None = None,
    ) -> None:
        self._monitor_config = monitor_config
        self._rooms = rooms
        self._rides = rides
        self._publish = publish
        self._inject = inject
        self._opts = options or DemoOptions()
        self._approach = approach or ApproachTracker(rides, publish)
        # Chargés au démarrage : un fichier de trajet absent ou invalide doit se voir tout de suite.
        self._normal: Route = load_route(self._opts.routes_dir / NORMAL_ROUTE_FILE)
        self._deviated: Route = load_route(self._opts.routes_dir / DEVIATED_ROUTE_FILE)
        self._approach_route: Route = load_route(self._opts.routes_dir / APPROACH_ROUTE_FILE)
        self._sessions: dict[str, _Session] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    # ------------------------------------------------------------------ lecture

    def replayer(self, ride_id: str) -> GpsReplayer | None:
        session = self._sessions.get(ride_id)
        return session.replayer if session else None

    # ------------------------------------------------------------------ déclenchement

    async def trigger(self, ride_id: str, scenario: DemoScenario) -> DemoResult:
        # Un verrou par course : deux déclenchements simultanés (POST + WebSocket) ne s'entremêlent pas.
        async with self._locks.setdefault(ride_id, asyncio.Lock()):
            session = self._sessions.get(ride_id)
            want_approach = scenario is DemoScenario.APPROACH
            if scenario is DemoScenario.RESET or session is None or session.approach != want_approach:
                # Un premier déclencheur démarre la course de démo ; passer de l'approche au trajet (ou l'inverse)
                # repart d'une course neuve.
                session = await self._reset(ride_id, approach=want_approach)
                if scenario is DemoScenario.RESET:
                    return self._result(ride_id, scenario, True, session)
                if want_approach:
                    session.active.add(scenario)
                    return self._result(ride_id, scenario, True, session)
            if scenario in session.active:
                return self._result(ride_id, scenario, False, session)

            if scenario is DemoScenario.DEVIATION:
                session.replayer.switch_route(self._deviated)
            elif scenario is DemoScenario.BREAKDOWN:
                session.replayer.hold()  # la voiture s'arrête…
                try:
                    await self._inject(
                        ride_id, Role.DRIVER, DriverDeclaration(kind="breakdown", details=DEMO_BREAKDOWN_DETAILS)
                    )  # …et le chauffeur le déclare
                except Exception:
                    session.replayer.release()
                    raise
            elif scenario is DemoScenario.SHOCK:
                await self._inject(
                    ride_id, Role.PASSENGER, ImpactHint(magnitude_g=DEMO_SHOCK_G, ts=self._now())
                )  # le téléphone du passager détecte le choc…
                session.replayer.hold()  # …et la vitesse tombe à zéro
            session.active.add(scenario)
            return self._result(ride_id, scenario, True, session)

    async def shutdown(self) -> None:
        """Arrête tous les rejeux (arrêt de l'application)."""
        sessions, self._sessions = list(self._sessions.values()), {}
        for session in sessions:
            await session.replayer.stop()

    # ------------------------------------------------------------------ interne

    def _now(self) -> datetime:
        return self._opts.clock() if self._opts.clock else datetime.now(timezone.utc)

    async def _reset(self, ride_id: str, *, approach: bool = False) -> _Session:
        """Course neuve à `requested`, montée par de vraies transitions (jusqu'à `in_progress`, ou `driver_en_route`
        pour l'approche), rejeu depuis le début."""
        old = self._sessions.pop(ride_id, None)
        if old is not None:
            await old.replayer.stop()  # plus aucune position de l'ancien rejeu ne doit partir

        if self._rides.has(ride_id):
            await self._rides.reset(ride_id, reason=DEMO_RESET_REASON)
        else:
            self._rides.create(
                ride_id,
                passenger_id=DEMO_PASSENGER_ID,
                destination=Place(lat=self._normal.points[-1][0], lon=self._normal.points[-1][1]),
                price_millimes=DEMO_PRICE_MILLIMES,
                planned_route=self._normal.points,
                pickup=self._pickup(),
            )
        ride = self._rides.get(ride_id)
        if ride.pickup is None:  # course préexistante sans point de prise en charge : celui de la démo
            ride.pickup = self._pickup()
        self._approach.forget(ride_id)
        for target in _APPROACH_PROGRESS if approach else _RIDE_PROGRESS:
            await self._rides.transition(
                ride_id, target, driver_id=DEMO_DRIVER_ID if target is RideState.DRIVER_ASSIGNED else None
            )

        monitor = None if approach else RideMonitor(ride_id, self._normal.points, self._normal.points[-1], self._publish, self._monitor_config)
        replayer = GpsReplayer(
            ride_id,
            self._approach_route if approach else self._normal,
            self._rooms,
            on_position=self._approach.ingest_sample if approach else monitor.ingest,
            interval_s=self._opts.interval_s,
            speed_factor=self._opts.speed_factor,
            sleep=self._opts.sleep,
            clock=self._opts.clock,
        )
        session = _Session(replayer=replayer, monitor=monitor, active=set(), approach=approach)
        self._sessions[ride_id] = session
        replayer.start()
        return session

    def _pickup(self) -> Place:
        """Point de prise en charge de la démo : le départ du trajet normal (l'approche y converge)."""
        return Place(lat=self._normal.points[0][0], lon=self._normal.points[0][1])

    def _result(self, ride_id: str, scenario: DemoScenario, applied: bool, session: _Session) -> DemoResult:
        return DemoResult(
            ride_id=ride_id,
            scenario=scenario,
            applied=applied,
            replay_state=session.replayer.state.value,
            ride_state=self._rides.get(ride_id).state.value,
        )
