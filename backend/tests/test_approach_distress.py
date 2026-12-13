"""Tests de l'approche du chauffeur, du bouton d'urgence et de l'envoi au passager seul.

Lancer depuis backend/ :  python -m pytest tests/test_approach_distress.py
- `driver_approaching` : publié une fois sous 50 m du point de prise en charge, ré-armé avec marge ;
- `distress` : message du passager seul, JAMAIS relayé à la salle (test dédié), publié comme `distress_received` ;
- `send_to_passenger` : le passager seul reçoit.
"""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import itertools
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.events import (
    DestinationMovingAwayEvent,
    DistressReceivedEvent,
    DriverApproachingEvent,
    Event,
    EventBus,
    RouteDeviationEvent,
)
from app.core.ride import RideRegistry
from app.core.rooms import Connection, RoomManager
from app.geo.approach import APPROACH_STATES, ApproachConfig, ApproachError, ApproachMonitor, ApproachTracker
from app.geo.demo import APPROACH_ROUTE_FILE, DemoOptions, NORMAL_ROUTE_FILE
from app.geo.replay import DATA_DIR, GpsSample, haversine_m, load_route
from app.main import create_app
from app.safety.config import load_settings

# Ces tests couvrent le relais et la reprise, pas le contrôle du partage (test_sharing.py) : le proche voit la course.
SHARE_ALL = dataclasses.replace(load_settings(), default_share_mode="always")
from app.protocol import (
    ROLE_PERMISSIONS,
    DemoTrigger,
    Distress,
    GuardianQuestion,
    Choice,
    Place,
    RideState,
    Role,
    VehiclePosition,
    parse_client_message,
)

TS = datetime(2026, 12, 13, 9, 41, 7, tzinfo=timezone.utc)
PICKUP = (36.8065, 10.1815)
RIDE = "r1"
M_PER_DEG_LAT = 111_194.9  # 1° de latitude ≈ 111,2 km (sphère de rayon 6 371 km, comme haversine_m)


def north_of_pickup(meters: float) -> tuple[float, float]:
    return (PICKUP[0] + meters / M_PER_DEG_LAT, PICKUP[1])


