"""Tests de la détection d'écart, d'éloignement et d'arrêt (A-06).

Lancer depuis backend/ :  python -m pytest
Les temps sont ceux des horodatages des positions : aucun test n'attend.
"""

from __future__ import annotations

import asyncio
import logging
import random
from datetime import datetime, timedelta, timezone

import pytest

from app.core.events import (
    DestinationMovingAwayEvent,
    Event,
    EventBus,
    ProlongedStopEvent,
    RouteDeviationEvent,
)
from app.core.ride import RideRegistry
from app.core.rooms import RoomManager
from app.geo.monitor import LocalProjection, MonitorConfig, MonitorError, RideMonitor
from app.geo.replay import DATA_DIR, GpsReplayer, GpsSample, haversine_m, load_route
from app.protocol import Place

RIDE = "r1"
T0 = datetime(2026, 12, 13, 9, 0, 0, tzinfo=timezone.utc)

# Trajet de test synthétique : une droite vers l'est (≈ 1,78 km), destination à son extrémité.
EAST_START, EAST_END = (36.8, 10.18), (36.8, 10.20)
M_PER_DEG_LAT = 111_194.9  # ≈ 1° de latitude en mètres (sphère de 6 371 km)


def at_east(x_m: float, y_m: float = 0.0) -> tuple[float, float]:
    """Point à x_m mètres à l'est et y_m mètres au nord du début de la droite."""
    import math

    return (36.8 + y_m / M_PER_DEG_LAT, 10.18 + x_m / (M_PER_DEG_LAT * math.cos(math.radians(36.8))))


def sample(pos, t: float, speed: float | None = 10.0, factor: int = 1) -> GpsSample:
    return GpsSample(
        ride_id=RIDE, lat=pos[0], lon=pos[1], speed_mps=speed, heading_deg=None,
        ts=T0 + timedelta(seconds=t), speed_factor=factor,
    )


class Recorder:
    def __init__(self) -> None:
        self.events: list[Event] = []

    async def __call__(self, event: Event) -> None:
        self.events.append(event)

    def types(self) -> list[str]:
        return [e.type for e in self.events]


def make_monitor(config: MonitorConfig | None = None, route=(EAST_START, EAST_END), dest=EAST_END):
    rec = Recorder()
    return RideMonitor(RIDE, route, dest, rec, config), rec


def feed(monitor: RideMonitor, samples) -> None:
    async def go():
        for s in samples:
            await monitor.ingest(s)

    asyncio.run(go())


# --------------------------------------------------------------------------- #
# Projection, configuration, construction
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "a, b",
    [
        ((36.80, 10.18), (36.809, 10.18)),  # 1 km vers le nord
        ((36.80, 10.18), (36.80, 10.191)),  # 1 km vers l'est
        ((36.75, 10.10), (36.84, 10.20)),  # 13 km en diagonale
        ((36.65, 10.00), (36.93, 10.35)),  # 44 km en diagonale
    ],
)
def test_projection_matches_haversine_at_city_scale(a, b):
    import math

    proj = LocalProjection(36.80, 10.18)
    flat = math.dist(proj.to_xy(*a), proj.to_xy(*b))
    assert flat == pytest.approx(haversine_m(a, b), rel=1e-3)  # mesuré : < 0,01 % jusqu'à 44 km


def test_projection_origin_is_zero_and_axes_point_east_and_north():
    proj = LocalProjection(36.80, 10.18)
    assert proj.to_xy(36.80, 10.18) == (0.0, 0.0)
    x, y = proj.to_xy(36.80, 10.19)
    assert x > 0 and y == 0
    x, y = proj.to_xy(36.81, 10.18)
    assert x == 0 and y > 0


def test_route_with_fewer_than_two_points_is_refused():
    with pytest.raises(MonitorError):
        RideMonitor(RIDE, [EAST_START], EAST_END, Recorder())
    with pytest.raises(MonitorError):
        RideMonitor(RIDE, [], EAST_END, Recorder())


@pytest.mark.parametrize(
    "kwargs",
    [
        {"deviation_threshold_m": 0},
        {"deviation_threshold_m": -5},
        {"deviation_clear_ratio": 0},
        {"deviation_clear_ratio": 1},
        {"moving_away_streak": 0},
        {"moving_away_streak": 2.5},
        {"moving_away_min_delta_m": -1},
        {"stop_speed_mps": -0.1},
        {"stop_duration_s": 0},
    ],
)
def test_invalid_config_is_refused(kwargs):
    with pytest.raises(MonitorError):
        MonitorConfig(**kwargs)


