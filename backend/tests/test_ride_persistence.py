"""Persistance des courses (A, étape 2) : une course survit à un redémarrage du backend.

Lancer depuis backend/ :  python -m pytest tests/test_ride_persistence.py
« Redémarrer » = construire un nouveau RideRegistry sur le MÊME Store, comme un nouveau processus sur la même base.
"""

from __future__ import annotations

import logging
import os

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.core.pg_store import PostgresStore
from app.core.ride import DuplicateRide, RideRegistry
from app.core.rooms import RoomManager
from app.core.store import MemoryStore, NullStore, RideRecord
from app.main import create_app
from app.protocol import Place, RideState
from test_supervisor import async_test

DEST = Place(lat=36.85, lon=10.22)
PICKUP = Place(lat=36.8065, lon=10.1815, label="Gare")
ROUTE = [(36.8065, 10.1815), (36.82, 10.2), (36.85, 10.22)]
ALT = [[(36.8065, 10.1815), (36.83, 10.19), (36.85, 10.22)]]


def make(store) -> RideRegistry:
    return RideRegistry(RoomManager(), store=store)


def create(rides: RideRegistry, ride_id: str = "r1"):
    return rides.create(
        ride_id, passenger_id="p1", destination=DEST, price_millimes=9000, planned_route=ROUTE, pickup=PICKUP,
        alternative_routes=ALT, distance_km=6.2, duration_min=14.5,
    )


async def advance(rides: RideRegistry, ride_id: str = "r1") -> None:
    await rides.transition(ride_id, RideState.DRIVER_ASSIGNED, driver_id="d1", reason="platform_assigned")
    await rides.transition(ride_id, RideState.DRIVER_EN_ROUTE)


def test_a_created_ride_is_written_to_the_store():
    store = MemoryStore()
    create(make(store))
    rec = store.rides["r1"]
    assert (rec.state, rec.passenger_id, rec.price_millimes) == ("requested", "p1", 9000)
    assert rec.pickup == {"lat": 36.8065, "lon": 10.1815, "label": "Gare"}
    assert rec.planned_route == [[36.8065, 10.1815], [36.82, 10.2], [36.85, 10.22]]


@async_test
async def test_every_transition_updates_the_ride_and_appends_to_the_history():
    store = MemoryStore()
    rides = make(store)
    create(rides)
    await advance(rides)
    assert store.rides["r1"].state == "driver_en_route" and store.rides["r1"].driver_id == "d1"
    assert [(e.state, e.reason) for e in store.events] == [("driver_assigned", "platform_assigned"), ("driver_en_route", None)]


@async_test
async def test_a_refused_transition_writes_nothing():
    store = MemoryStore()
    rides = make(store)
    create(rides)
    before = list(store.events)
    with pytest.raises(Exception):
        await rides.transition("r1", RideState.IN_PROGRESS)  # interdit depuis requested
    assert store.events == before and store.rides["r1"].state == "requested"


@async_test
async def test_after_a_restart_the_ride_is_back_with_state_driver_route_and_alternatives():
    store = MemoryStore()
    first = make(store)
    create(first)
    await advance(first)

    reborn = make(store)
    assert reborn.restore() == 1
    ride = reborn.get("r1")
    assert ride.state is RideState.DRIVER_EN_ROUTE and ride.driver_id == "d1"
    assert ride.destination == DEST and ride.pickup == PICKUP
    assert ride.planned_route == ROUTE and ride.alternative_routes == ALT
    assert (ride.distance_km, ride.duration_min, ride.price_millimes) == (6.2, 14.5, 9000)
    assert isinstance(ride.planned_route[0], tuple)  # (lat, lon), comme avant le redémarrage


@async_test
async def test_a_restored_ride_keeps_following_the_state_machine():
    store = MemoryStore()
    first = make(store)
    create(first)
    await advance(first)
    reborn = make(store)
    reborn.restore()
    await reborn.transition("r1", RideState.DRIVER_ARRIVED)  # la suite normale
    with pytest.raises(Exception):
        await reborn.transition("r1", RideState.ARRIVED)  # toujours interdit : les règles sont intactes
    assert store.rides["r1"].state == "driver_arrived"


@async_test
async def test_restore_never_overwrites_a_ride_already_in_memory_and_is_repeatable():
    store = MemoryStore()
    first = make(store)
    create(first)
    await advance(first)
    assert first.restore() == 0  # déjà là : rien n'est écrasé
    assert first.get("r1").state is RideState.DRIVER_EN_ROUTE
    reborn = make(store)
    assert reborn.restore() == 1 and reborn.restore() == 0


def test_a_restored_ride_cannot_be_created_again():
    store = MemoryStore()
    create(make(store))
    reborn = make(store)
    reborn.restore()
    with pytest.raises(DuplicateRide):
        create(reborn)


