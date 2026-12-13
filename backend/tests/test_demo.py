"""Tests des déclencheurs de démo (A-07).

Lancer depuis backend/ :  python -m pytest
Le temps est simulé : le rejeu n'avance que quand le test le décide (`FakeTime.tick`), donc chaque scénario
est reproductible à l'identique et ne dépend pas de l'horloge.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.events import (
    DriverDeclaredEvent,
    Event,
    EventBus,
    ProlongedStopEvent,
    RideStateChangedEvent,
    RouteDeviationEvent,
    ShockSuspectedEvent,
)
from app.core.ride import RideRegistry
from app.core.rooms import Connection, RoomManager
from app.geo.demo import (
    DEMO_BREAKDOWN_DETAILS,
    DEMO_SHOCK_G,
    DemoController,
    DemoOptions,
    DemoScenario,
)
from app.safety.config import load_settings
from app.geo.replay import DATA_DIR, ReplayState, RouteError, load_route
from app.main import DEFAULT_SHOCK_THRESHOLD_G, AppContext, _make_injector, create_app, events_for_message
from app.protocol import (
    ROLE_PERMISSIONS,
    DemoTrigger,
    DriverDeclaration,
    ImpactHint,
    Place,
    RideState,
    Role,
    parse_client_message,
    parse_server_message,
)

RIDE = "r-demo"
T0 = datetime(2026, 12, 13, 9, 0, 0, tzinfo=timezone.utc)
S = DemoScenario
GEO_TYPES = {"route_deviation", "destination_moving_away", "prolonged_stop"}
STOP_TICKS = 120  # 180 s de temps véhicule à 1,5 s par position


# --------------------------------------------------------------------------- #
# Temps simulé
# --------------------------------------------------------------------------- #


class FakeTime:
    """Horloge et `sleep` du rejeu. Le rejeu reste bloqué dans son attente jusqu'à `tick()`."""

    def __init__(self, free: bool = False) -> None:
        self.t = T0
        self.free = free  # True : le rejeu tourne sans attendre (tests où seul le résultat final compte)
        self.slept: list[float] = []
        self.calls = 0
        self.released = 0
        self.done = lambda: False
        self._permits = asyncio.Semaphore(0)

    def now(self) -> datetime:
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        if self.free:
            self.t += timedelta(seconds=seconds)
            await asyncio.sleep(0)
            return
        self.calls += 1
        try:
            await self._permits.acquire()
        except asyncio.CancelledError:
            self.calls -= 1  # un rejeu arrêté (reset) ne doit pas laisser d'attente fantôme
            raise
        self.t += timedelta(seconds=seconds)

    async def settle(self) -> None:
        """Attend que le rejeu soit de nouveau en attente de son prochain tick (ou terminé)."""
        for _ in range(200_000):
            if self.calls > self.released or self.done():
                return
            await asyncio.sleep(0)
        raise AssertionError("le rejeu ne s'est pas stabilisé")

    async def tick(self, n: int = 1) -> None:
        for _ in range(n):
            await self.settle()
            if self.done():
                return
            self.released += 1
            self._permits.release()
            await self.settle()


class FakeSocket:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send_text(self, data: str) -> None:
        self.sent.append(data)


class World:
    """Une application complète (vrais registre, bus, salles, rejeu, moniteur), un passager, un chauffeur, un proche."""

    def __init__(self, *, ride: str = RIDE, free: bool = False, speed_factor: int = 1, **app_kwargs) -> None:
        self.ride = ride
        self.time = FakeTime(free=free)
        self.bus = EventBus()
        self._events: list[Event] = []
        self.bus.subscribe(Event, self._collect)
        # Ces tests couvrent la MÉCANIQUE de la démo, pas le contrôle du partage (cf. test_sharing.py) :
        # le proche voit donc la course (mode « always »), comme dans la démo filmée.
        app_kwargs.setdefault("settings", dataclasses.replace(load_settings(), default_share_mode="always"))
        self.app = create_app(
            bus=self.bus,
            demo=DemoOptions(sleep=self.time.sleep, clock=self.time.now, speed_factor=speed_factor),
            **app_kwargs,
        )
        self.demos: DemoController = self.app.state.demos
        self.sockets = {role: FakeSocket() for role in Role}
        self.join(ride)
        self.time.done = lambda: self.replayer is None or self.replayer.state in (ReplayState.FINISHED, ReplayState.STOPPED)

    async def _collect(self, event: Event) -> None:
        self._events.append(event)

    def join(self, ride: str) -> dict[Role, FakeSocket]:
        socks = self.sockets if ride == self.ride else {role: FakeSocket() for role in Role}
        for role, sock in socks.items():
            self.app.state.rooms.join(Connection(ws=sock, ride_id=ride, role=role))
        return socks

    @property
    def replayer(self):
        return self.demos.replayer(self.ride)

    async def trigger(self, scenario: DemoScenario, ride: str | None = None):
        result = await self.demos.trigger(ride or self.ride, scenario)
        if not self.time.free:
            await self.time.settle()
        return result

    async def events(self) -> list[Event]:
        await self.bus.drain()
        return list(self._events)

    async def geo_events(self) -> list[Event]:
        return [e for e in await self.events() if e.type in GEO_TYPES]

    def messages(self, role: Role = Role.PASSENGER, type_: str | None = None) -> list[dict]:
        msgs = [json.loads(t) for t in self.sockets[role].sent]
        return [m for m in msgs if type_ is None or m["type"] == type_]

    def positions(self) -> list[dict]:
        return self.messages(Role.PASSENGER, "vehicle_position")

    async def close(self) -> None:
        await self.demos.shutdown()