def test_default_thresholds_are_the_ones_of_the_brief():
    cfg = MonitorConfig()
    assert (cfg.deviation_threshold_m, cfg.moving_away_streak, cfg.stop_duration_s) == (300.0, 5, 180.0)


def test_from_ride_uses_the_planned_route_and_the_destination_of_the_ride():
    async def scenario():
        reg = RideRegistry(RoomManager())
        ride = reg.create(
            RIDE, passenger_id="p1", destination=Place(lat=EAST_END[0], lon=EAST_END[1]),
            price_millimes=5000, planned_route=[EAST_START, EAST_END],
        )
        rec = Recorder()
        monitor = RideMonitor.from_ride(ride, rec)
        await monitor.ingest(sample(at_east(900, 400), 0))  # 400 m au nord de la route
        assert rec.types() == ["route_deviation"]
        assert rec.events[0].ride_id == RIDE
        # destination = bout de la droite
        assert rec.events[0].distance_to_destination_m == pytest.approx(
            haversine_m(at_east(900, 400), EAST_END), rel=2e-3
        )

    asyncio.run(scenario())


# --------------------------------------------------------------------------- #
# Écart à l'itinéraire
# --------------------------------------------------------------------------- #


def test_deviation_is_published_when_the_gap_exceeds_the_threshold():
    m, rec = make_monitor()
    feed(m, [sample(at_east(100, 0), 0), sample(at_east(200, 250), 1.5), sample(at_east(300, 320), 3.0)])
    assert rec.types() == ["route_deviation"]  # 250 m : rien ; 320 m : écart
    e = rec.events[0]
    assert isinstance(e, RouteDeviationEvent)
    assert e.distance_m == pytest.approx(320, abs=1)
    assert (e.lat, e.lon) == at_east(300, 320)  # la position du véhicule
    assert e.at == T0 + timedelta(seconds=3.0)
    assert e.distance_to_destination_m == pytest.approx(haversine_m(at_east(300, 320), EAST_END), rel=2e-3)


def test_gap_distance_is_measured_to_the_line_not_to_the_nearest_vertex():
    # route à 2 sommets distants de 1,78 km : un point au milieu et 200 m au nord est à 200 m du tracé,
    # mais à ~900 m du sommet le plus proche. Seul le calcul au segment reste sous le seuil de 300 m.
    m, rec = make_monitor()
    feed(m, [sample(at_east(900, 200), 0)])
    assert rec.events == []


def test_a_point_exactly_on_the_threshold_does_not_trigger():
    m, rec = make_monitor()
    feed(m, [sample(at_east(900, 299.0), 0)])
    assert rec.events == []


def test_deviation_is_not_repeated_while_the_car_stays_off_route():
    m, rec = make_monitor()
    feed(m, [sample(at_east(100 + 15 * i, 400 + 5 * i), 1.5 * i) for i in range(40)])
    assert rec.types() == ["route_deviation"]


def test_deviation_hysteresis_oscillation_around_threshold_publishes_once():
    m, rec = make_monitor()
    gaps = [0, 100, 310, 290, 310, 295, 310]  # 290 et 295 restent au-dessus de 240 (= 300 × 0,8)
    feed(m, [sample(at_east(900, g), 1.5 * i) for i, g in enumerate(gaps)])
    assert rec.types() == ["route_deviation"]


def test_deviation_is_rearmed_after_the_car_comes_back_under_the_clear_threshold():
    m, rec = make_monitor()
    gaps = [0, 310, 200, 100, 310]  # sort, revient sous 240, ressort
    feed(m, [sample(at_east(900, g), 1.5 * i) for i, g in enumerate(gaps)])
    assert rec.types() == ["route_deviation", "route_deviation"]


def test_custom_deviation_threshold():
    m, rec = make_monitor(MonitorConfig(deviation_threshold_m=100))
    feed(m, [sample(at_east(900, 120), 0)])
    assert rec.types() == ["route_deviation"]


# --------------------------------------------------------------------------- #
# Éloignement de la destination
# --------------------------------------------------------------------------- #


def moving_west(n: int, start_x: float = 1000, step: float = 15, t0: float = 0.0):
    """n+1 positions sur la route qui s'éloignent de la destination (à l'est) de `step` m par pas."""
    return [sample(at_east(start_x - step * i), t0 + 1.5 * i) for i in range(n + 1)]


