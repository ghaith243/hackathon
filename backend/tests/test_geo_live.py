"""Géo « vrai GPS » (A-12) : projection UTM, filtre GPS, itinéraires alternatifs, confirmation d'écart, approche 200 m puis 50 m.

Lancer depuis backend/ :  python -m pytest tests/test_geo_live.py
Aucun réseau, aucune attente : le temps est celui des horodatages des positions.
"""

from __future__ import annotations

import asyncio
import math
from datetime import datetime, timedelta, timezone

import pytest

from app.core.events import DriverApproachingEvent, Event, RouteDeviationEvent
from app.geo.approach import ApproachConfig, ApproachError, ApproachMonitor
from app.geo.filtering import FilterError, GpsFilter, GpsFilterConfig, Verdict
from app.geo.monitor import MonitorConfig, MonitorError, RideMonitor
from app.geo.projection import LocalProjection, UtmProjection, make_projection, utm_available
from app.geo.replay import GpsSample, haversine_m

T0 = datetime(2026, 12, 13, 9, 0, 0, tzinfo=timezone.utc)
M_LAT = 111_194.9
M_LON = M_LAT * math.cos(math.radians(36.8))


def east(x_m: float, y_m: float = 0.0) -> tuple[float, float]:
    return (36.8 + y_m / M_LAT, 10.18 + x_m / M_LON)


def at(t: float) -> datetime:
    return T0 + timedelta(seconds=t)


# --------------------------------------------------------------------------- projection


@pytest.mark.skipif(not utm_available(), reason="pyproj absent")
def test_utm_is_used_when_pyproj_is_installed():
    assert isinstance(make_projection(36.8, 10.18), UtmProjection)


@pytest.mark.skipif(not utm_available(), reason="pyproj absent")
def test_utm_and_local_projection_agree_within_half_a_percent_on_a_city_distance():
    utm, local = UtmProjection(36.8, 10.18), LocalProjection(36.8, 10.18)
    a, b = east(0), east(3000, 2000)
    d_utm = math.dist(utm.to_xy(*a), utm.to_xy(*b))
    d_local = math.dist(local.to_xy(*a), local.to_xy(*b))
    assert d_utm == pytest.approx(d_local, rel=0.005)
    assert d_utm == pytest.approx(haversine_m(a, b), rel=0.005)


@pytest.mark.skipif(not utm_available(), reason="pyproj absent")
def test_utm_origin_is_the_zero_of_the_plane():
    assert UtmProjection(36.8, 10.18).to_xy(36.8, 10.18) == pytest.approx((0.0, 0.0), abs=1e-6)


def test_local_projection_axes_point_east_and_north():
    x, y = LocalProjection(36.8, 10.18).to_xy(36.8, 10.19)
    assert x > 0 and y == pytest.approx(0.0, abs=1e-9)
    x, y = LocalProjection(36.8, 10.18).to_xy(36.81, 10.18)
    assert y > 0 and x == pytest.approx(0.0, abs=1e-9)


# --------------------------------------------------------------------------- filtre GPS


def test_filter_config_rejects_bad_values():
    for bad in ({"max_accuracy_m": 0}, {"max_accuracy_m": float("nan")}, {"max_speed_mps": -1}, {"confirm_positions": 1}, {"confirm_positions": True}):
        with pytest.raises(FilterError):
            GpsFilterConfig(**bad)


def test_filter_accepts_a_normal_drive():
    f = GpsFilter()
    assert [f.accept(*east(10 * i), at(i)) for i in range(5)] == [Verdict.ACCEPTED] * 5


def test_filter_ignores_a_point_with_poor_accuracy():
    f = GpsFilter(GpsFilterConfig(max_accuracy_m=30))
    assert f.accept(*east(0), at(0), accuracy_m=10) is Verdict.ACCEPTED
    assert f.accept(*east(10), at(1), accuracy_m=31) is Verdict.IMPRECISE
    assert f.accept(*east(10), at(1), accuracy_m=30) is Verdict.ACCEPTED  # la limite est incluse