def run(scenario, **world_kwargs):
    """Exécute `scenario(world)` dans un event loop et arrête proprement les rejeux."""

    async def main():
        w = World(**world_kwargs)
        try:
            return await scenario(w)
        finally:
            await w.close()

    return asyncio.run(main())


def norm(event: Event) -> tuple:
    """Événement sans son horodatage (seul champ qui dépend de l'instant du test)."""
    fields = dataclasses.asdict(event)
    fields.pop("at")
    return (event.type, tuple(sorted(fields.items())))


def pos_key(p: dict) -> tuple:
    return (p["lat"], p["lon"], p.get("speed_mps"), p.get("heading_deg"))


NORMAL = load_route(DATA_DIR / "route_normal.json")
DEVIATED = load_route(DATA_DIR / "route_deviated.json")


# --------------------------------------------------------------------------- #
# reset
# --------------------------------------------------------------------------- #


def test_first_reset_creates_the_ride_and_walks_it_to_in_progress_with_real_transitions():
    async def scenario(w: World):
        result = await w.trigger(S.RESET)
        events = [e for e in await w.events() if isinstance(e, RideStateChangedEvent)]
        return result, events, w.messages(Role.PASSENGER, "ride_state"), w.positions()

    result, events, ride_states, positions = run(scenario)
    assert result.applied and result.ride_state == "in_progress" and result.replay_state == "running"
    assert [(e.previous.value, e.new.value) for e in events] == [
        ("requested", "driver_assigned"),
        ("driver_assigned", "driver_en_route"),
        ("driver_en_route", "driver_arrived"),
        ("driver_arrived", "picked_up"),
        ("picked_up", "in_progress"),
    ]
    assert [m["state"] for m in ride_states] == ["driver_assigned", "driver_en_route", "driver_arrived", "picked_up", "in_progress"]
    # le trajet repart du premier point, voiture à l'arrêt au départ
    assert (positions[0]["lat"], positions[0]["lon"]) == NORMAL.points[0]
    assert positions[0]["speed_mps"] == 0


def test_reset_midway_brings_the_ride_and_the_replay_back_to_the_start():
    async def scenario(w: World):
        await w.trigger(S.RESET)
        await w.time.tick(20)
        old = w.replayer
        assert len(w.positions()) == 21
        await w.trigger(S.RESET)
        events = [e for e in await w.events() if isinstance(e, RideStateChangedEvent)]
        # l'ancien rejeu est arrêté, un nouveau a pris sa place
        assert old.state is ReplayState.STOPPED and w.replayer is not old
        assert w.replayer.state is ReplayState.RUNNING
        # la course est repartie : retour à requested (raison demo_reset) puis la montée complète
        tail = events[-6:]
        assert (tail[0].previous.value, tail[0].new.value, tail[0].reason) == ("in_progress", "requested", "demo_reset")
        assert [e.new.value for e in tail[1:]] == ["driver_assigned", "driver_en_route", "driver_arrived", "picked_up", "in_progress"]
        # et la voiture repart du premier point
        last = w.positions()[-1]
        assert (last["lat"], last["lon"]) == NORMAL.points[0] and last["speed_mps"] == 0

    run(scenario)


def test_old_replay_emits_nothing_after_a_reset():
    async def scenario(w: World):
        await w.trigger(S.RESET)
        await w.time.tick(5)
        await w.trigger(S.RESET)
        n = len(w.positions())
        await w.time.tick(3)  # seul le nouveau rejeu avance : exactement 3 positions de plus
        assert len(w.positions()) == n + 3

    run(scenario)


def test_reset_clears_a_breakdown_and_the_monitor_detects_again():
    async def scenario(w: World):
        await w.trigger(S.RESET)
        await w.time.tick(29)
        await w.trigger(S.DEVIATION)
        await w.time.tick(60)
        assert [e.type for e in await w.geo_events()] == ["route_deviation", "destination_moving_away"]
        await w.trigger(S.BREAKDOWN)
        await w.trigger(S.RESET)
        assert not w.replayer.holding  # la panne est effacée
        await w.time.tick(29)
        await w.trigger(S.DEVIATION)
        await w.time.tick(60)
        # moniteur neuf : la même déviation est détectée de nouveau, ce n'est pas une répétition
        assert [e.type for e in await w.geo_events()] == ["route_deviation", "destination_moving_away"] * 2

    run(scenario)