def test_moving_away_is_published_after_five_consecutive_increases():
    m, rec = make_monitor()
    feed(m, moving_west(4))  # 4 hausses : pas encore
    assert rec.events == []
    feed(m, [sample(at_east(1000 - 15 * 5), 1.5 * 5)])  # 5e hausse
    assert rec.types() == ["destination_moving_away"]
    e = rec.events[0]
    assert isinstance(e, DestinationMovingAwayEvent)
    assert e.consecutive_positions == 5
    assert e.delta_m == pytest.approx(75, abs=1)  # hausse TOTALE sur la série
    # Référence sphérique (haversine) ; le moniteur mesure en UTM (ellipsoïde), plus juste : jusqu'à ≈ 0,3 % d'écart.
    assert e.distance_to_destination_m == pytest.approx(haversine_m(at_east(1000 - 75), EAST_END), rel=0.004)
    assert (e.lat, e.lon) == at_east(1000 - 75)


def test_moving_away_is_not_repeated_while_the_series_continues():
    m, rec = make_monitor()
    feed(m, moving_west(30))
    assert rec.types() == ["destination_moving_away"]


def test_moving_away_is_rearmed_after_the_series_is_broken():
    m, rec = make_monitor()
    first = moving_west(8)
    back = [sample(at_east(1000 - 15 * 8 + 15 * (i + 1)), 20 + 1.5 * i) for i in range(2)]  # on se rapproche : série brisée
    second = moving_west(8, start_x=1000 - 15 * 8 + 30, t0=30)[1:]
    feed(m, first + back + second)
    assert rec.types() == ["destination_moving_away", "destination_moving_away"]


def test_a_plateau_breaks_the_series():
    m, rec = make_monitor()
    pts = moving_west(3) + [sample(at_east(1000 - 45), 6.0)] + [sample(at_east(1000 - 45 - 15 * i), 7.5 + 1.5 * i) for i in range(1, 4)]
    feed(m, pts)  # 3 hausses, un point identique (distance égale), 3 hausses : jamais 5 de suite
    assert rec.events == []


def test_gps_jitter_of_a_car_that_is_not_going_anywhere_does_not_trigger():
    # petites hausses de 3 m, 17 fois de suite = 51 m. Avec 5 hausses seulement (15 m) : rien.
    m, rec = make_monitor()
    feed(m, [sample(at_east(1000 - 3 * i), 1.5 * i) for i in range(6)])
    assert rec.events == []


def test_moving_away_waits_for_the_minimum_total_increase():
    m, rec = make_monitor()
    samples = [sample(at_east(1000 - 3 * i), 1.5 * i) for i in range(30)]
    feed(m, samples)
    assert rec.types() == ["destination_moving_away"]
    e = rec.events[0]
    assert e.consecutive_positions == 17  # 17 × 3 m = 51 m : le seuil de 50 m n'est franchi qu'ici
    assert e.delta_m >= 50


def test_custom_moving_away_parameters():
    m, rec = make_monitor(MonitorConfig(moving_away_streak=3, moving_away_min_delta_m=0))
    feed(m, moving_west(3))
    assert rec.types() == ["destination_moving_away"]
    assert rec.events[0].consecutive_positions == 3


def test_approaching_the_destination_never_triggers_moving_away():
    m, rec = make_monitor()
    feed(m, [sample(at_east(100 + 15 * i), 1.5 * i) for i in range(60)])
    assert rec.events == []


# --------------------------------------------------------------------------- #
# Arrêt prolongé
# --------------------------------------------------------------------------- #

STOP_POS = at_east(500)


def stopped(n: int, step_s: float = 10.0, t0: float = 0.0, speed: float | None = 0.0, factor: int = 1):
    return [sample(STOP_POS, t0 + step_s * i, speed, factor) for i in range(n)]


def test_stop_shorter_than_three_minutes_triggers_nothing():
    m, rec = make_monitor()
    feed(m, stopped(18))  # 0 à 170 s
    assert rec.events == []


def test_prolonged_stop_is_published_at_three_minutes_with_facts_for_the_guardian():
    m, rec = make_monitor()
    feed(m, stopped(19))  # 0 à 180 s
    assert rec.types() == ["prolonged_stop"]
    e = rec.events[0]
    assert isinstance(e, ProlongedStopEvent)
    assert e.stopped_for_s == 180.0
    assert (e.lat, e.lon) == STOP_POS
    assert e.distance_to_destination_m == pytest.approx(haversine_m(STOP_POS, EAST_END), rel=0.004)  # cf. UTM vs sphère
    assert e.at == T0 + timedelta(seconds=180)


