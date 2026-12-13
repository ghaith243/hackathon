"""Persistance (A) : contrat de `Store` vérifié sur `MemoryStore` ET sur PostgreSQL.

Lancer depuis backend/ :  python -m pytest tests/test_store.py

Les tests PostgreSQL sont ignorés (skip) tant que RAFIK_TEST_DATABASE_URL n'est pas défini. Ils EFFACENT le schéma
`rafik` de cette base : par sécurité, le nom de la base doit contenir « test » (jamais la base de développement).
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from app.core.pg_store import MIGRATIONS, PostgresStore, StoreError, migrate, open_store
from app.core.store import (
    IncidentRecord,
    LinkRecord,
    MemoryStore,
    NullStore,
    RideEventRecord,
    RideRecord,
    ShareChangeRecord,
    ShareRecord,
    Store,
)

T0 = datetime(2026, 12, 13, 9, 0, 0, tzinfo=timezone.utc)
TEST_URL = os.environ.get("RAFIK_TEST_DATABASE_URL", "").strip()


def ride(ride_id: str = "r1", **kw) -> RideRecord:
    base = dict(
        ride_id=ride_id, passenger_id="p1", state="driver_assigned", driver_id="d1",
        destination={"lat": 36.85, "lon": 10.22}, pickup={"lat": 36.8065, "lon": 10.1815}, price_millimes=9000,
        planned_route=[[36.8065, 10.1815], [36.85, 10.22]], alternative_routes=[[[36.8, 10.2], [36.85, 10.22]]],
        distance_km=6.2, duration_min=14.5,
    )
    base.update(kw)
    return RideRecord(**base)


def incident(ride_id: str = "r1", **kw) -> IncidentRecord:
    base = dict(
        ride_id=ride_id, level="emergency", reason="choc", silent=False, mode="degraded",
        position={"lat": 36.81, "lon": 10.19}, status="open", opened_at=T0, updated_at=T0,
    )
    base.update(kw)
    return IncidentRecord(**base)


def _guarded_url() -> str:
    name = psycopg.conninfo.conninfo_to_dict(TEST_URL).get("dbname", "")
    if "test" not in name.lower():
        pytest.fail(f"RAFIK_TEST_DATABASE_URL doit viser une base dont le nom contient « test » (reçu : {name!r})")
    return TEST_URL


@pytest.fixture
def pg_store():
    if not TEST_URL:
        pytest.skip("RAFIK_TEST_DATABASE_URL non défini : tests PostgreSQL ignorés")
    url = _guarded_url()
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS rafik CASCADE")
    store = PostgresStore(url, retry_delay_s=0.01)
    yield store
    store.close()


@pytest.fixture(params=["memory", "postgres"])
def store(request) -> Store:
    if request.param == "memory":
        return MemoryStore()
    return request.getfixturevalue("pg_store")


# --------------------------------------------------------------------------- #
# Contrat commun
# --------------------------------------------------------------------------- #


def test_a_ride_round_trips_with_all_its_fields(store):
    store.save_ride(ride())
    assert store.flush()
    assert store.load_rides() == [ride()]


def test_saving_a_ride_again_updates_it_without_duplicating(store):
    store.save_ride(ride())
    store.save_ride(ride(state="in_progress", price_millimes=9500))
    assert store.flush()
    (loaded,) = store.load_rides()
    assert loaded.state == "in_progress" and loaded.price_millimes == 9500


def test_a_ride_without_pickup_or_distance_round_trips(store):
    store.save_ride(ride(pickup=None, distance_km=None, duration_min=None, driver_id=None, alternative_routes=[]))
    assert store.flush()
    (loaded,) = store.load_rides()
    assert loaded.pickup is None and loaded.distance_km is None and loaded.driver_id is None


def test_an_incident_round_trips_and_is_updated_in_place(store):
    store.save_incident(incident())
    store.save_incident(incident(level="alert", updated_at=T0 + timedelta(seconds=30), notes=["rappelé"]))
    assert store.flush()
    (loaded,) = store.load_incidents()
    assert (loaded.level, loaded.notes, loaded.updated_at) == ("alert", ["rappelé"], T0 + timedelta(seconds=30))


def test_open_only_returns_open_incidents_in_order(store):
    closed = incident("r1", status="closed", closed_by="operator", closed_at=T0 + timedelta(minutes=5))
    store.save_incident(closed)
    store.save_incident(incident("r2", opened_at=T0 + timedelta(minutes=1), updated_at=T0 + timedelta(minutes=1)))
    assert store.flush()
    assert [i.ride_id for i in store.load_incidents()] == ["r1", "r2"]
    assert [i.ride_id for i in store.load_incidents(open_only=True)] == ["r2"]


def test_a_new_incident_after_a_closed_one_is_a_separate_record(store):
    store.save_incident(incident(status="closed", closed_by="operator", closed_at=T0 + timedelta(minutes=1)))
    store.save_incident(incident(opened_at=T0 + timedelta(hours=1), updated_at=T0 + timedelta(hours=1)))
    assert store.flush()
    assert len(store.load_incidents()) == 2 and len(store.load_incidents(open_only=True)) == 1


def test_share_settings_round_trip_and_the_change_is_recorded(store):
    store.save_share(ShareRecord("r1", "alert_only", True, T0))
    store.save_share(
        ShareRecord("r1", "never", False, T0 + timedelta(seconds=5)),
        ShareChangeRecord("r1", "alert_only", "never", "passenger", T0 + timedelta(seconds=5)),
    )
    assert store.flush()
    (share,) = store.load_shares()
    assert (share.mode, share.share_position) == ("never", False)


def test_link_round_trip_keeps_hashes_only_and_a_revocation_updates_in_place(store):
    store.save_link(LinkRecord("l1", "alice", "proche-1", "Maman", "hash-token", T0))
    store.save_link(LinkRecord("l1", "alice", "proche-1", "Maman", "hash-token", T0, T0 + timedelta(minutes=2)))
    assert store.flush()
    (link,) = store.load_links()
    assert (link.link_id, link.passenger_id, link.contact_id, link.token_hash) == ("l1", "alice", "proche-1", "hash-token")
    assert link.contact_name == "Maman" and link.revoked_at == T0 + timedelta(minutes=2)


def test_old_closed_incidents_are_purged_but_open_ones_never(store):
    old = incident("r1", status="closed", closed_by="operator", closed_at=T0 - timedelta(days=40))
    recent = incident("r2", status="closed", closed_by="operator", closed_at=T0 - timedelta(days=2),
                      opened_at=T0 - timedelta(days=3), updated_at=T0 - timedelta(days=2))
    still_open = incident("r3", opened_at=T0 - timedelta(days=90), updated_at=T0 - timedelta(days=90))
    for item in (old, recent, still_open):
        store.save_incident(item)
    store.purge_closed_incidents(T0 - timedelta(days=30))
    assert store.flush()
    assert sorted(i.ride_id for i in store.load_incidents()) == ["r2", "r3"]  # un incident ouvert ne se purge jamais


def test_ride_events_are_accepted(store):
    store.append_ride_event(RideEventRecord("r1", "driver_assigned", "platform_assigned", "d1", T0))
    assert store.flush()


# --------------------------------------------------------------------------- #
# NullStore (aucune persistance configurée)
# --------------------------------------------------------------------------- #


def test_null_store_accepts_everything_and_remembers_nothing():
    s = NullStore()
    s.save_ride(ride())
    s.save_incident(incident())
    s.save_share(ShareRecord("r1", "never", True, T0))
    s.append_ride_event(RideEventRecord("r1", "x", None, None, T0))
    assert s.flush() and s.load_rides() == [] and s.load_incidents() == [] and s.load_shares() == []
    assert isinstance(s, Store)


def test_without_a_url_open_store_falls_back_to_no_persistence(monkeypatch, caplog):
    monkeypatch.delenv("RAFIK_DATABASE_URL", raising=False)
    with caplog.at_level(logging.WARNING):
        assert isinstance(open_store(), NullStore)
    assert "RAFIK_DATABASE_URL" in caplog.text


# --------------------------------------------------------------------------- #
# Base injoignable : ne bloque rien et ne divulgue jamais le mot de passe
# --------------------------------------------------------------------------- #

UNREACHABLE = "postgresql://rafik_user:SECRET-DE-TEST@127.0.0.1:1/rafik_test"


def test_an_unreachable_database_raises_a_store_error_without_the_password():
    with pytest.raises(StoreError) as err:
        migrate(UNREACHABLE)
    assert "SECRET-DE-TEST" not in str(err.value) and "SECRET-DE-TEST" not in repr(err.value)
    assert err.value.__cause__ is None  # `from None` : l'URL ne remonte pas par la cause non plus


def test_open_store_survives_an_unreachable_database_and_never_logs_the_password(caplog):
    with caplog.at_level(logging.DEBUG):
        assert isinstance(open_store(UNREACHABLE), NullStore)
    assert "PERSISTANCE DÉSACTIVÉE" in caplog.text
    assert "SECRET-DE-TEST" not in caplog.text


# --------------------------------------------------------------------------- #
# Spécifique PostgreSQL
# --------------------------------------------------------------------------- #


def test_migrations_are_numbered_without_gaps():
    assert [v for v, _ in MIGRATIONS] == list(range(1, len(MIGRATIONS) + 1))


def test_migrating_twice_is_harmless_and_keeps_the_data(pg_store):
    pg_store.save_ride(ride())
    assert pg_store.flush()
    assert migrate(TEST_URL) == len(MIGRATIONS)
    second = PostgresStore(TEST_URL)
    try:
        assert second.load_rides() == [ride()]  # un redémarrage retrouve la course
    finally:
        second.close()


def test_a_restart_finds_the_open_incident(pg_store):
    pg_store.save_incident(incident())
    assert pg_store.flush()
    reborn = PostgresStore(TEST_URL)
    try:
        (found,) = reborn.load_incidents(open_only=True)
        assert found.ride_id == "r1" and found.level == "emergency" and found.position == {"lat": 36.81, "lon": 10.19}
    finally:
        reborn.close()


def test_the_database_itself_refuses_two_open_incidents_for_one_ride(pg_store):
    pg_store.save_incident(incident())
    pg_store.save_incident(incident(opened_at=T0 + timedelta(minutes=1), updated_at=T0 + timedelta(minutes=1)))
    assert pg_store.flush()
    assert pg_store.dropped_writes == 1  # la 2e écriture viole l'index unique : abandonnée, journalisée, rien ne casse
    assert len(pg_store.load_incidents()) == 1


def test_a_failing_write_never_kills_the_writer(pg_store):
    pg_store.save_ride(ride(price_millimes=-1))  # viole CHECK (price_millimes >= 0)
    pg_store.save_ride(ride("r2"))
    assert pg_store.flush()
    assert pg_store.dropped_writes == 1
    assert [r.ride_id for r in pg_store.load_rides()] == ["r2"]


def test_a_full_queue_drops_new_writes_instead_of_blocking(pg_store):
    import threading

    gate, started = threading.Event(), threading.Event()
    small = PostgresStore(TEST_URL, queue_max=1, retry_delay_s=0.01)
    try:
        small._submit(lambda _c: (started.set(), gate.wait(5)))  # bloque le fil d'écriture
        assert started.wait(5)  # le fil a PRIS la tâche : la file est vide, sans cela le test dépend de l'ordonnancement
        small._submit(lambda _c: None)  # remplit la file (taille 1)
        small.save_ride(ride("r9"))  # file pleine : abandonnée, sans attendre
        assert small.dropped_writes == 1
    finally:
        gate.set()
        small.close()


def test_repr_never_shows_the_connection_string(pg_store):
    assert "postgresql" not in repr(pg_store) and "password" not in repr(pg_store).lower()