# --------------------------------------------------------------------------- #
# deviation
# --------------------------------------------------------------------------- #


def test_deviation_switches_route_and_the_monitor_produces_the_real_events():
    async def scenario(w: World):
        await w.trigger(S.RESET)
        await w.time.tick(29)
        assert [e.type for e in await w.geo_events()] == []  # trajet normal : rien
        result = await w.trigger(S.DEVIATION)
        assert result.applied and w.replayer.route.name == "route_deviated"
        await w.time.tick(100)
        return await w.geo_events(), w.positions()

    events, positions = run(scenario)
    assert [e.type for e in events] == ["route_deviation", "destination_moving_away"]
    dev, away = events
    assert isinstance(dev, RouteDeviationEvent) and 300 < dev.distance_m < 330
    assert away.consecutive_positions == 5 and away.delta_m >= 50
    assert all(e.ride_id == RIDE for e in events)
    # la voiture a quitté le trajet normal (elle ne passe plus par les points suivants de route_normal)
    visited = {(p["lat"], p["lon"]) for p in positions}
    assert not set(NORMAL.points[40:]) & visited
    assert set(DEVIATED.points[40:]) & visited


def test_deviation_event_chain_has_the_same_content_as_the_monitor_alone():
    """Le scénario ne fabrique aucun événement : ceux du bus portent la position et les distances calculées."""

    async def scenario(w: World):
        await w.trigger(S.RESET)
        await w.time.tick(29)
        await w.trigger(S.DEVIATION)
        await w.time.tick(100)
        return (await w.geo_events())[0], w.positions()

    dev, positions = run(scenario)
    assert any((p["lat"], p["lon"]) == (dev.lat, dev.lon) for p in positions)  # une vraie position du véhicule
    assert dev.distance_to_destination_m is not None


# --------------------------------------------------------------------------- #
# breakdown
# --------------------------------------------------------------------------- #


def test_breakdown_stops_the_car_and_emits_the_driver_declaration_through_the_real_path():
    async def scenario(w: World):
        await w.trigger(S.RESET)
        await w.time.tick(10)
        before = len(w.positions())
        result = await w.trigger(S.BREAKDOWN)
        assert result.applied and w.replayer.holding
        await w.time.tick(5)
        return w, before, await w.events()

    async def wrapper(w: World):
        w, before, events = await scenario(w)
        declared = [e for e in events if isinstance(e, DriverDeclaredEvent)]
        assert [(e.kind, e.details, e.ride_id) for e in declared] == [("breakdown", DEMO_BREAKDOWN_DETAILS, RIDE)]
        # la déclaration a été relayée à la salle comme celle d'un vrai chauffeur, avec le rôle imposé par le serveur
        for role in (Role.PASSENGER, Role.TRUSTED_CONTACT):
            msgs = w.messages(role, "driver_declaration")
            assert len(msgs) == 1 and msgs[0]["kind"] == "breakdown" and msgs[0]["sender_role"] == "driver"
        # la voiture est immobile : même position, vitesse nulle
        stopped = w.positions()[before:]
        assert len(stopped) >= 5
        assert len({(p["lat"], p["lon"]) for p in stopped}) == 1 and all(p["speed_mps"] == 0 for p in stopped)

    run(wrapper)


def test_breakdown_leads_to_a_prolonged_stop_after_three_minutes_of_vehicle_time():
    async def scenario(w: World):
        await w.trigger(S.RESET)
        await w.time.tick(10)
        await w.trigger(S.BREAKDOWN)
        await w.time.tick(STOP_TICKS - 1)
        assert await w.geo_events() == []  # 178,5 s : pas encore
        await w.time.tick(1)
        await w.time.tick(30)  # et pas de republication ensuite
        return await w.geo_events()

    events = run(scenario)
    assert len(events) == 1 and isinstance(events[0], ProlongedStopEvent)
    assert events[0].stopped_for_s == 180.0


# --------------------------------------------------------------------------- #
# shock
# --------------------------------------------------------------------------- #