def test_filter_ignores_out_of_order_and_duplicate_timestamps():
    f = GpsFilter()
    f.accept(*east(0), at(5))
    assert f.accept(*east(10), at(5)) is Verdict.OUT_OF_ORDER
    assert f.accept(*east(10), at(4)) is Verdict.OUT_OF_ORDER


def test_filter_discards_an_isolated_jump_and_keeps_following_the_car():
    f = GpsFilter()
    f.accept(*east(0), at(0))
    assert f.accept(*east(5000), at(1)) is Verdict.JUMP  # 5 km en 1 s : impossible
    assert f.accept(*east(10), at(2)) is Verdict.ACCEPTED  # le point suivant est cohérent avec l'ancre
    assert f.accept(*east(20), at(3)) is Verdict.ACCEPTED


def test_filter_accepts_a_real_relocation_after_enough_consistent_points():
    f = GpsFilter(GpsFilterConfig(confirm_positions=3))
    f.accept(*east(0), at(0))
    # trou de réseau puis la voiture réapparaît 3 km plus loin et continue de rouler
    assert f.accept(*east(3000), at(1)) is Verdict.JUMP
    assert f.accept(*east(3010), at(2)) is Verdict.JUMP
    assert f.accept(*east(3020), at(3)) is Verdict.ACCEPTED
    assert f.accept(*east(3030), at(4)) is Verdict.ACCEPTED


def test_two_different_jumps_do_not_confirm_each_other():
    f = GpsFilter(GpsFilterConfig(confirm_positions=2))
    f.accept(*east(0), at(0))
    assert f.accept(*east(5000), at(1)) is Verdict.JUMP
    assert f.accept(*east(-5000), at(2)) is Verdict.JUMP  # incohérent avec le saut précédent : on repart d'un seul point


def test_filter_reset_forgets_the_anchor():
    f = GpsFilter()
    f.accept(*east(0), at(0))
    f.reset()
    assert f.accept(*east(9000), at(1)) is Verdict.ACCEPTED


# --------------------------------------------------------------------------- alternatives et confirmation


class Rec:
    def __init__(self) -> None:
        self.events: list[Event] = []

    async def __call__(self, e: Event) -> None:
        self.events.append(e)


MAIN = [east(0), east(2000)]
ALT = [east(0, 800), east(2000, 800)]  # parallèle à 800 m au nord


def sample_at(pos, t, speed=10.0) -> GpsSample:
    return GpsSample(ride_id="r1", lat=pos[0], lon=pos[1], speed_mps=speed, heading_deg=None, ts=at(t))


def run(coro):
    return asyncio.run(coro)


def test_position_on_an_alternative_is_not_a_deviation():
    async def go():
        rec = Rec()
        m = RideMonitor("r1", MAIN, east(2000), rec, alternatives=[ALT])
        for i in range(6):
            await m.ingest(sample_at(east(100 * i, 800), i))
        return rec.events

    assert run(go()) == []


def test_same_position_is_a_deviation_without_the_alternative():
    async def go():
        rec = Rec()
        m = RideMonitor("r1", MAIN, east(2000), rec)
        await m.ingest(sample_at(east(100, 800), 0))
        return rec.events

    assert [e.type for e in run(go())] == ["route_deviation"]


def test_position_far_from_every_route_is_still_a_deviation():
    async def go():
        rec = Rec()
        m = RideMonitor("r1", MAIN, east(2000), rec, alternatives=[ALT])
        await m.ingest(sample_at(east(100, -900), 0))  # au sud : loin de l'itinéraire ET de l'alternative
        return rec.events

    assert [e.type for e in run(go())] == ["route_deviation"]


def test_degenerate_alternative_is_ignored():
    async def go():
        rec = Rec()
        m = RideMonitor("r1", MAIN, east(2000), rec, alternatives=[[east(0, 800)]])
        await m.ingest(sample_at(east(100, 800), 0))
        return rec.events

    assert [e.type for e in run(go())] == ["route_deviation"]


