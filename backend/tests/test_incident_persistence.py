"""Persistance des incidents opérateur et du partage (A, étapes 3 à 5) : la sûreté survit à un redémarrage.

Lancer depuis backend/ :  python -m pytest tests/test_incident_persistence.py
« Redémarrer » = nouveaux objets sur le MÊME Store. Les tests PostgreSQL sont ignorés sans RAFIK_TEST_DATABASE_URL.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.core.pg_store import PostgresStore
from app.core.sharing import ShareMode, ShareSettings, SharingPolicy
from app.core.store import IncidentRecord, MemoryStore, NullStore, ShareRecord
from app.main import create_app
from app.protocol import Place
from app.safety.config import SafetyConfigError, load_settings, parse_settings
from app.safety.operator import OperatorChannel
from test_supervisor import RIDE, Env, async_test, shock

T0 = datetime(2026, 12, 13, 9, 0, 0, tzinfo=timezone.utc)
POS = Place(lat=36.81, lon=10.19)


def notify(channel: OperatorChannel, ride: str = "r1", at: datetime = T0, **kw):
    args = dict(level="emergency", reason="choc", silent=False, mode="degraded", position=POS)
    args.update(kw)
    return channel.notify(ride, at=at, **args)


# --------------------------------------------------------------------------- #
# Canal opérateur : écriture
# --------------------------------------------------------------------------- #


def test_a_new_incident_is_written_immediately():
    store = MemoryStore()
    notify(OperatorChannel(store=store))
    (rec,) = store.load_incidents()
    assert (rec.ride_id, rec.level, rec.status, rec.mode) == ("r1", "emergency", "open", "degraded")
    assert rec.position == {"lat": 36.81, "lon": 10.19}


def test_a_graver_escalation_updates_the_same_stored_incident():
    store = MemoryStore()
    channel = OperatorChannel(store=store)
    notify(channel, level="alert", reason="écart", position=None)
    notify(channel, level="emergency", reason="choc", at=T0 + timedelta(seconds=40))
    (rec,) = store.load_incidents()  # toujours UN incident, pas deux
    assert (rec.level, rec.reason) == ("emergency", "choc") and rec.opened_at == T0
    assert rec.updated_at == T0 + timedelta(seconds=40)


def test_closing_is_written_with_who_and_why():
    store = MemoryStore()
    channel = OperatorChannel(store=store)
    notify(channel)
    channel.close("r1", by="op-7", note="passager rappelé")
    (rec,) = store.load_incidents()
    assert (rec.status, rec.closed_by, rec.notes) == ("closed", "op-7", ["passager rappelé"])
    assert rec.closed_at is not None


# --------------------------------------------------------------------------- #
# Canal opérateur : reprise après redémarrage (la règle de sûreté)
# --------------------------------------------------------------------------- #


def test_an_open_incident_is_still_open_after_a_restart_with_a_dated_note():
    store = MemoryStore()
    notify(OperatorChannel(store=store))
    reborn = OperatorChannel(store=store)
    (reopened,) = reborn.restore(at=T0 + timedelta(minutes=5))
    assert reopened.status == "open" and reopened.level == "emergency" and reopened.position == POS
    assert any("Repris après redémarrage" in n and "09:05:00" in n for n in reopened.notes)
    assert reborn.current("r1") is reopened  # visible tout de suite de l'opérateur
    assert any("Repris après redémarrage" in n for n in store.load_incidents()[0].notes)  # et tracé en base


def test_closed_incidents_come_back_as_history_but_are_not_reported_as_reopened():
    store = MemoryStore()
    channel = OperatorChannel(store=store)
    notify(channel, "r1")
    channel.close("r1")
    notify(channel, "r2", at=T0 + timedelta(minutes=1))
    reborn = OperatorChannel(store=store)
    assert [i.ride_id for i in reborn.restore()] == ["r2"]
    assert [(i.ride_id, i.status) for i in reborn.incidents()] == [("r1", "closed"), ("r2", "open")]
    assert reborn.current("r1") is None


def test_restoring_twice_never_duplicates_an_incident():
    store = MemoryStore()
    notify(OperatorChannel(store=store))
    reborn = OperatorChannel(store=store)
    reborn.restore()
    assert reborn.restore() == [] and len(reborn.incidents()) == 1


def test_a_new_alert_after_a_restart_updates_the_reopened_incident_instead_of_opening_a_second():
    store = MemoryStore()
    notify(OperatorChannel(store=store), level="alert")
    reborn = OperatorChannel(store=store)
    reborn.restore()
    notify(reborn, level="emergency", at=T0 + timedelta(minutes=2))
    assert len(reborn.incidents(open_only=True)) == 1 and len(store.load_incidents()) == 1


def test_an_operator_can_close_a_reopened_incident():
    store = MemoryStore()
    notify(OperatorChannel(store=store))
    reborn = OperatorChannel(store=store)
    reborn.restore()
    assert reborn.close("r1", by="operator") is not None
    assert store.load_incidents()[0].status == "closed"


def test_an_unreadable_incident_row_is_skipped_and_the_others_are_restored():
    store = MemoryStore()
    bad = IncidentRecord("bad", "alert", "x", False, "normal", {"lat": 999, "lon": 0}, "open", T0, T0)
    good = IncidentRecord("good", "alert", "x", False, "normal", None, "open", T0, T0)
    store.save_incident(bad)
    store.save_incident(good)
    reborn = OperatorChannel(store=store)
    assert [i.ride_id for i in reborn.restore()] == ["good"]


def test_a_store_that_cannot_be_read_does_not_block_startup(caplog):
    class Broken(NullStore):
        def load_incidents(self, *, open_only=False):
            raise RuntimeError("base coupée")

    with caplog.at_level(logging.ERROR):
        assert OperatorChannel(store=Broken()).restore() == []
    assert "restauration des incidents impossible" in caplog.text


def test_a_store_that_cannot_write_never_stops_the_operator_from_being_alerted(caplog):
    class Broken(NullStore):
        def save_incident(self, incident):
            raise RuntimeError("base coupée")

    channel = OperatorChannel(store=Broken())
    with caplog.at_level(logging.ERROR):
        incident = notify(channel)
        channel.close("r1")
    assert incident.status == "closed" and channel.incidents()  # l'incident existe et se clôt malgré la panne
    assert "persistance de l'incident en échec" in caplog.text


# --------------------------------------------------------------------------- #
# Conservation (purge)
# --------------------------------------------------------------------------- #


def test_old_closed_incidents_are_purged_but_an_old_open_one_never():
    store = MemoryStore()
    old_closed = IncidentRecord("a", "alert", "x", False, "normal", None, "closed", T0 - timedelta(days=90),
                                T0 - timedelta(days=90), "operator", T0 - timedelta(days=80))
    recent = IncidentRecord("b", "alert", "x", False, "normal", None, "closed", T0 - timedelta(days=5),
                            T0 - timedelta(days=5), "operator", T0 - timedelta(days=4))
    old_open = IncidentRecord("c", "alert", "x", False, "normal", None, "open", T0 - timedelta(days=90), T0 - timedelta(days=90))
    for rec in (old_closed, recent, old_open):
        store.save_incident(rec)
    channel = OperatorChannel(store=store)
    channel.restore()
    channel.purge_old(30, at=T0)
    assert sorted(i.ride_id for i in channel.incidents()) == ["b", "c"]
    assert sorted(r.ride_id for r in store.load_incidents()) == ["b", "c"]


def test_the_retention_setting_is_in_the_shipped_config_and_validated():
    assert load_settings().incident_retention_days == 30
    assert parse_settings({"operator": {"incident_retention_days": 7}}).incident_retention_days == 7
    for bad in (0, -1, 1.5, True, "30"):
        with pytest.raises(SafetyConfigError):
            parse_settings({"operator": {"incident_retention_days": bad}})
    with pytest.raises(SafetyConfigError):
        parse_settings({"operator": {"inconnu": 1}})


# --------------------------------------------------------------------------- #
# Partage : le choix du passager survit au redémarrage
# --------------------------------------------------------------------------- #


def test_a_share_choice_is_written_with_its_history_and_survives_a_restart():
    store = MemoryStore()
    policy = SharingPolicy(store=store)
    policy.set("r1", ShareSettings(mode=ShareMode.NEVER, share_position=False), by="passenger")
    assert store.shares["r1"].mode == "never" and store.share_changes[0].after_mode == "never"
    reborn = SharingPolicy(store=store)
    assert reborn.restore() == 1
    assert reborn.settings("r1") == ShareSettings(mode=ShareMode.NEVER, share_position=False)
    assert reborn.contact_can_receive_alerts("r1") is False  # la vie privée ne revient pas au défaut par accident


def test_an_unchanged_choice_is_not_written_twice():
    store = MemoryStore()
    policy = SharingPolicy(store=store)
    policy.set("r1", ShareSettings(mode=ShareMode.ALWAYS))
    policy.set("r1", ShareSettings(mode=ShareMode.ALWAYS))
    assert len(store.share_changes) == 1


def test_a_demo_reset_returns_to_the_default_and_that_survives_a_restart():
    store = MemoryStore()
    policy = SharingPolicy(store=store)
    policy.set("r1", ShareSettings(mode=ShareMode.NEVER))
    policy.forget("r1")
    reborn = SharingPolicy(store=store)
    reborn.restore()
    assert reborn.settings("r1") == reborn.default


def test_an_unreadable_share_row_is_ignored_and_a_broken_store_never_blocks(caplog):
    store = MemoryStore()
    store.save_share(ShareRecord("bad", "toujours", True, T0))
    store.save_share(ShareRecord("ok", "never", True, T0))
    policy = SharingPolicy(store=store)
    assert policy.restore() == 1 and policy.settings("ok").mode is ShareMode.NEVER

    class Broken(NullStore):
        def save_share(self, share, change=None):
            raise RuntimeError("base coupée")

        def load_shares(self):
            raise RuntimeError("base coupée")

    broken = SharingPolicy(store=Broken())
    with caplog.at_level(logging.ERROR):
        broken.set("r1", ShareSettings(mode=ShareMode.NEVER))
        assert broken.restore() == 0
    assert broken.settings("r1").mode is ShareMode.NEVER  # appliqué malgré la panne


# --------------------------------------------------------------------------- #
# De bout en bout : superviseur -> base -> redémarrage
# --------------------------------------------------------------------------- #


@async_test
async def test_a_real_escalation_is_stored_and_found_open_after_a_restart():
    store = MemoryStore()
    env = Env(sharing=SharingPolicy(store=store), operator=OperatorChannel(store=store))
    await env.emit(shock())
    assert [r.status for r in store.load_incidents()] == ["open"]

    reborn = OperatorChannel(store=store)
    (incident,) = reborn.restore()
    assert incident.ride_id == RIDE and incident.level == "emergency" and incident.mode == "degraded"


@async_test
async def test_closing_through_the_supervisor_is_stored_as_closed_by_the_operator():
    store = MemoryStore()
    operator = OperatorChannel(store=store)
    env = Env(sharing=SharingPolicy(store=store), operator=operator)
    await env.emit(shock())
    await env.sup.close_incident(RIDE, by="operator", note="traité")
    (rec,) = store.load_incidents()
    assert (rec.status, rec.closed_by) == ("closed", "operator") and rec.notes == ["traité"]


# --------------------------------------------------------------------------- #
# Application complète
# --------------------------------------------------------------------------- #


def _seed(store: MemoryStore) -> None:
    store.save_incident(IncidentRecord("live1", "emergency", "choc", False, "degraded", {"lat": 36.81, "lon": 10.19}, "open", T0, T0))
    store.save_share(ShareRecord("live2", "never", False, T0))


def test_the_app_restores_the_open_incident_the_sharing_and_lets_the_operator_close_it():
    store = MemoryStore()
    _seed(store)
    with TestClient(create_app(store=store)) as client:
        (listed,) = client.get("/operator/incidents", params={"open_only": True}).json()
        assert listed["ride_id"] == "live1" and listed["level"] == "emergency"
        assert any("Repris après redémarrage" in n for n in listed["notes"])
        # alert_only : le proche recevait grâce à l'incident ouvert, il continue de recevoir
        assert client.app.state.sharing.incident_open("live1") is True
        assert client.app.state.sharing.settings("live2").mode is ShareMode.NEVER
        assert client.post("/operator/incidents/live1/close").json()["status"] == "closed"
    assert store.load_incidents()[0].status == "closed" and store.load_incidents()[0].closed_by == "operator"


def test_the_app_purges_old_closed_incidents_at_startup():
    store = MemoryStore()
    now = datetime.now(timezone.utc)
    store.save_incident(IncidentRecord("old", "alert", "x", False, "normal", None, "closed", now - timedelta(days=90),
                                       now - timedelta(days=90), "operator", now - timedelta(days=80)))
    with TestClient(create_app(store=store)) as client:
        assert client.get("/operator/incidents").json() == []
    assert store.load_incidents() == []


def test_a_passenger_choice_made_over_the_websocket_is_stored():
    store = MemoryStore()
    with TestClient(create_app(store=store, safety=False)) as client:
        with client.websocket_connect("/ws") as ws:
            ws.send_json({"type": "join", "protocol_version": 1, "course_id": "w1", "role": "passenger", "user_id": "u"})
            assert ws.receive_json()["type"] == "joined"
            ws.send_json({"type": "share_settings", "mode": "never", "share_position": False})
            ws.send_json({"type": "nope"})
            while ws.receive_json()["type"] != "error":
                pass
    assert store.shares["w1"].mode == "never" and store.shares["w1"].share_position is False


# --------------------------------------------------------------------------- #
# Avec le vrai PostgreSQL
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
async def test_an_open_incident_and_a_share_choice_survive_a_real_postgres_restart(pg_url):
    first = PostgresStore(pg_url)
    operator, policy = OperatorChannel(store=first), SharingPolicy(store=first)
    notify(operator)
    policy.set("r1", ShareSettings(mode=ShareMode.NEVER, share_position=False))
    assert first.flush()
    first.close()  # « le backend s'arrête en pleine alerte »

    second = PostgresStore(pg_url)  # « il redémarre sur la même base »
    try:
        reborn, reborn_policy = OperatorChannel(store=second), SharingPolicy(store=second)
        (incident,) = reborn.restore()
        assert incident.ride_id == "r1" and incident.position == POS and incident.status == "open"
        assert reborn_policy.restore() == 1 and reborn_policy.settings("r1").mode is ShareMode.NEVER
        reborn.close("r1", by="operator")
        assert second.flush()
    finally:
        second.close()
    with psycopg.connect(pg_url) as conn:
        row = conn.execute("SELECT status, closed_by FROM rafik.incidents WHERE ride_id = 'r1'").fetchone()
        history = conn.execute("SELECT after_mode, changed_by FROM rafik.share_history").fetchall()
    assert row == ("closed", "operator") and history == [("never", "passenger")]