def test_shock_emits_a_strong_hint_through_the_real_path_and_the_speed_drops_to_zero():
    async def scenario(w: World):
        await w.trigger(S.RESET)
        await w.time.tick(10)
        before = len(w.positions())
        speed_before = w.positions()[-1]["speed_mps"]
        result = await w.trigger(S.SHOCK)
        assert result.applied
        await w.time.tick(5)
        return w, before, speed_before, await w.events()

    async def wrapper(w: World):
        w, before, speed_before, events = await scenario(w)
        shocks = [e for e in events if isinstance(e, ShockSuspectedEvent)]
        assert len(shocks) == 1 and shocks[0].magnitude_g == DEMO_SHOCK_G >= DEFAULT_SHOCK_THRESHOLD_G
        assert shocks[0].ride_id == RIDE
        # relayé comme un vrai indice de choc venant du téléphone du passager
        for role in (Role.DRIVER, Role.TRUSTED_CONTACT):
            msgs = w.messages(role, "impact_hint")
            assert len(msgs) == 1 and msgs[0]["magnitude_g"] == DEMO_SHOCK_G and msgs[0]["sender_role"] == "passenger"
        assert speed_before > 0  # elle roulait…
        stopped = w.positions()[before:]
        assert all(p["speed_mps"] == 0 for p in stopped) and len({(p["lat"], p["lon"]) for p in stopped}) == 1  # …et s'arrête

    run(wrapper)


def test_shock_also_ends_in_a_prolonged_stop():
    async def scenario(w: World):
        await w.trigger(S.RESET)
        await w.time.tick(10)
        await w.trigger(S.SHOCK)
        await w.time.tick(STOP_TICKS)
        return await w.geo_events()

    events = run(scenario)
    assert [e.type for e in events] == ["prolonged_stop"]


def test_speed_factor_does_not_change_what_the_scenarios_produce():
    async def scenario(w: World):
        await w.trigger(S.RESET)
        await w.time.tick(10)
        await w.trigger(S.BREAKDOWN)
        await w.time.tick(STOP_TICKS)
        assert set(w.time.slept) == {0.3}  # x5 : 1,5 s / 5 d'attente réelle entre deux positions
        return [norm(e) for e in await w.geo_events()]

    fast = run(scenario, speed_factor=5)

    async def slow(w: World):
        await w.trigger(S.RESET)
        await w.time.tick(10)
        await w.trigger(S.BREAKDOWN)
        await w.time.tick(STOP_TICKS)
        return [norm(e) for e in await w.geo_events()]

    assert fast == run(slow, speed_factor=1)  # même événement, 5 fois plus vite en temps réel


# --------------------------------------------------------------------------- #
# Deux fois de suite : même résultat
# --------------------------------------------------------------------------- #


async def play(w: World, scenario: DemoScenario) -> None:
    """Le déroulé de démonstration d'un scénario, à partir du moment où la course roule."""
    await w.time.tick(29 if scenario is S.DEVIATION else 10)
    await w.trigger(scenario)
    await w.time.tick(100 if scenario is S.DEVIATION else STOP_TICKS + 5)


@pytest.mark.parametrize("scenario", [S.DEVIATION, S.BREAKDOWN, S.SHOCK])
def test_a_scenario_played_twice_after_a_reset_gives_the_same_result(scenario):
    async def main(w: World):
        runs = []
        for _ in range(2):
            await w.trigger(S.RESET)
            ev0, pos0 = len(await w.events()), len(w.positions())
            await play(w, scenario)
            events = [norm(e) for e in (await w.events())[ev0:]]
            positions = [pos_key(p) for p in w.positions()[pos0:]]
            runs.append((events, positions))
        return runs

    first, second = run(main)
    assert first[0], "le scénario doit produire au moins un événement"
    assert first == second  # mêmes événements (hors horodatage), mêmes positions, mêmes vitesses


@pytest.mark.parametrize("scenario", [S.DEVIATION, S.BREAKDOWN, S.SHOCK])
def test_a_scenario_played_in_two_separate_applications_gives_the_same_result(scenario):
    async def main(w: World):
        await w.trigger(S.RESET)
        await play(w, scenario)
        return [norm(e) for e in await w.events()], [pos_key(p) for p in w.positions()]

    assert run(main) == run(main)


@pytest.mark.parametrize("scenario", [S.DEVIATION, S.BREAKDOWN, S.SHOCK])
def test_triggering_an_active_scenario_again_does_nothing(scenario):
    async def main(w: World):
        await w.trigger(S.RESET)
        await w.time.tick(29)
        first = await w.trigger(scenario)
        await w.time.tick(5)
        n_events, n_msgs = len(await w.events()), len(w.messages(Role.PASSENGER))
        again = await w.trigger(scenario)
        assert not again.applied
        assert (again.replay_state, again.ride_state) == (first.replay_state, first.ride_state)
        await w.time.tick(1)
        # rien de plus que la position suivante : aucun événement, aucun message de déclaration en double
        assert len(await w.events()) == n_events
        assert len(w.messages(Role.PASSENGER)) == n_msgs + 1
        return first

    assert run(main).applied


def test_two_simultaneous_triggers_of_the_same_scenario_apply_it_once():
    async def main(w: World):
        await w.trigger(S.RESET)
        await w.time.tick(5)
        results = await asyncio.gather(w.demos.trigger(RIDE, S.BREAKDOWN), w.demos.trigger(RIDE, S.BREAKDOWN))
        assert sorted(r.applied for r in results) == [False, True]
        declared = [e for e in await w.events() if isinstance(e, DriverDeclaredEvent)]
        assert len(declared) == 1  # une seule déclaration, pas deux

    run(main)


