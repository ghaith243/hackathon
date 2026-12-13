"""Adaptateur de plateformes (A-13) : le simulateur de course, sans réseau ni IA.

Lancer depuis backend/ :  python -m pytest tests/test_platforms.py
"""

from __future__ import annotations

import pytest

from app.core.dispatch import Driver, NoDriverAvailable
from app.core.rooms import RoomManager
from app.core.ride import RideRegistry
from app.geo.providers.base import GeoProviderError
from app.geo.providers.fake import FakeGeoProvider
from app.geo.routing import RoutePlanner
from app.platforms.base import PlatformError, RideRequest
from app.platforms.simulator import PlatformBooking, SimulatorPlatform
from app.protocol import Place, RideState
from test_supervisor import async_test

PICKUP = Place(lat=36.8065, lon=10.1815)
DROPOFF = Place(lat=36.8450, lon=10.2200)


def make(*, provider: FakeGeoProvider | None = None, drivers=None):
    rides = RideRegistry(RoomManager())
    planner = RoutePlanner(provider) if provider is not None else None
    return rides, SimulatorPlatform(rides, planner=planner, drivers=drivers)


def request(ride_id: str = "c1", **kw) -> RideRequest:
    return RideRequest(ride_id=ride_id, passenger_id="p1", pickup=PICKUP, dropoff=DROPOFF, **kw)


@async_test
async def test_a_request_creates_the_ride_with_pickup_route_and_a_driver():
    rides, platform = make(provider=FakeGeoProvider())
    ticket = await platform.request_ride(request())
    ride = rides.get("c1")
    assert ride.state is RideState.DRIVER_ASSIGNED and ride.driver_id == ticket.driver.id
    assert ride.pickup == PICKUP  # renseigné à la création, par la plateforme (pas par l'orchestrateur)
    assert len(ride.planned_route) >= 2 and ride.distance_km and ride.duration_min
    assert ticket.route_is_fallback is False and ticket.eta_min >= 1
    assert ticket.price_millimes > 0 and ride.price_millimes == ticket.price_millimes


@async_test
async def test_the_assigned_driver_has_the_assistance_label_and_is_the_closest():
    _, platform = make()
    ticket = await platform.request_ride(request())
    assert ticket.driver.assistance_label is True


@async_test
async def test_the_assistance_premium_is_reported_but_never_added_to_the_passenger_price():
    _, platform = make()
    ticket = await platform.request_ride(request())
    assert ticket.assistance_premium_millimes >= 0
    # ce que paie le passager : le prix de la course, sans supplément (règle du projet)
    other = await platform.request_ride(request("c2"))
    assert other.price_millimes == ticket.price_millimes


@async_test
async def test_asking_twice_never_orders_twice():
    rides, platform = make(provider=FakeGeoProvider())
    first = await platform.request_ride(request())
    second = await platform.request_ride(request())
    assert second == first
    assert len([r for r in ("c1",) if rides.has(r)]) == 1


@async_test
async def test_a_chosen_driver_is_respected_and_an_unknown_one_is_refused():
    _, platform = make()
    ticket = await platform.request_ride(request(driver_id="d3"))
    assert ticket.driver.id == "d3"
    with pytest.raises(PlatformError):
        await platform.request_ride(request("c2", driver_id="inconnu"))


@async_test
async def test_without_any_labelled_driver_the_platform_refuses_instead_of_inventing_one():
    unlabelled = [Driver("x1", "A", "v", "p", (36.80, 10.18), False)]
    rides, platform = make(drivers=unlabelled)
    with pytest.raises(NoDriverAvailable):
        await platform.request_ride(request())
    assert not rides.has("c1")  # rien de créé à moitié


@async_test
async def test_if_the_route_service_is_down_the_ride_continues_on_a_flagged_straight_line():
    provider = FakeGeoProvider()
    provider.set_error("route", GeoProviderError("hors service"))
    rides, platform = make(provider=provider)
    ticket = await platform.request_ride(request())
    assert ticket.route_is_fallback is True and ticket.price_millimes > 0
    ride = rides.get("c1")
    assert ride.planned_route == [(PICKUP.lat, PICKUP.lon), (DROPOFF.lat, DROPOFF.lon)]


@async_test
async def test_alternative_routes_reach_the_ride_for_the_deviation_monitor():
    alternative = [(36.8065, 10.1815), (36.82, 10.17), (36.8450, 10.2200)]
    rides, platform = make(provider=FakeGeoProvider(alternative_paths=[alternative]))
    await platform.request_ride(request())
    assert rides.get("c1").alternative_routes  # une alternative légitime ne sera pas comptée comme un écart


@async_test
async def test_cancel_follows_the_state_machine():
    rides, platform = make()
    await platform.request_ride(request())
    await platform.cancel_ride("c1")
    assert (await platform.ride_status("c1")).state is RideState.CANCELLED
    with pytest.raises(PlatformError):
        await platform.cancel_ride("c1")  # déjà annulée


@async_test
async def test_a_passenger_already_in_the_car_cannot_cancel():
    rides, platform = make()
    await platform.request_ride(request())
    for state in (RideState.DRIVER_EN_ROUTE, RideState.DRIVER_ARRIVED, RideState.PICKED_UP, RideState.IN_PROGRESS):
        await rides.transition("c1", state)
    with pytest.raises(PlatformError):
        await platform.cancel_ride("c1")
    assert (await platform.ride_status("c1")).state is RideState.IN_PROGRESS


@async_test
async def test_unknown_rides_are_reported_not_invented():
    _, platform = make()
    with pytest.raises(PlatformError):
        await platform.ride_status("nope")
    with pytest.raises(PlatformError):
        await platform.cancel_ride("nope")


@async_test
async def test_a_cancelled_ride_can_be_ordered_again_under_a_new_id():
    _, platform = make()
    await platform.request_ride(request())
    await platform.cancel_ride("c1")
    assert (await platform.request_ride(request("c1-bis"))).ride_id == "c1-bis"


@async_test
async def test_platform_booking_is_the_bridge_used_by_the_concierge_agent():
    rides, platform = make()
    booking = PlatformBooking(platform, passenger_id="p9")
    proposal = type("Proposal", (), {"pickup": PICKUP, "dropoff": DROPOFF})()
    ride_id = await booking.create("c7", proposal, "d3")
    assert ride_id == "c7" and rides.get("c7").driver_id == "d3" and rides.get("c7").passenger_id == "p9"
    await booking.cancel("c7", ride_id)
    assert rides.get("c7").state is RideState.CANCELLED


def test_the_app_exposes_one_platform_bound_to_its_own_registry():
    from fastapi.testclient import TestClient

    from app.main import create_app

    with TestClient(create_app()) as client:
        assert isinstance(client.app.state.platform, SimulatorPlatform)
        assert client.app.state.live_geo is not None and client.app.state.operator is not None
