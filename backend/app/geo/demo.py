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
from .replay import ALLOWED_FACTORS, DATA_DIR, DEFAULT_INTERVAL_S, GpsReplayer, ReplayState, Route, load_route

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
    START = "start"  # le chauffeur a fait monter le passager : prise en charge, puis trajet jusqu'à la destination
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
    watcher: asyncio.Task[None] | None = None  # fin du rejeu → chauffeur arrivé (approche) ou course arrivée (trajet)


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
            if scenario is DemoScenario.START:
                session = await self._start_trip(ride_id, session)
                return self._result(ride_id, scenario, True, session)
            want_approach = scenario is DemoScenario.APPROACH
            if want_approach and self._just_assigned(ride_id, session):
                # Le chauffeur accepte une course que le passager vient de confirmer : on la CONTINUE (en route),
                # sans repartir d'une course neuve (le passager n'entend pas « course demandée » une seconde fois).
                session = await self._continue_to_pickup(ride_id, session)
                session.active.add(scenario)
                return self._result(ride_id, scenario, True, session)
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
            self._stop_watcher(session)
            await session.replayer.stop()

    # ------------------------------------------------------------------ interne

    def _now(self) -> datetime:
        return self._opts.clock() if self._opts.clock else datetime.now(timezone.utc)

    async def _reset(self, ride_id: str, *, approach: bool = False) -> _Session:
        """Course neuve à `requested`, montée par de vraies transitions (jusqu'à `in_progress`, ou `driver_en_route`
        pour l'approche), rejeu depuis le début."""
        old = self._sessions.pop(ride_id, None)
        if old is not None:
            self._stop_watcher(old)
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

        return self._start_replay(ride_id, approach=approach)

    def _start_replay(self, ride_id: str, *, approach: bool) -> _Session:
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
        session.watcher = asyncio.get_running_loop().create_task(
            self._finish_when_replay_ends(ride_id, session), name=f"demo-end-{ride_id}"
        )
        return session

    def _just_assigned(self, ride_id: str, session: _Session | None) -> bool:
        if not self._rides.has(ride_id) or self._rides.get(ride_id).state is not RideState.DRIVER_ASSIGNED:
            return False
        return session is None or not session.approach

    async def _continue_to_pickup(self, ride_id: str, session: _Session | None) -> _Session:
        if session is not None:
            self._sessions.pop(ride_id, None)
            self._stop_watcher(session)
            await session.replayer.stop()
        ride = self._rides.get(ride_id)
        if ride.pickup is None:
            ride.pickup = self._pickup()
        self._approach.forget(ride_id)
        await self._rides.transition(ride_id, RideState.DRIVER_EN_ROUTE)
        return self._start_replay(ride_id, approach=True)

    async def _start_trip(self, ride_id: str, session: _Session | None) -> _Session:
        """« Démarrer la course » du chauffeur : après l'approche, passager à bord puis trajet ; sinon course neuve."""
        ride = self._rides.get(ride_id) if self._rides.has(ride_id) else None
        boarding = (RideState.DRIVER_EN_ROUTE, RideState.DRIVER_ARRIVED)
        if session is None or not session.approach or ride is None or ride.state not in boarding:
            return await self._reset(ride_id)
        self._sessions.pop(ride_id, None)
        self._stop_watcher(session)
        await session.replayer.stop()
        self._approach.forget(ride_id)
        targets = (RideState.DRIVER_ARRIVED, RideState.PICKED_UP, RideState.IN_PROGRESS)
        for target in targets[targets.index(ride.state) + 1 if ride.state in targets else 0 :]:
            await self._rides.transition(ride_id, target)
        return self._start_replay(ride_id, approach=False)

    async def _finish_when_replay_ends(self, ride_id: str, session: _Session) -> None:
        """Fin du rejeu, par de vraies transitions : la voiture est au point de prise en charge (approche) ou à la
        destination (trajet normal). Après un détour, une panne ou un choc, la course n'est PAS déclarée arrivée."""
        try:
            await session.replayer.wait()
            if session.replayer.state is not ReplayState.FINISHED:
                return  # rejeu arrêté (remise à zéro, démarrage du trajet) : rien à conclure
            if self._sessions.get(ride_id) is not session or not self._rides.has(ride_id):
                return
            state = self._rides.get(ride_id).state
            if session.approach and state is RideState.DRIVER_EN_ROUTE:
                await self._rides.transition(ride_id, RideState.DRIVER_ARRIVED)
            elif not session.approach and not session.active and state is RideState.IN_PROGRESS:
                await self._rides.transition(ride_id, RideState.ARRIVED)
        except asyncio.CancelledError:
            raise
        except Exception:  # la fin de la démo ne doit jamais faire tomber le serveur
            logger.exception("fin de rejeu de démo non appliquée (course %s)", ride_id)

    @staticmethod
    def _stop_watcher(session: _Session) -> None:
        if session.watcher is not None and not session.watcher.done():
            session.watcher.cancel()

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