def test_scenarios_can_be_combined_in_any_order_without_error():
    async def main(w: World):
        await w.trigger(S.RESET)
        await w.time.tick(5)
        for sc in (S.SHOCK, S.BREAKDOWN, S.DEVIATION):
            assert (await w.trigger(sc)).applied
        assert w.replayer.holding and w.replayer.route.name == "route_deviated"

    run(main)


def test_a_first_trigger_without_a_demo_ride_starts_it():
    async def main(w: World):
        assert w.replayer is None
        result = await w.trigger(S.BREAKDOWN)
        assert result.applied and result.ride_state == "in_progress" and w.replayer.holding

    run(main)


def test_two_rides_are_independent():
    async def main(w: World):
        w.join("r-b")
        await w.trigger(S.RESET)
        await w.trigger(S.RESET, ride="r-b")
        await w.trigger(S.BREAKDOWN)  # seule la course principale tombe en panne
        for _ in range(3000):
            await asyncio.sleep(0)
        events = await w.events()
        assert {e.ride_id for e in events if isinstance(e, DriverDeclaredEvent)} == {RIDE}
        assert w.demos.replayer("r-b").state is ReplayState.FINISHED  # l'autre course est allée au bout
        assert w.demos.replayer(RIDE).holding
        assert w.demos.replayer("r-b").holding is False

    run(main, free=True)


# --------------------------------------------------------------------------- #
# Défaillances
# --------------------------------------------------------------------------- #


def test_failing_injection_releases_the_car_and_the_scenario_can_be_retried():
    async def main():
        time = FakeTime()
        rooms = RoomManager()
        bus = EventBus()
        rides = RideRegistry(rooms, publish=bus.publish)
        fail = True

        async def inject(ride_id, role, msg):
            if fail:
                raise RuntimeError("bus en panne")

        demos = DemoController(rooms, rides, bus.publish, inject, DemoOptions(sleep=time.sleep, clock=time.now))
        time.done = lambda: demos.replayer(RIDE) is None
        await demos.trigger(RIDE, S.RESET)
        await time.settle()
        with pytest.raises(RuntimeError):
            await demos.trigger(RIDE, S.BREAKDOWN)
        assert not demos.replayer(RIDE).holding  # la voiture n'est pas restée arrêtée sans déclaration
        fail = False
        assert (await demos.trigger(RIDE, S.BREAKDOWN)).applied  # pas marqué actif : on peut réessayer
        assert demos.replayer(RIDE).holding
        await demos.shutdown()

    asyncio.run(main())


def test_missing_route_file_is_reported_at_startup(tmp_path):
    rooms = RoomManager()
    with pytest.raises(RouteError):  # dossier vide : l'application ne démarre pas, plutôt que d'échouer en pleine démo
        DemoController(rooms, RideRegistry(rooms), EventBus().publish, None, DemoOptions(routes_dir=tmp_path))


def test_injection_uses_the_real_role_permissions():
    # la démo se fait passer pour le chauffeur (déclaration) et le passager (choc) : les droits du contrat l'autorisent
    assert Role.DRIVER in ROLE_PERMISSIONS["driver_declaration"]
    assert Role.PASSENGER in ROLE_PERMISSIONS["impact_hint"]

    # et l'injecteur applique ces droits comme le ferait un vrai client : un proche ne peut pas déclarer une panne
    async def main():
        rooms, bus = RoomManager(), EventBus()
        cap = Capture(bus)
        ctx = AppContext(rooms=rooms, bus=bus, rides=RideRegistry(rooms, publish=bus.publish))
        inject = _make_injector(ctx)
        with pytest.raises(PermissionError):
            await inject("r1", Role.TRUSTED_CONTACT, DriverDeclaration(kind="breakdown"))
        await bus.drain()
        assert cap.events == []
        await inject("r1", Role.DRIVER, DriverDeclaration(kind="breakdown"))  # autorisé : passe
        await bus.drain()
        assert [e.type for e in cap.events] == ["driver_declared"]

    asyncio.run(main())


def test_shutdown_stops_every_replay():
    async def main(w: World):
        await w.trigger(S.RESET)
        rp = w.replayer
        await w.demos.shutdown()
        assert rp.state is ReplayState.STOPPED and w.replayer is None

    run(main)


# --------------------------------------------------------------------------- #
# Le chemin réel : un vrai téléphone produit les mêmes événements que la démo
# --------------------------------------------------------------------------- #


def join_msg(role: str, ride: str = "r-real") -> dict:
    return {"type": "join", "protocol_version": 1, "course_id": ride, "role": role, "user_id": f"u-{role}"}