def test_deviation_needs_the_configured_number_of_consecutive_positions():
    async def go():
        rec = Rec()
        m = RideMonitor("r1", MAIN, east(2000), rec, MonitorConfig(deviation_confirm_positions=3))
        await m.ingest(sample_at(east(100, 500), 0))
        await m.ingest(sample_at(east(200, 500), 1))
        before = list(rec.events)
        await m.ingest(sample_at(east(300, 500), 2))
        return before, rec.events

    before, after = run(go())
    assert before == [] and [e.type for e in after] == ["route_deviation"]


def test_a_single_good_position_resets_the_confirmation_streak():
    async def go():
        rec = Rec()
        m = RideMonitor("r1", MAIN, east(2000), rec, MonitorConfig(deviation_confirm_positions=3))
        for t, y in ((0, 500), (1, 500), (2, 0), (3, 500), (4, 500)):
            await m.ingest(sample_at(east(100 * t, y), t))
        return rec.events

    assert run(go()) == []


@pytest.mark.parametrize("bad", [0, -1, True, 1.5])
def test_monitor_config_rejects_a_bad_confirmation_count(bad):
    with pytest.raises(MonitorError):
        MonitorConfig(deviation_confirm_positions=bad)


def test_deviation_event_publishes_once_per_episode_with_confirmation():
    async def go():
        rec = Rec()
        m = RideMonitor("r1", MAIN, east(2000), rec, MonitorConfig(deviation_confirm_positions=2))
        for t in range(6):
            await m.ingest(sample_at(east(100 * t, 600), t))
        return [e for e in rec.events if isinstance(e, RouteDeviationEvent)]

    assert len(run(go())) == 1


# --------------------------------------------------------------------------- approche 200 m puis 50 m

PICKUP = (36.8, 10.18)


def near(distance_m: float) -> tuple[float, float]:
    return (36.8 + distance_m / M_LAT, 10.18)


def test_approach_config_validates_the_early_threshold():
    with pytest.raises(ApproachError):
        ApproachConfig(trigger_m=50, early_trigger_m=50)
    with pytest.raises(ApproachError):
        ApproachConfig(trigger_m=50, early_trigger_m=float("inf"))
    assert ApproachConfig(trigger_m=50, early_trigger_m=200).early_rearm_m == 230
    assert ApproachConfig().early_rearm_m is None


def test_approach_publishes_at_200_then_50_with_the_threshold():
    async def go():
        rec = Rec()
        m = ApproachMonitor("r1", PICKUP, rec, ApproachConfig(early_trigger_m=200))
        results = [await m.ingest(*near(d)) for d in (500, 250, 190, 150, 60, 45, 20)]
        return results, rec.events

    results, events = run(go())
    assert results == [False, False, True, False, False, True, False]
    assert [e.threshold_m for e in events] == [200, 50]
    assert all(isinstance(e, DriverApproachingEvent) for e in events)
    assert events[0].distance_m == pytest.approx(190, abs=1) and events[1].distance_m == pytest.approx(45, abs=1)


def test_approach_first_position_already_under_50_m_publishes_only_the_close_threshold():
    async def go():
        rec = Rec()
        m = ApproachMonitor("r1", PICKUP, rec, ApproachConfig(early_trigger_m=200))
        await m.ingest(*near(30))
        await m.ingest(*near(20))
        return rec.events

    events = run(go())
    assert [e.threshold_m for e in events] == [50]


def test_approach_without_early_threshold_behaves_as_before():
    async def go():
        rec = Rec()
        m = ApproachMonitor("r1", PICKUP, rec)
        for d in (300, 150, 40):
            await m.ingest(*near(d))
        return rec.events

    assert [e.threshold_m for e in run(go())] == [50]


def test_approach_early_threshold_rearms_beyond_threshold_plus_margin():
    async def go():
        rec = Rec()
        m = ApproachMonitor("r1", PICKUP, rec, ApproachConfig(early_trigger_m=200, rearm_margin_m=30))
        for d in (190, 215, 190):  # 215 < 230 : pas ré-armé
            await m.ingest(*near(d))
        first = len(rec.events)
        for d in (240, 190):  # 240 > 230 : ré-armé
            await m.ingest(*near(d))
        return first, len(rec.events)

    assert run(go()) == (1, 2)