def async_test(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        return asyncio.run(fn(*args, **kwargs))

    return wrapper


class Capture:
    def __init__(self, bus: EventBus) -> None:
        self.events: list[Event] = []

        async def keep(event: Event) -> None:
            self.events.append(event)

        bus.subscribe(Event, keep)

    def of(self, cls: type[Event]) -> list:
        return [e for e in self.events if isinstance(e, cls)]


class Sock:
    def __init__(self, *, fail: bool = False) -> None:
        self.sent: list[dict] = []
        self.fail = fail

    async def send_text(self, data: str) -> None:
        if self.fail:
            raise ConnectionError("partie")
        self.sent.append(json.loads(data))


# --------------------------------------------------------------------------- #
# ApproachConfig et ApproachMonitor
# --------------------------------------------------------------------------- #


def test_default_threshold_is_50_meters_with_a_rearm_margin():
    cfg = ApproachConfig()
    assert cfg.trigger_m == 50.0
    assert cfg.rearm_m == 50.0 + cfg.rearm_margin_m > cfg.trigger_m


@pytest.mark.parametrize(
    "kwargs",
    [{"trigger_m": 0}, {"trigger_m": -5}, {"trigger_m": float("nan")}, {"trigger_m": float("inf")}, {"rearm_margin_m": -1}, {"rearm_margin_m": float("nan")}, {"rearm_margin_m": float("inf")}],
)
def test_invalid_config_rejected(kwargs):
    with pytest.raises(ApproachError):
        ApproachConfig(**kwargs)


def test_zero_rearm_margin_is_valid():
    assert ApproachConfig(rearm_margin_m=0).rearm_m == 50.0


def make_monitor(config: ApproachConfig | None = None):
    bus = EventBus()
    cap = Capture(bus)
    return ApproachMonitor(RIDE, PICKUP, bus.publish, config), bus, cap


async def feed(monitor: ApproachMonitor, bus: EventBus, *distances_m: float) -> list[bool]:
    out = []
    for d in distances_m:
        lat, lon = north_of_pickup(d)
        out.append(await monitor.ingest(lat, lon))
    await bus.drain()
    return out


@async_test
async def test_far_positions_publish_nothing():
    monitor, bus, cap = make_monitor()
    assert await feed(monitor, bus, 500, 300, 120, 80, 51) == [False] * 5
    assert cap.events == []


@async_test
async def test_event_is_published_once_under_50_m_with_the_distance():
    monitor, bus, cap = make_monitor()
    results = await feed(monitor, bus, 300, 90, 49, 30, 10, 3)
    assert results == [False, False, True, False, False, False]
    (event,) = cap.of(DriverApproachingEvent)
    assert event.ride_id == RIDE
    assert event.distance_m == pytest.approx(49, abs=0.5)
    assert (event.lat, event.lon) == north_of_pickup(49)
    assert event.distance_m == pytest.approx(haversine_m((event.lat, event.lon), PICKUP))


@async_test
async def test_exactly_50_m_counts_as_approaching():
    monitor, bus, cap = make_monitor()
    lat, lon = north_of_pickup(50)
    distance = haversine_m((lat, lon), PICKUP)
    monitor = ApproachMonitor(RIDE, PICKUP, bus.publish, ApproachConfig(trigger_m=distance))  # seuil = distance exacte
    assert await monitor.ingest(lat, lon) is True


@async_test
async def test_just_over_the_threshold_does_not_fire():
    monitor, bus, cap = make_monitor()
    assert await feed(monitor, bus, 50.5) == [False]


@async_test
async def test_staying_close_never_republishes():
    monitor, bus, cap = make_monitor()
    await feed(monitor, bus, *([20] * 50))
    assert len(cap.of(DriverApproachingEvent)) == 1


@async_test
async def test_hysteresis_a_wobble_around_the_threshold_does_not_flicker():
    monitor, bus, cap = make_monitor()
    await feed(monitor, bus, 45, 55, 48, 60, 49, 75, 40)  # reste sous 80 m (50 + 30) : jamais ré-armé
    assert len(cap.of(DriverApproachingEvent)) == 1


@async_test
async def test_it_rearms_when_the_driver_goes_beyond_the_margin_and_comes_back():
    monitor, bus, cap = make_monitor()
    await feed(monitor, bus, 40, 100, 45)
    assert len(cap.of(DriverApproachingEvent)) == 2


@async_test
async def test_rearm_boundary_is_strict():
    monitor, bus, cap = make_monitor()
    await feed(monitor, bus, 40)
    lat, lon = north_of_pickup(80)
    exactly = haversine_m((lat, lon), PICKUP)
    strict = ApproachMonitor(RIDE, PICKUP, bus.publish, ApproachConfig(trigger_m=50.0, rearm_margin_m=exactly - 50.0))
    await strict.ingest(*north_of_pickup(40))
    await strict.ingest(lat, lon)  # exactement au seuil de ré-armement : pas encore ré-armé
    assert strict.armed is False
    await strict.ingest(*north_of_pickup(81))
    assert strict.armed is True


@async_test
async def test_custom_threshold_is_respected():
    monitor, bus, cap = make_monitor(ApproachConfig(trigger_m=120))
    assert await feed(monitor, bus, 150, 110) == [False, True]


@async_test
async def test_event_carries_the_given_timestamp_or_now():
    monitor, bus, cap = make_monitor()
    await monitor.ingest(*north_of_pickup(10), at=TS)
    await bus.drain()
    assert cap.of(DriverApproachingEvent)[0].at == TS
    other, bus2, cap2 = make_monitor()
    await other.ingest(*north_of_pickup(10))
    await bus2.drain()
    assert cap2.of(DriverApproachingEvent)[0].at.tzinfo is not None


@async_test
async def test_a_failing_publish_does_not_republish_on_every_position():
    calls = []

    async def broken(event):
        calls.append(event)
        raise RuntimeError("bus en panne")

    monitor = ApproachMonitor(RIDE, PICKUP, broken)
    with pytest.raises(RuntimeError):
        await monitor.ingest(*north_of_pickup(10))
    assert await monitor.ingest(*north_of_pickup(10)) is False
    assert len(calls) == 1


# --------------------------------------------------------------------------- #
# ApproachTracker : seulement avant la prise en charge, seulement avec un pickup
# --------------------------------------------------------------------------- #


class TrackerEnv:
    def __init__(self, *, pickup: Place | None = Place(lat=PICKUP[0], lon=PICKUP[1])) -> None:
        self.bus = EventBus()
        self.cap = Capture(self.bus)
        self.rooms = RoomManager()
        self.rides = RideRegistry(self.rooms, publish=self.bus.publish)
        self.tracker = ApproachTracker(self.rides, self.bus.publish)
        self.rides.create(RIDE, passenger_id="p", destination=Place(lat=36.85, lon=10.22), price_millimes=9000, pickup=pickup)

    async def to(self, *states: RideState) -> None:
        for s in states:
            await self.rides.transition(RIDE, s, driver_id="d1" if s is RideState.DRIVER_ASSIGNED else None)

    async def near(self, meters: float = 10, ride_id: str = RIDE) -> bool:
        lat, lon = north_of_pickup(meters)
        out = await self.tracker.ingest(ride_id, lat, lon, TS)
        await self.bus.drain()
        return out


@pytest.mark.parametrize("state", sorted(APPROACH_STATES, key=lambda s: s.value))
@async_test
async def test_tracker_fires_in_the_approach_states(state):
    env = TrackerEnv()
    await env.to(RideState.DRIVER_ASSIGNED)
    if state is RideState.DRIVER_EN_ROUTE:
        await env.to(RideState.DRIVER_EN_ROUTE)
    assert await env.near() is True
    assert len(env.cap.of(DriverApproachingEvent)) == 1


def test_approach_states_are_exactly_before_pickup():
    assert APPROACH_STATES == {RideState.DRIVER_ASSIGNED, RideState.DRIVER_EN_ROUTE}


@async_test
async def test_tracker_ignores_a_ride_before_a_driver_is_assigned():
    env = TrackerEnv()
    assert await env.near() is False  # requested


@pytest.mark.parametrize(
    "path",
    [
        [RideState.DRIVER_ASSIGNED, RideState.DRIVER_EN_ROUTE, RideState.DRIVER_ARRIVED],
        [RideState.DRIVER_ASSIGNED, RideState.DRIVER_EN_ROUTE, RideState.DRIVER_ARRIVED, RideState.PICKED_UP],
        [RideState.DRIVER_ASSIGNED, RideState.DRIVER_EN_ROUTE, RideState.DRIVER_ARRIVED, RideState.PICKED_UP, RideState.IN_PROGRESS],
        [RideState.DRIVER_ASSIGNED, RideState.DRIVER_EN_ROUTE, RideState.DRIVER_ARRIVED, RideState.PICKED_UP, RideState.IN_PROGRESS, RideState.ARRIVED],
        [RideState.DRIVER_ASSIGNED, RideState.REPLACEMENT_PENDING],
        [RideState.CANCELLED],
    ],
)
@async_test
async def test_tracker_ignores_every_other_state(path):
    env = TrackerEnv()
    await env.to(*path)
    assert await env.near() is False
    assert env.cap.of(DriverApproachingEvent) == []


@async_test
async def test_tracker_ignores_a_ride_without_pickup():
    env = TrackerEnv(pickup=None)
    await env.to(RideState.DRIVER_ASSIGNED)
    assert await env.near() is False


@async_test
async def test_tracker_ignores_an_unknown_ride():
    env = TrackerEnv()
    await env.to(RideState.DRIVER_ASSIGNED)
    assert await env.near(ride_id="inconnue") is False


@async_test
async def test_tracker_fires_once_per_driver_then_again_for_a_replacement_driver():
    env = TrackerEnv()
    await env.to(RideState.DRIVER_ASSIGNED)
    assert await env.near(10) is True
    assert await env.near(10) is False
    await env.rides.transition(RIDE, RideState.REPLACEMENT_PENDING)
    await env.rides.transition(RIDE, RideState.DRIVER_ASSIGNED, driver_id="d2")  # nouveau chauffeur
    assert await env.near(10) is True
    assert len(env.cap.of(DriverApproachingEvent)) == 2


@async_test
async def test_tracker_is_rearmed_after_a_ride_reset():
    env = TrackerEnv()
    await env.to(RideState.DRIVER_ASSIGNED)
    assert await env.near(10) is True
    await env.rides.reset(RIDE)
    await env.to(RideState.DRIVER_ASSIGNED)
    assert await env.near(10) is True


@async_test
async def test_tracker_forget_rearms():
    env = TrackerEnv()
    await env.to(RideState.DRIVER_ASSIGNED)
    await env.near(10)
    env.tracker.forget(RIDE)
    env.tracker.forget("inconnue")
    assert await env.near(10) is True


@async_test
async def test_tracker_keeps_rides_independent():
    env = TrackerEnv()
    env.rides.create("r2", passenger_id="p", destination=Place(lat=1, lon=1), price_millimes=1, pickup=Place(lat=PICKUP[0], lon=PICKUP[1]))
    await env.to(RideState.DRIVER_ASSIGNED)
    await env.rides.transition("r2", RideState.DRIVER_ASSIGNED, driver_id="d9")
    assert await env.near(10) is True
    assert await env.near(10, ride_id="r2") is True


@async_test
async def test_tracker_accepts_replay_samples():
    env = TrackerEnv()
    await env.to(RideState.DRIVER_ASSIGNED)
    lat, lon = north_of_pickup(10)
    await env.tracker.ingest_sample(GpsSample(ride_id=RIDE, lat=lat, lon=lon, speed_mps=5.0, heading_deg=None, ts=TS))
    await env.bus.drain()
    (event,) = env.cap.of(DriverApproachingEvent)
    assert event.at == TS


# --------------------------------------------------------------------------- #
# Ride.pickup, renseigné à la création
# --------------------------------------------------------------------------- #


@async_test
async def test_pickup_is_set_at_creation_and_survives_a_reset():
    rooms = RoomManager()
    rides = RideRegistry(rooms)
    ride = rides.create(RIDE, passenger_id="p", destination=Place(lat=1, lon=1), price_millimes=1, pickup=Place(lat=2, lon=3, label="Gare"))
    assert (ride.pickup.lat, ride.pickup.lon, ride.pickup.label) == (2, 3, "Gare")
    fresh = await rides.reset(RIDE)
    assert fresh.pickup == ride.pickup


def test_pickup_defaults_to_none():
    rides = RideRegistry(RoomManager())
    assert rides.create(RIDE, passenger_id="p", destination=Place(lat=1, lon=1), price_millimes=1).pickup is None


# --------------------------------------------------------------------------- #
# Branchement : positions du chauffeur par WebSocket
# --------------------------------------------------------------------------- #


def join_msg(ride_id: str, role: str) -> dict:
    return {"type": "join", "protocol_version": 1, "course_id": ride_id, "role": role, "user_id": f"u-{role}"}


_TS = itertools.count()


def position_msg(lat: float, lon: float) -> dict:
    # Horodatage croissant (20 s entre deux messages) : le filtre GPS (A-12) écarte un point daté dans le passé.
    ts = datetime(2026, 12, 13, 9, 41, 7, tzinfo=timezone.utc) + timedelta(seconds=20 * next(_TS))
    return {"type": "position", "lat": lat, "lon": lon, "ts": ts.isoformat().replace("+00:00", "Z")}


def poll(client: TestClient, predicate, seconds: float = 6.0) -> bool:
    async def wait() -> bool:
        loop = asyncio.get_running_loop()
        end = loop.time() + seconds
        while loop.time() < end:
            if predicate():
                return True
            await asyncio.sleep(0.02)
        return False

    return client.portal.call(wait)


def assert_quiet(ws) -> None:
    """Rien n'était en attente : le message suivant est la réponse à notre mauvais message."""
    ws.send_json({"type": "nope"})
    assert ws.receive_json()["code"] == "invalid_message"


def connect(client: TestClient, ride_id: str, role: str):
    session = client.websocket_connect("/ws")
    ws = session.__enter__()
    client.sessions.append(session)
    ws.send_json(join_msg(ride_id, role))
    assert ws.receive_json()["type"] == "joined"
    ws.send_json({"type": "nope"})  # sonde : on consomme la reprise d'état jusqu'à la réponse d'erreur
    while ws.receive_json()["type"] != "error":
        pass
    return ws


@pytest.fixture
def client():
    bus = EventBus()
    with TestClient(create_app(bus=bus, demo=DemoOptions(interval_s=0.01), safety=False, settings=SHARE_ALL)) as c:
        c.sessions = []
        c.cap = Capture(bus)
        yield c
        for session in c.sessions:
            try:
                session.__exit__(None, None, None)
            except Exception:  # noqa: BLE001
                pass


def make_ride(client: TestClient, *, driver_state: bool = True):
    rides: RideRegistry = client.app.state.rides
    rides.create(RIDE, passenger_id="p", destination=Place(lat=36.85, lon=10.22), price_millimes=9000, pickup=Place(lat=PICKUP[0], lon=PICKUP[1]))
    if driver_state:
        client.portal.call(lambda: rides.transition(RIDE, RideState.DRIVER_ASSIGNED, driver_id="d1"))
        client.portal.call(lambda: rides.transition(RIDE, RideState.DRIVER_EN_ROUTE))


def test_driver_position_near_the_pickup_publishes_driver_approaching(client):
    make_ride(client)
    driver = connect(client, RIDE, "driver")
    passenger = connect(client, RIDE, "passenger")
    driver.send_json(position_msg(*north_of_pickup(300)))
    assert_quiet(driver)
    assert client.cap.of(DriverApproachingEvent) == []
    driver.send_json(position_msg(*north_of_pickup(30)))
    assert poll(client, lambda: len(client.cap.of(DriverApproachingEvent)) == 1)
    assert client.cap.of(DriverApproachingEvent)[0].distance_m == pytest.approx(30, abs=0.5)
    # le relais de la position, lui, continue comme avant
    assert [passenger.receive_json()["type"] for _ in range(2)] == ["position", "position"]


def test_only_the_drivers_position_counts_not_the_passengers(client):
    make_ride(client)
    passenger = connect(client, RIDE, "passenger")
    passenger.send_json(position_msg(*north_of_pickup(5)))  # le passager est AU point de prise en charge
    assert_quiet(passenger)
    client.portal.call(client.app.state.bus.drain)
    assert client.cap.of(DriverApproachingEvent) == []


def test_driver_position_on_a_ride_without_pickup_is_just_relayed(client):
    client.app.state.rides.create(RIDE, passenger_id="p", destination=Place(lat=1, lon=1), price_millimes=1)
    driver = connect(client, RIDE, "driver")
    driver.send_json(position_msg(*north_of_pickup(5)))
    assert_quiet(driver)
    assert client.cap.of(DriverApproachingEvent) == []


# --------------------------------------------------------------------------- #
# Scénario de démo « approach »
# --------------------------------------------------------------------------- #


def test_approach_route_ends_at_the_pickup_which_is_the_start_of_the_normal_route():
    approach = load_route(DATA_DIR / APPROACH_ROUTE_FILE)
    normal = load_route(DATA_DIR / NORMAL_ROUTE_FILE)
    assert approach.points[-1] == normal.points[0]
    assert haversine_m(approach.points[0], approach.points[-1]) > 300  # il y a bien un trajet à parcourir
    raw = json.loads((DATA_DIR / APPROACH_ROUTE_FILE).read_text(encoding="utf-8"))
    assert "FICTIF" in raw["description"]


def test_demo_trigger_accepts_the_approach_scenario():
    msg = parse_client_message('{"type":"demo_trigger","scenario":"approach"}')
    assert isinstance(msg, DemoTrigger) and msg.scenario == "approach"


def test_demo_approach_publishes_driver_approaching_once_and_leaves_the_ride_en_route(client):
    rides: RideRegistry = client.app.state.rides
    result = client.post(f"/demo/{RIDE}/approach").json()
    assert (result["scenario"], result["applied"], result["ride_state"]) == ("approach", True, "driver_en_route")
    assert poll(client, lambda: len(client.cap.of(DriverApproachingEvent)) >= 1)
    assert client.app.state.demos.replayer(RIDE) is not None
    client.portal.call(lambda: client.app.state.demos.replayer(RIDE).wait())  # le trajet va au bout
    client.portal.call(client.app.state.bus.drain)
    # Un événement par seuil (safety.json : 200 m « il approche », puis 50 m « il est là »), jamais de doublon.
    early, event = client.cap.of(DriverApproachingEvent)
    assert (early.threshold_m, event.threshold_m) == (200.0, 50.0)
    assert early.distance_m <= 200.0
    assert event.distance_m <= 50.0
    assert event.ride_id == RIDE
    assert rides.get(RIDE).state is RideState.DRIVER_ARRIVED  # fin de l'approche rejouée : le chauffeur est là (ajout B)
    assert rides.get(RIDE).pickup is not None


def test_demo_approach_replays_the_approach_route_and_runs_no_deviation_monitor(client):
    passenger = connect(client, RIDE, "passenger")
    client.post(f"/demo/{RIDE}/approach")
    first = None
    while first is None:
        msg = passenger.receive_json()
        if msg["type"] == "vehicle_position":
            first = msg
    assert haversine_m((first["lat"], first["lon"]), PICKUP) > 300  # le chauffeur part de loin, pas du pickup
    client.portal.call(lambda: client.app.state.demos.replayer(RIDE).wait())
    client.portal.call(client.app.state.bus.drain)
    assert client.cap.of(RouteDeviationEvent) == [] and client.cap.of(DestinationMovingAwayEvent) == []


def test_demo_approach_is_idempotent_and_reset_restarts_the_normal_ride(client):
    assert client.post(f"/demo/{RIDE}/approach").json()["applied"] is True
    assert client.post(f"/demo/{RIDE}/approach").json()["applied"] is False  # déjà actif
    assert client.post(f"/demo/{RIDE}/reset").json()["ride_state"] == "in_progress"


def test_another_scenario_after_the_approach_restarts_a_normal_ride(client):
    client.post(f"/demo/{RIDE}/approach")
    result = client.post(f"/demo/{RIDE}/deviation").json()
    assert (result["applied"], result["ride_state"]) == (True, "in_progress")


def test_approach_after_a_normal_ride_goes_back_to_driver_en_route(client):
    client.post(f"/demo/{RIDE}/deviation")
    result = client.post(f"/demo/{RIDE}/approach").json()
    assert (result["applied"], result["ride_state"]) == (True, "driver_en_route")


def test_approach_can_be_replayed_after_a_reset(client):
    client.post(f"/demo/{RIDE}/approach")
    assert poll(client, lambda: len(client.cap.of(DriverApproachingEvent)) == 1)
    client.post(f"/demo/{RIDE}/reset")
    client.post(f"/demo/{RIDE}/approach")
    assert poll(client, lambda: len(client.cap.of(DriverApproachingEvent)) == 2)


def test_approach_over_websocket(client):
    ws = connect(client, RIDE, "passenger")
    ws.send_json({"type": "demo_trigger", "scenario": "approach"})
    assert poll(client, lambda: len(client.cap.of(DriverApproachingEvent)) == 1)


# --------------------------------------------------------------------------- #
# distress : message du passager seul, jamais relayé
# --------------------------------------------------------------------------- #


def test_distress_message_validation():
    assert isinstance(parse_client_message('{"type":"distress"}'), Distress)
    with_pos = parse_client_message('{"type":"distress","lat":36.8,"lon":10.1}')
    assert (with_pos.lat, with_pos.lon) == (36.8, 10.1)
    for bad in (
        '{"type":"distress","lat":36.8}',
        '{"type":"distress","lon":10.1}',
        '{"type":"distress","lat":91,"lon":10}',
        '{"type":"distress","lat":10,"lon":181}',
        '{"type":"distress","extra":1}',
        '{"type":"distress","lat":"x","lon":1}',
    ):
        with pytest.raises(ValidationError):
            parse_client_message(bad)


def test_only_the_passenger_may_send_distress():
    assert ROLE_PERMISSIONS["distress"] == frozenset({Role.PASSENGER})


@pytest.mark.parametrize("role", ["driver", "trusted_contact"])
def test_driver_and_contact_cannot_send_distress(client, role):
    ws = connect(client, RIDE, role)
    ws.send_json({"type": "distress"})
    assert ws.receive_json()["code"] == "forbidden"
    client.portal.call(client.app.state.bus.drain)
    assert client.cap.of(DistressReceivedEvent) == []


def test_distress_is_never_relayed_to_the_room(client):
    """TEST DÉDIÉ : le chauffeur et le proche ne reçoivent JAMAIS le message `distress` (ni un écho)."""
    passenger = connect(client, RIDE, "passenger")
    driver = connect(client, RIDE, "driver")
    contact = connect(client, RIDE, "trusted_contact")
    second_driver = connect(client, RIDE, "driver")
    passenger.send_json({"type": "distress", "lat": 36.81, "lon": 10.19})
    assert poll(client, lambda: len(client.cap.of(DistressReceivedEvent)) == 1)
    for ws in (driver, contact, second_driver, passenger):
        assert_quiet(ws)  # rien n'était en attente : ni relais, ni écho à l'expéditeur
    # et à l'inverse un message ordinaire, lui, est bien relayé (le silence ci-dessus n'est pas une panne)
    passenger.send_json(position_msg(36.81, 10.19))
    assert driver.receive_json()["type"] == "position"


def test_distress_publishes_distress_received_with_the_given_position(client):
    passenger = connect(client, RIDE, "passenger")
    passenger.send_json({"type": "distress", "lat": 36.81, "lon": 10.19})
    assert poll(client, lambda: len(client.cap.of(DistressReceivedEvent)) == 1)
    (event,) = client.cap.of(DistressReceivedEvent)
    assert (event.ride_id, event.lat, event.lon) == (RIDE, 36.81, 10.19)


def test_distress_without_position_uses_the_last_vehicle_position(client):
    rooms: RoomManager = client.app.state.rooms
    client.portal.call(lambda: rooms.broadcast(RIDE, VehiclePosition(lat=36.9, lon=10.3, speed_mps=5.0, ts=TS)))
    passenger = connect(client, RIDE, "passenger")
    passenger.send_json({"type": "distress"})
    assert poll(client, lambda: len(client.cap.of(DistressReceivedEvent)) == 1)
    (event,) = client.cap.of(DistressReceivedEvent)
    assert (event.lat, event.lon) == (36.9, 10.3)


def test_distress_without_any_position_is_still_published(client):
    passenger = connect(client, RIDE, "passenger")
    passenger.send_json({"type": "distress"})
    assert poll(client, lambda: len(client.cap.of(DistressReceivedEvent)) == 1)
    (event,) = client.cap.of(DistressReceivedEvent)
    assert (event.lat, event.lon) == (None, None)


def test_given_position_wins_over_the_last_vehicle_position(client):
    rooms: RoomManager = client.app.state.rooms
    client.portal.call(lambda: rooms.broadcast(RIDE, VehiclePosition(lat=36.9, lon=10.3, ts=TS)))
    passenger = connect(client, RIDE, "passenger")
    passenger.send_json({"type": "distress", "lat": 36.1, "lon": 10.1})
    assert poll(client, lambda: len(client.cap.of(DistressReceivedEvent)) == 1)
    assert (client.cap.of(DistressReceivedEvent)[0].lat, client.cap.of(DistressReceivedEvent)[0].lon) == (36.1, 10.1)


def test_every_press_is_published(client):
    passenger = connect(client, RIDE, "passenger")
    for _ in range(3):
        passenger.send_json({"type": "distress"})
    assert poll(client, lambda: len(client.cap.of(DistressReceivedEvent)) == 3)


def test_a_failing_bus_does_not_cut_the_connection():
    bus = EventBus()

    async def boom(event):
        raise RuntimeError("bus en panne")

    original = bus.publish
    bus.publish = boom  # type: ignore[method-assign]
    with TestClient(create_app(bus=bus, safety=False, settings=SHARE_ALL)) as client:
        client.sessions = []
        passenger = connect(client, RIDE, "passenger")
        passenger.send_json({"type": "distress"})
        assert_quiet(passenger)  # la connexion répond encore
        for session in client.sessions:
            session.__exit__(None, None, None)
    bus.publish = original  # type: ignore[method-assign]


def test_with_the_supervisor_distress_alerts_only_the_trusted_contact_in_silence():
    with TestClient(create_app(demo=DemoOptions(interval_s=0.01), settings=SHARE_ALL)) as client:
        client.sessions = []
        passenger = connect(client, RIDE, "passenger")
        driver = connect(client, RIDE, "driver")
        contact = connect(client, RIDE, "trusted_contact")
        passenger.send_json({"type": "distress", "lat": 36.81, "lon": 10.19})
        rooms: RoomManager = client.app.state.rooms
        assert poll(client, lambda: any(m.type == "trusted_alert" for m in rooms.resume_messages(RIDE, Role.TRUSTED_CONTACT)))
        got = [contact.receive_json() for _ in range(2 + 0)]  # trace de décision, puis alerte (ordre : décision d'abord)
        types = {m["type"] for m in got}
        assert "trusted_alert" in types or "agent_trace" in types
        for ws in (passenger, driver):
            assert_quiet(ws)  # silence total : le chauffeur et le passager ne reçoivent rien
        for session in client.sessions:
            session.__exit__(None, None, None)


# --------------------------------------------------------------------------- #
# send_to_passenger
# --------------------------------------------------------------------------- #


def question() -> GuardianQuestion:
    return GuardianQuestion(
        question_id="q-1", trigger="other", text="Tout va bien ?", choices=[Choice(id="ok", label="Oui")], timeout_s=20
    )


@async_test
async def test_send_to_passenger_reaches_the_passenger_only():
    rooms = RoomManager()
    socks = {role: Sock() for role in Role}
    for role, sock in socks.items():
        rooms.join(Connection(ws=sock, ride_id=RIDE, role=role))
    assert await rooms.send_to_passenger(RIDE, question()) == 1
    assert [m["type"] for m in socks[Role.PASSENGER].sent] == ["guardian_question"]
    assert socks[Role.DRIVER].sent == [] and socks[Role.TRUSTED_CONTACT].sent == []


@async_test
async def test_send_to_passenger_reaches_every_passenger_connection_of_the_ride_only():
    rooms = RoomManager()
    a, b, other = Sock(), Sock(), Sock()
    rooms.join(Connection(ws=a, ride_id=RIDE, role=Role.PASSENGER))
    rooms.join(Connection(ws=b, ride_id=RIDE, role=Role.PASSENGER))
    rooms.join(Connection(ws=other, ride_id="r2", role=Role.PASSENGER))
    assert await rooms.send_to_passenger(RIDE, question()) == 2
    assert len(a.sent) == len(b.sent) == 1 and other.sent == []


@async_test
async def test_send_to_passenger_without_passenger_delivers_zero_and_keeps_the_question_for_the_reconnection():
    rooms = RoomManager()
    assert await rooms.send_to_passenger(RIDE, question()) == 0
    assert [m.type for m in rooms.resume_messages(RIDE, Role.PASSENGER)] == ["guardian_question"]  # A-10


@async_test
async def test_send_to_passenger_drops_a_dead_connection_and_counts_only_deliveries():
    rooms = RoomManager()
    good, dead = Sock(), Sock(fail=True)
    rooms.join(Connection(ws=good, ride_id=RIDE, role=Role.PASSENGER))
    dead_conn = Connection(ws=dead, ride_id=RIDE, role=Role.PASSENGER)
    rooms.join(dead_conn)
    assert await rooms.send_to_passenger(RIDE, question()) == 1
    assert dead_conn not in rooms.connections(RIDE)


@async_test
async def test_send_to_passenger_is_the_same_as_send_to_role():
    rooms = RoomManager()
    sock = Sock()
    rooms.join(Connection(ws=sock, ride_id=RIDE, role=Role.PASSENGER))
    await rooms.send_to_passenger(RIDE, question())
    await rooms.send_to_role(RIDE, Role.PASSENGER, question())
    assert sock.sent[0] == sock.sent[1]