class Capture:
    def __init__(self, bus: EventBus) -> None:
        self.events: list[Event] = []
        bus.subscribe(Event, self._collect)

    async def _collect(self, event: Event) -> None:
        self.events.append(event)


def scenario_event(scenario: DemoScenario, cls) -> Event:
    async def main(w: World):
        await w.trigger(S.RESET)
        await w.time.tick(5)
        await w.trigger(scenario)
        return next(e for e in await w.events() if isinstance(e, cls))

    return run(main)


def test_a_real_driver_declaration_gives_the_same_event_as_the_breakdown_scenario():
    from_demo = scenario_event(S.BREAKDOWN, DriverDeclaredEvent)
    bus = EventBus()
    cap = Capture(bus)
    with TestClient(create_app(bus=bus, demo=DemoOptions(enabled=False))) as client:
        with client.websocket_connect("/ws") as driver, client.websocket_connect("/ws") as passenger:
            for ws, role in ((driver, "driver"), (passenger, "passenger")):
                ws.send_json(join_msg(role))
                assert ws.receive_json()["type"] == "joined"
            driver.send_json({"type": "driver_declaration", "kind": "breakdown", "details": DEMO_BREAKDOWN_DETAILS})
            assert passenger.receive_json()["type"] == "driver_declaration"  # relayé : l'événement a été publié avant
            client.portal.call(bus.drain)
    declared = [e for e in cap.events if isinstance(e, DriverDeclaredEvent)]
    assert len(declared) == 1
    assert norm(declared[0]) == norm(dataclasses.replace(from_demo, ride_id="r-real"))  # seul l'id de course diffère


def test_a_real_strong_impact_hint_gives_the_same_event_as_the_shock_scenario():
    from_demo = scenario_event(S.SHOCK, ShockSuspectedEvent)
    bus = EventBus()
    cap = Capture(bus)
    with TestClient(create_app(bus=bus, demo=DemoOptions(enabled=False))) as client:
        with client.websocket_connect("/ws") as passenger, client.websocket_connect("/ws") as driver:
            for ws, role in ((passenger, "passenger"), (driver, "driver")):
                ws.send_json(join_msg(role))
                assert ws.receive_json()["type"] == "joined"
            passenger.send_json({"type": "impact_hint", "magnitude_g": DEMO_SHOCK_G, "ts": from_demo.at.isoformat()})
            assert driver.receive_json()["type"] == "impact_hint"
            client.portal.call(bus.drain)
    shocks = [e for e in cap.events if isinstance(e, ShockSuspectedEvent)]
    assert len(shocks) == 1
    assert shocks[0] == dataclasses.replace(from_demo, ride_id="r-real")  # identique, y compris l'horodatage


def test_a_weak_impact_hint_is_relayed_but_produces_no_event():
    bus = EventBus()
    cap = Capture(bus)
    with TestClient(create_app(bus=bus, demo=DemoOptions(enabled=False))) as client:
        with client.websocket_connect("/ws") as passenger, client.websocket_connect("/ws") as driver:
            for ws, role in ((passenger, "passenger"), (driver, "driver")):
                ws.send_json(join_msg(role))
                ws.receive_json()
            passenger.send_json({"type": "impact_hint", "magnitude_g": 1.0, "ts": "2026-12-13T09:41:07Z"})
            assert driver.receive_json()["magnitude_g"] == 1.0
            client.portal.call(bus.drain)
    assert cap.events == []


def test_the_shock_threshold_is_a_parameter():
    bus = EventBus()
    cap = Capture(bus)
    with TestClient(create_app(bus=bus, demo=DemoOptions(enabled=False), shock_threshold_g=6.0)) as client:
        with client.websocket_connect("/ws") as passenger, client.websocket_connect("/ws") as driver:
            for ws, role in ((passenger, "passenger"), (driver, "driver")):
                ws.send_json(join_msg(role))
                ws.receive_json()
            passenger.send_json({"type": "impact_hint", "magnitude_g": 4.7, "ts": "2026-12-13T09:41:07Z"})
            driver.receive_json()
            client.portal.call(bus.drain)
    assert cap.events == []  # 4,7 g < 6 g


def test_events_for_message_rules():
    ts = T0
    assert events_for_message("r", DriverDeclaration(kind="traffic"), 3.0)[0].kind == "traffic"
    assert events_for_message("r", ImpactHint(magnitude_g=3.0, ts=ts), 3.0)  # le seuil lui-même déclenche
    assert events_for_message("r", ImpactHint(magnitude_g=2.99, ts=ts), 3.0) == []
    assert events_for_message("r", DemoTrigger(scenario="reset"), 3.0) == []


# --------------------------------------------------------------------------- #
# HTTP : POST /demo/{ride_id}/{scenario}
# --------------------------------------------------------------------------- #