@async_test
async def test_a_reset_is_persisted_as_requested():
    store = MemoryStore()
    rides = make(store)
    create(rides)
    await advance(rides)
    await rides.reset("r1", reason="demo_reset")
    assert store.rides["r1"].state == "requested" and store.rides["r1"].driver_id is None
    assert store.events[-1].reason == "demo_reset"


def test_terminal_rides_are_restored_too_for_history():
    store = MemoryStore()
    store.save_ride(RideRecord("r9", "p", "arrived", "d1", {"lat": 1, "lon": 1}, None, 5000, [], [], None, None))
    rides = make(store)
    assert rides.restore() == 1 and rides.get("r9").state is RideState.ARRIVED


def test_an_unreadable_row_is_skipped_and_the_others_are_restored(caplog):
    store = MemoryStore()
    store.save_ride(RideRecord("bad", "p", "etat_inconnu", None, {"lat": 1, "lon": 1}, None, 1, [], [], None, None))
    store.save_ride(RideRecord("bad2", "p", "requested", None, {"lat": 999, "lon": 1}, None, 1, [], [], None, None))
    store.save_ride(RideRecord("ok", "p", "requested", None, {"lat": 1, "lon": 1}, None, 1, [], [], None, None))
    rides = make(store)
    with caplog.at_level(logging.ERROR):
        assert rides.restore() == 1
    assert rides.has("ok") and not rides.has("bad") and not rides.has("bad2")


def test_a_store_that_fails_on_load_does_not_block_startup(caplog):
    class Broken(NullStore):
        def load_rides(self):
            raise RuntimeError("base coupée")

    rides = make(Broken())
    with caplog.at_level(logging.ERROR):
        assert rides.restore() == 0
    assert "restauration des courses impossible" in caplog.text


@async_test
async def test_a_store_that_fails_on_write_never_breaks_the_ride_lifecycle(caplog):
    class Broken(NullStore):
        def save_ride(self, ride):
            raise RuntimeError("base coupée")

        def append_ride_event(self, event):
            raise RuntimeError("base coupée")

    rides = make(Broken())
    with caplog.at_level(logging.ERROR):
        create(rides)
        await advance(rides)
    assert rides.get("r1").state is RideState.DRIVER_EN_ROUTE  # la course vit, seule la persistance est perdue
    assert "persistance de la course en échec" in caplog.text


def test_create_app_restores_rides_and_a_client_rejoins_with_the_restored_state():
    store = MemoryStore()
    store.save_ride(
        RideRecord("live1", "p", "in_progress", "d1", {"lat": 36.85, "lon": 10.22}, None, 9000, [], [], None, None)
    )
    with TestClient(create_app(store=store)) as client:
        assert client.app.state.rides.get("live1").state is RideState.IN_PROGRESS
        with client.websocket_connect("/ws") as ws:
            ws.send_json({"type": "join", "protocol_version": 1, "course_id": "live1", "role": "passenger", "user_id": "u"})
            joined = ws.receive_json()
            assert joined["type"] == "joined" and joined["state"] == "in_progress"


def test_create_app_without_a_store_touches_no_database(monkeypatch):
    monkeypatch.setenv("RAFIK_DATABASE_URL", "postgresql://x:y@127.0.0.1:1/jamais")  # ne doit PAS être lu par create_app
    with TestClient(create_app()) as client:
        assert client.app.state.store is None


# --------------------------------------------------------------------------- #
# Avec le vrai PostgreSQL (ignoré sans RAFIK_TEST_DATABASE_URL)
# --------------------------------------------------------------------------- #

TEST_URL = os.environ.get("RAFIK_TEST_DATABASE_URL", "").strip()


@pytest.fixture
def pg_url():
    if not TEST_URL:
        pytest.skip("RAFIK_TEST_DATABASE_URL non défini : test PostgreSQL ignoré")
    if "test" not in psycopg.conninfo.conninfo_to_dict(TEST_URL).get("dbname", "").lower():
        pytest.fail("RAFIK_TEST_DATABASE_URL doit viser une base dont le nom contient « test »")
    with psycopg.connect(TEST_URL, autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS rafik CASCADE")
    return TEST_URL


@async_test
async def test_a_ride_survives_a_real_restart_on_postgres(pg_url):
    first_store = PostgresStore(pg_url)
    first = make(first_store)
    create(first)
    await advance(first)
    assert first_store.flush()
    first_store.close()  # « le backend s'arrête »

    second_store = PostgresStore(pg_url)  # « le backend redémarre sur la même base »
    try:
        reborn = make(second_store)
        assert reborn.restore() == 1
        ride = reborn.get("r1")
        assert ride.state is RideState.DRIVER_EN_ROUTE and ride.driver_id == "d1"
        assert ride.pickup == PICKUP and ride.planned_route == ROUTE and ride.alternative_routes == ALT
    finally:
        second_store.close()
    with psycopg.connect(pg_url) as conn:
        history = conn.execute("SELECT state FROM rafik.ride_events WHERE ride_id = 'r1' ORDER BY id").fetchall()
    assert [h[0] for h in history] == ["driver_assigned", "driver_en_route"]