def test_prolonged_stop_is_not_repeated_while_stopped():
    m, rec = make_monitor()
    feed(m, stopped(100))  # ~16 minutes d'arrêt
    assert rec.types() == ["prolonged_stop"]


def test_prolonged_stop_is_rearmed_when_the_car_drives_again():
    m, rec = make_monitor()
    drive = [sample(at_east(500 + 15 * (i + 1)), 200 + 1.5 * i, 10.0) for i in range(3)]
    feed(m, stopped(19) + drive + stopped(19, t0=300))
    assert rec.types() == ["prolonged_stop", "prolonged_stop"]


def test_moving_again_resets_the_stop_clock():
    m, rec = make_monitor()
    moving = [sample(STOP_POS, 100, 8.0)]  # un point en mouvement au milieu : l'horloge repart de zéro
    feed(m, stopped(10) + moving + stopped(10, t0=110))  # 90 s + mouvement + 90 s : jamais 180 s d'affilée
    assert rec.events == []


def test_speed_is_derived_from_positions_when_the_source_gives_none():
    m, rec = make_monitor()
    feed(m, stopped(19, speed=None))  # même point, vitesse dérivée = 0
    assert rec.types() == ["prolonged_stop"]

    m2, rec2 = make_monitor()
    drive = [sample(at_east(100 + 15 * i), 1.5 * i, speed=None) for i in range(200)]  # 10 m/s dérivés
    feed(m2, drive)
    assert [t for t in rec2.types() if t == "prolonged_stop"] == []


def test_first_sample_without_speed_concludes_nothing():
    m, rec = make_monitor(MonitorConfig(stop_duration_s=1))
    feed(m, [sample(STOP_POS, 0, speed=None)])
    assert rec.events == []


def test_replay_speed_factor_scales_durations():
    m, rec = make_monitor()
    # x5 : 2 s réelles entre deux positions = 10 s de temps véhicule → 3 minutes en 36 s réelles
    feed(m, stopped(19, step_s=2.0, factor=5))
    assert rec.types() == ["prolonged_stop"]
    assert rec.events[0].stopped_for_s == 180.0


def test_custom_stop_parameters():
    m, rec = make_monitor(MonitorConfig(stop_duration_s=60, stop_speed_mps=2.0))
    feed(m, stopped(7, speed=1.5))  # 1,5 m/s < 2 m/s : à l'arrêt ; 60 s atteints au 7e point
    assert rec.types() == ["prolonged_stop"]


def test_crawling_traffic_above_the_stop_speed_is_not_a_stop():
    m, rec = make_monitor()
    feed(m, stopped(40, speed=0.8))
    assert rec.events == []


# --------------------------------------------------------------------------- #
# Robustesse
# --------------------------------------------------------------------------- #


def test_out_of_order_position_is_ignored():
    m, rec = make_monitor()
    feed(m, [sample(STOP_POS, 100, 0.0), sample(STOP_POS, 50, 0.0)] + stopped(19, t0=100))
    assert rec.types() == ["prolonged_stop"]
    assert rec.events[0].stopped_for_s == 180.0  # pas de durée négative ni doublée


def test_a_late_position_that_claims_movement_does_not_reset_the_stop_clock():
    m, rec = make_monitor()
    late = sample(STOP_POS, 40, speed=10.0)  # arrivée en retard : horodatée AVANT les positions déjà traitées
    feed(m, stopped(18) + [late] + stopped(1, t0=180))  # arrêtée de 0 à 180 s
    assert rec.types() == ["prolonged_stop"]
    assert rec.events[0].stopped_for_s == 180.0


def test_a_failing_publisher_is_logged_without_content_and_does_not_break_detection(caplog):
    calls: list[str] = []

    async def broken(event: Event) -> None:
        calls.append(event.type)
        raise RuntimeError("secret 36.8")

    m = RideMonitor(RIDE, (EAST_START, EAST_END), EAST_END, broken)
    with caplog.at_level(logging.ERROR, logger="rafik.monitor"):
        feed(m, [sample(at_east(900, g), 1.5 * i) for i, g in enumerate([0, 310, 100, 310])])
    assert calls == ["route_deviation", "route_deviation"]  # la détection a continué (et ré-armé)
    assert "RuntimeError" in caplog.text and RIDE in caplog.text
    assert "secret" not in caplog.text