def test_post_triggers_every_scenario():
    app = create_app(demo=DemoOptions())
    with TestClient(app) as client:
        r = client.post("/demo/r-http/reset")
        assert r.status_code == 200
        assert r.json() == {"ride_id": "r-http", "scenario": "reset", "applied": True, "replay_state": "running", "ride_state": "in_progress"}
        for sc in ("deviation", "breakdown", "shock"):
            body = client.post(f"/demo/r-http/{sc}").json()
            assert body["scenario"] == sc and body["applied"] is True
            assert client.post(f"/demo/r-http/{sc}").json()["applied"] is False  # deuxième fois : rien
        replayer = app.state.demos.replayer("r-http")
        assert replayer.state is ReplayState.RUNNING
    assert replayer.state is ReplayState.STOPPED  # l'arrêt de l'application arrête le rejeu


@pytest.mark.parametrize("path", ["/demo/r-http/explode", "/demo/a b/reset", "/demo/" + "x" * 65 + "/reset"])
def test_post_with_an_unknown_scenario_or_an_invalid_ride_id_is_422(path):
    app = create_app(demo=DemoOptions())
    with TestClient(app) as client:
        assert client.post(path).status_code == 422
    assert app.state.demos.replayer("a b") is None  # et rien n'a été démarré


def test_post_is_not_found_when_the_demo_is_disabled():
    with TestClient(create_app(demo=DemoOptions(enabled=False))) as client:
        assert client.post("/demo/r-http/reset").status_code == 404
        assert client.get("/health").status_code == 200


# --------------------------------------------------------------------------- #
# WebSocket : demo_trigger
# --------------------------------------------------------------------------- #


def test_demo_trigger_over_websocket_has_the_effect_of_the_post_and_is_not_relayed():
    app = create_app(demo=DemoOptions())
    with TestClient(app) as client:
        with client.websocket_connect("/ws") as passenger, client.websocket_connect("/ws") as driver:
            for ws, role in ((passenger, "passenger"), (driver, "driver")):
                ws.send_json(join_msg(role, "r-ws"))
                assert ws.receive_json()["state"] == "requested"  # pas encore de course : état de départ
            passenger.send_json({"type": "demo_trigger", "scenario": "reset"})
            for ws in (passenger, driver):
                got = [ws.receive_json() for _ in range(6)]
                assert [m["type"] for m in got] == ["ride_state"] * 5 + ["vehicle_position"]
                assert [m["state"] for m in got[:5]] == ["driver_assigned", "driver_en_route", "driver_arrived", "picked_up", "in_progress"]
            # un nouveau client voit l'état réel de la course
            with client.websocket_connect("/ws") as late:
                late.send_json(join_msg("trusted_contact", "r-ws"))
                assert late.receive_json()["state"] == "in_progress"
        replayer = app.state.demos.replayer("r-ws")
        assert replayer.state is ReplayState.RUNNING
    assert replayer.state is ReplayState.STOPPED


def test_demo_trigger_over_websocket_runs_the_breakdown():
    bus = EventBus()
    cap = Capture(bus)
    with TestClient(create_app(bus=bus, demo=DemoOptions())) as client:
        with client.websocket_connect("/ws") as passenger:
            passenger.send_json(join_msg("passenger", "r-ws2"))
            passenger.receive_json()
            passenger.send_json({"type": "demo_trigger", "scenario": "breakdown"})
            seen = []
            while "driver_declaration" not in seen:  # reset implicite, puis la déclaration relayée
                seen.append(passenger.receive_json()["type"])
            client.portal.call(bus.drain)
    assert [e.kind for e in cap.events if isinstance(e, DriverDeclaredEvent)] == ["breakdown"]


def test_a_failing_scenario_over_websocket_returns_an_error_and_keeps_the_connection():
    app = create_app(demo=DemoOptions())

    async def broken(ride_id, scenario):
        raise RuntimeError("secret interne")

    app.state.demos.trigger = broken
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(join_msg("passenger", "r-broken"))
        ws.receive_json()
        ws.send_json({"type": "demo_trigger", "scenario": "reset"})
        err = ws.receive_json()
        assert err["type"] == "error" and err["code"] == "invalid_message"
        assert "secret" not in json.dumps(err)  # le détail de l'erreur interne ne fuit pas
        ws.send_json({"type": "demo_trigger", "scenario": "reset"})
        assert ws.receive_json()["type"] == "error"  # la connexion répond encore


def test_demo_trigger_is_refused_when_the_demo_is_disabled_and_the_connection_stays_open():
    with TestClient(create_app(demo=DemoOptions(enabled=False))) as client:
        with client.websocket_connect("/ws") as ws:
            ws.send_json(join_msg("passenger", "r-off"))
            ws.receive_json()
            ws.send_json({"type": "demo_trigger", "scenario": "reset"})
            err = ws.receive_json()
            assert err["type"] == "error" and err["code"] == "forbidden"
            ws.send_json({"type": "position", "lat": 36.8, "lon": 10.18, "ts": "2026-12-13T09:41:07Z"})  # toujours ouverte
            ws.send_json({"type": "demo_trigger", "scenario": "explode"})
            assert ws.receive_json()["code"] == "invalid_message"