def test_when_several_anomalies_occur_on_the_same_position_the_order_is_fixed():
    m, rec = make_monitor(MonitorConfig(moving_away_streak=1, moving_away_min_delta_m=0, stop_duration_s=1))
    # position 1 : sur la route ; position 2 : plus loin de la destination, loin de la route, à l'arrêt
    feed(m, [sample(at_east(900), 0, 0.0), sample(at_east(800, 400), 5, 0.0)])
    assert rec.types() == ["route_deviation", "destination_moving_away", "prolonged_stop"]


# --------------------------------------------------------------------------- #
# Avec les vrais trajets (fictifs en attendant ceux de F) et le vrai rejeu
# --------------------------------------------------------------------------- #


def run_replay(planned, driven_first, switch_to=None, switch_after: int = 30, bus: EventBus | None = None):
    """Rejoue `driven_first`, bascule sur `switch_to` après `switch_after` positions, et retourne les événements
    dans l'ordre de publication."""
    rec = Recorder()
    monitor = RideMonitor(RIDE, planned.points, planned.points[-1], bus.publish if bus else rec)
    count = 0

    async def instant(_seconds: float) -> None:
        await asyncio.sleep(0)

    async def scenario():
        nonlocal count

        async def sink(s: GpsSample) -> None:
            nonlocal count
            count += 1
            await monitor.ingest(s)
            if switch_to is not None and count == switch_after:
                replayer.switch_route(switch_to)

        replayer = GpsReplayer(RIDE, driven_first, RoomManager(), on_position=sink, sleep=instant)
        replayer.start()
        await replayer.wait()
        if bus:
            await bus.drain()

    asyncio.run(scenario())
    return rec.events, count


@pytest.fixture(scope="module")
def routes():
    return load_route(DATA_DIR / "route_normal.json"), load_route(DATA_DIR / "route_deviated.json")


def test_normal_trip_triggers_nothing(routes):
    normal, _ = routes
    events, count = run_replay(normal, normal)
    assert count == len(normal.points)  # le trajet est allé au bout
    assert events == []


def test_normal_trip_with_gps_noise_triggers_nothing(routes):
    normal, _ = routes
    rng = random.Random(42)  # graine fixe : le test est reproductible
    noisy = [
        sample((lat + rng.uniform(-9e-5, 9e-5), lon + rng.uniform(-1.1e-4, 1.1e-4)), 1.5 * i)  # ≈ ±10 m
        for i, (lat, lon) in enumerate(normal.points)
    ]
    m = RideMonitor(RIDE, normal.points, normal.points[-1], rec := Recorder())
    feed(m, noisy)
    assert rec.events == []


def test_deviated_trip_triggers_deviation_then_moving_away_once_each(routes):
    normal, deviation = routes
    events, count = run_replay(normal, normal, switch_to=deviation)
    assert [e.type for e in events] == ["route_deviation", "destination_moving_away"]  # dans cet ordre
    assert count > 60  # la voiture a continué bien après : pas de republication
    dev, away = events
    assert 300 < dev.distance_m < 330  # publié dès le franchissement du seuil
    assert away.consecutive_positions == 5 and away.delta_m >= 50
    assert away.distance_to_destination_m > dev.distance_to_destination_m  # elle s'est encore éloignée
    assert dev.at < away.at


def test_deviated_trip_events_pass_through_the_real_event_bus(routes):
    normal, deviation = routes
    bus = EventBus()
    got: list[str] = []

    async def collect(e: Event) -> None:
        got.append(e.type)

    bus.subscribe(Event, collect)
    run_replay(normal, normal, switch_to=deviation, bus=bus)
    assert got == ["route_deviation", "destination_moving_away"]


def test_stopped_car_on_the_real_route_triggers_prolonged_stop(routes):
    normal, _ = routes
    m = RideMonitor(RIDE, normal.points, normal.points[-1], rec := Recorder())
    here = normal.points[40]
    drive = [sample(p, 1.5 * i, 10.0) for i, p in enumerate(normal.points[:40])]
    wait = [sample(here, 60 + 10 * i, 0.0) for i in range(25)]  # 4 minutes arrêtée sur la route
    feed(m, drive + wait)
    assert rec.types() == ["prolonged_stop"]  # ni écart (elle est sur la route) ni éloignement
    # l'intervalle entre le dernier point en mouvement et le premier point arrêté compte aussi comme arrêté
    assert 180 <= rec.events[0].stopped_for_s < 190