# --------------------------------------------------------------------------- #
# Contrat et options
# --------------------------------------------------------------------------- #


def test_demo_trigger_contract():
    msg = parse_client_message('{"type": "demo_trigger", "scenario": "deviation"}')
    assert isinstance(msg, DemoTrigger) and msg.scenario == "deviation"
    with pytest.raises(ValidationError):
        parse_client_message('{"type": "demo_trigger", "scenario": "explode"}')
    with pytest.raises(ValidationError):
        parse_client_message('{"type": "demo_trigger"}')
    with pytest.raises(ValidationError):
        parse_server_message('{"type": "demo_trigger", "scenario": "reset"}')  # commande : jamais envoyée par le serveur
    assert ROLE_PERMISSIONS["demo_trigger"] == frozenset(Role)
    # les scénarios du contrat sont exactement ceux du contrôleur
    from typing import get_args

    assert set(get_args(DemoTrigger.model_fields["scenario"].annotation)) == {s.value for s in DemoScenario}


def test_demo_options_from_environment(monkeypatch):
    monkeypatch.delenv("RAFIK_DEMO", raising=False)
    monkeypatch.delenv("RAFIK_DEMO_SPEED", raising=False)
    opts = DemoOptions.from_env()
    assert opts.enabled and opts.speed_factor == 1
    monkeypatch.setenv("RAFIK_DEMO", "0")
    monkeypatch.setenv("RAFIK_DEMO_SPEED", "5")
    opts = DemoOptions.from_env()
    assert not opts.enabled and opts.speed_factor == 5
    for bad in ("3", "abc", "0", ""):
        monkeypatch.setenv("RAFIK_DEMO_SPEED", bad)
        with pytest.raises(ValueError):
            DemoOptions.from_env()


# --------------------------------------------------------------------------- #
# fin de course et « Démarrer la course » (ajout B)
# --------------------------------------------------------------------------- #


def _states(w: World) -> list[str]:
    return [m["state"] for m in w.messages(Role.PASSENGER, "ride_state")]


async def _drive_to_the_end(w: World) -> None:
    """Fait rouler le rejeu jusqu'à son dernier point, puis laisse la fin de course s'appliquer."""
    await w.time.tick(500)
    for _ in range(50):
        await asyncio.sleep(0)
    await w.bus.drain()


def test_the_normal_trip_ends_with_the_ride_arrived():
    async def scenario(w: World):
        await w.trigger(S.RESET)
        await _drive_to_the_end(w)
        return _states(w)

    assert run(scenario)[-1] == "arrived"


def test_a_deviated_trip_is_never_declared_arrived():
    async def scenario(w: World):
        await w.trigger(S.RESET)
        await w.trigger(S.DEVIATION)
        await _drive_to_the_end(w)
        return _states(w)

    assert "arrived" not in run(scenario)


def test_approach_then_start_boards_the_passenger_and_drives_to_the_destination():
    async def scenario(w: World):
        await w.trigger(S.APPROACH)
        await _drive_to_the_end(w)
        after_approach = _states(w)
        result = await w.trigger(S.START)
        await _drive_to_the_end(w)
        return after_approach, result, _states(w)

    after_approach, result, states = run(scenario)
    assert after_approach[-1] == "driver_arrived"
    assert result.applied
    assert states[len(after_approach):] == ["picked_up", "in_progress", "arrived"]


def test_start_without_approach_is_a_fresh_ride():
    async def scenario(w: World):
        result = await w.trigger(S.START)
        return result

    assert run(scenario).ride_state == "in_progress"


def test_accepting_a_just_confirmed_ride_continues_it_without_a_new_request():
    async def scenario(w: World):
        w.demos._rides.create(w.ride, passenger_id="p", destination=Place(lat=NORMAL.points[-1][0], lon=NORMAL.points[-1][1]), price_millimes=1000, planned_route=NORMAL.points)
        await w.demos._rides.transition(w.ride, RideState.DRIVER_ASSIGNED, driver_id="d")
        before = len(_states(w))
        await w.trigger(S.APPROACH)
        await _drive_to_the_end(w)
        return _states(w)[before:]

    assert run(scenario) == ["driver_en_route", "driver_arrived"]


def test_a_finished_ride_can_be_booked_again_with_the_same_id():
    async def scenario(w: World):
        await w.trigger(S.RESET)
        await _drive_to_the_end(w)
        rides = w.demos._rides
        assert rides.get(w.ride).state is RideState.ARRIVED
        rides.create(w.ride, passenger_id="p2", destination=Place(lat=36.81, lon=10.19), price_millimes=5000)
        return rides.get(w.ride).state, rides.get(w.ride).passenger_id

    assert run(scenario) == (RideState.REQUESTED, "p2")
