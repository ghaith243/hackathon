"""Services de sûreté sans IA (A-13) : partage avec le proche, canal opérateur, accusés, clôture, config, garde.

Lancer depuis backend/ :  python -m pytest tests/test_safety_services.py
Les scénarios du superviseur réutilisent l'environnement de test_supervisor.py (minuteries pilotées, aucun réseau).
"""

from __future__ import annotations

import dataclasses
import json
from contextlib import ExitStack, contextmanager
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.core.escalation import Link
from app.core.sharing import ShareMode, ShareSettings, SharingPolicy
from app.main import create_app
from app.protocol import (
    ROLE_PERMISSIONS,
    ActionConfirmationRequest,
    EscalationAck,
    EscalationUpdate,
    ErrorMessage,
    Joined,
    LastMeterGuidance,
    Position,
    Role,
    ShareSettings as ShareSettingsMsg,
    VehiclePosition,
    parse_client_message,
    parse_server_message,
)
from app.safety.config import SafetyConfigError, SafetySettings, load_settings, parse_settings
from app.safety.guard import EmergencyGuard, normalize
from app.safety.operator import OperatorChannel
from test_supervisor import RIDE, TS, Env, async_test, breakdown, deviation, moving_away, settle, shock

# --------------------------------------------------------------------------- #
# Contrat A-01b
# --------------------------------------------------------------------------- #


def _j(obj: dict) -> str:
    return json.dumps(obj)



def test_share_settings_and_ack_are_validated_client_messages():
    msg = parse_client_message(_j({"type": "share_settings", "mode": "never", "share_position": False, "sender_role": "passenger"}))
    assert isinstance(msg, ShareSettingsMsg) and msg.mode == "never" and msg.share_position is False
    assert isinstance(parse_client_message(_j({"type": "escalation_ack", "sender_role": "driver"})), EscalationAck)
    with pytest.raises(Exception):
        parse_client_message(_j({"type": "share_settings", "mode": "toujours", "sender_role": "passenger"}))
    with pytest.raises(Exception):  # champ inconnu : le contrat est strict
        parse_client_message(_j({"type": "escalation_ack", "sender_role": "driver", "extra": 1}))


def test_only_the_right_roles_may_send_the_new_messages():
    assert ROLE_PERMISSIONS["share_settings"] == {Role.PASSENGER}  # ni le chauffeur ni le proche ne règlent le partage
    assert ROLE_PERMISSIONS["escalation_ack"] == {Role.DRIVER, Role.TRUSTED_CONTACT}


def test_new_server_messages_round_trip():
    update = {"type": "escalation_update", "level": "N2", "status": "open", "reason": "choc", "mode": "degraded", "ts": TS.isoformat()}
    assert isinstance(parse_server_message(_j(update)), EscalationUpdate)
    for bad in ({**update, "level": "N5"}, {**update, "mode": "turbo"}, {**update, "reason": "x" * 301}):
        with pytest.raises(Exception):
            parse_server_message(_j(bad))
    assert LastMeterGuidance and ActionConfirmationRequest  # exportés par le contrat


# --------------------------------------------------------------------------- #
# Politique de partage
# --------------------------------------------------------------------------- #

POS = VehiclePosition(lat=36.8, lon=10.18, ts=TS)


def test_default_is_alert_only_and_hides_everything_until_an_alert():
    policy = SharingPolicy()
    assert policy.settings(RIDE).mode is ShareMode.ALERT_ONLY
    assert policy.allows(RIDE, Role.TRUSTED_CONTACT, POS) is False
    policy.open_incident(RIDE)
    assert policy.allows(RIDE, Role.TRUSTED_CONTACT, POS) is True
    policy.close_incident(RIDE)
    assert policy.allows(RIDE, Role.TRUSTED_CONTACT, POS) is False


def test_the_policy_only_ever_filters_the_trusted_contact():
    policy = SharingPolicy(ShareSettings(mode=ShareMode.NEVER, share_position=False))
    assert policy.allows(RIDE, Role.PASSENGER, POS) and policy.allows(RIDE, Role.DRIVER, POS)


def test_never_blocks_the_contact_even_during_an_incident_but_not_connection_messages():
    policy = SharingPolicy(ShareSettings(mode=ShareMode.NEVER))
    policy.open_incident(RIDE)
    assert policy.allows(RIDE, Role.TRUSTED_CONTACT, POS) is False
    assert policy.contact_can_receive_alerts(RIDE) is False
    joined = Joined(course_id=RIDE, role=Role.TRUSTED_CONTACT, state="requested")
    assert policy.allows(RIDE, Role.TRUSTED_CONTACT, joined)  # l'accusé de connexion passe toujours
    assert policy.allows(RIDE, Role.TRUSTED_CONTACT, ErrorMessage(code="invalid_message", message="x"))


def test_share_position_false_removes_the_position_but_keeps_the_rest():
    policy = SharingPolicy(ShareSettings(mode=ShareMode.ALWAYS, share_position=False))
    assert policy.allows(RIDE, Role.TRUSTED_CONTACT, POS) is False
    assert policy.allows(RIDE, Role.TRUSTED_CONTACT, Position(lat=1, lon=1, ts=TS)) is False  # position brute aussi
    assert policy.allows(RIDE, Role.TRUSTED_CONTACT, ErrorMessage(code="invalid_message", message="x"))


def test_a_setting_change_is_recorded_in_the_history_without_any_position():
    policy = SharingPolicy()
    change = policy.set(RIDE, ShareSettings(mode=ShareMode.NEVER), by="passenger")
    assert change is not None and (change.before.mode, change.after.mode) == (ShareMode.ALERT_ONLY, ShareMode.NEVER)
    assert policy.set(RIDE, ShareSettings(mode=ShareMode.NEVER), by="passenger") is None  # inchangé : pas d'entrée
    assert [c.after.mode for c in policy.history(RIDE)] == [ShareMode.NEVER]


@async_test
async def test_a_failing_filter_never_leaks_to_the_contact_but_still_serves_the_others():
    env = Env()

    def broken(ride_id, role, message):
        raise RuntimeError("panne")

    env.rooms.set_outbound_filter(broken)
    await env.rooms.broadcast(RIDE, POS)
    assert env.of(Role.TRUSTED_CONTACT, "vehicle_position") == []
    assert len(env.of(Role.PASSENGER, "vehicle_position")) == 1 and len(env.of(Role.DRIVER, "vehicle_position")) == 1


@async_test
async def test_reconnecting_contact_does_not_get_the_remembered_position_when_sharing_is_closed():
    policy = SharingPolicy()
    env = Env(sharing=policy)
    await env.rooms.broadcast(RIDE, POS)  # mémorisée par la salle
    contact = env.rooms.resume_messages(RIDE, Role.TRUSTED_CONTACT)
    assert not any(isinstance(m, VehiclePosition) for m in contact)
    assert any(isinstance(m, VehiclePosition) for m in env.rooms.resume_messages(RIDE, Role.PASSENGER))


# --------------------------------------------------------------------------- #
# Superviseur : partage, opérateur, accusés, clôture
# --------------------------------------------------------------------------- #


@async_test
async def test_with_never_the_contact_gets_nothing_and_the_chain_goes_driver_then_operator():
    policy = SharingPolicy(ShareSettings(mode=ShareMode.NEVER))
    operator = OperatorChannel()
    env = Env(sharing=policy, operator=operator)
    await env.emit(shock())
    (run,) = env.sup.runs(RIDE)
    outcome = await run.result()
    assert env.types(Role.TRUSTED_CONTACT) == []  # ni alerte, ni mise à jour, ni trace
    assert outcome.notified == (Link.PASSENGER, Link.DRIVER, Link.OPERATOR)
    assert outcome.failed == (Link.TRUSTED_CONTACT,)
    assert operator.current(RIDE) is not None


@async_test
async def test_alert_only_opens_at_the_first_alert_and_the_contact_then_gets_it():
    policy = SharingPolicy()  # alert_only
    env = Env(sharing=policy, operator=OperatorChannel())
    assert policy.incident_open(RIDE) is False
    await env.emit(shock())
    assert policy.incident_open(RIDE) is True
    assert len(env.of(Role.TRUSTED_CONTACT, "trusted_alert")) == 1


@async_test
async def test_a_passenger_who_switches_to_never_during_an_incident_stops_the_contact_flow():
    policy = SharingPolicy()
    env = Env(sharing=policy, operator=OperatorChannel())
    await env.emit(shock())
    env.socks[Role.TRUSTED_CONTACT].sent.clear()
    policy.set(RIDE, ShareSettings(mode=ShareMode.NEVER))
    await env.rooms.broadcast(RIDE, POS)
    assert env.types(Role.TRUSTED_CONTACT) == []


@async_test
async def test_operator_receives_the_incident_with_level_reason_and_mode():
    operator = OperatorChannel()
    env = Env(operator=operator)
    await env.emit(shock())
    incident = operator.current(RIDE)
    assert incident is not None and incident.status == "open" and incident.level == "emergency"
    assert incident.mode == "degraded"  # aucun gardien branché : mode dégradé, minuteries seules
    assert "choc" in incident.reason
    data = incident.as_dict()
    assert data["ride_id"] == RIDE and data["closed_by"] is None


@async_test
async def test_one_open_incident_per_ride_a_graver_escalation_updates_it():
    operator = OperatorChannel()
    env = Env(operator=operator)
    await env.emit(deviation())
    await env.emit(moving_away())
    await env.emit(shock())
    assert len(operator.incidents()) == 1 and operator.incidents()[0].level == "emergency"


@async_test
async def test_the_operator_alone_closes_the_incident_and_notified_links_are_told():
    policy, operator = SharingPolicy(), OperatorChannel()
    env = Env(sharing=policy, operator=operator)
    await env.emit(shock())
    env.socks[Role.DRIVER].sent.clear()
    assert await env.sup.close_incident(RIDE, by="operator") is True
    closed = [m for m in env.of(Role.DRIVER, "escalation_update") if m["status"] == "closed"]
    assert len(closed) == 1
    assert operator.current(RIDE) is None and operator.incidents()[0].closed_by == "operator"
    assert policy.incident_open(RIDE) is False  # alert_only : le proche ne reçoit plus rien
    assert await env.sup.close_incident(RIDE) is False  # rien à clore la deuxième fois


@async_test
async def test_a_new_incident_after_closure_starts_a_fresh_escalation():
    operator = OperatorChannel()
    env = Env(operator=operator)
    await env.emit(shock())
    await env.sup.close_incident(RIDE)
    await env.emit(shock())
    assert operator.current(RIDE) is not None and len(operator.incidents()) == 2


@async_test
async def test_ack_without_an_escalation_closes_nothing():
    env = Env()
    assert await env.sup.acknowledge(RIDE, Link.DRIVER) is False


@async_test
async def test_a_false_alarm_ack_from_the_contact_never_lowers_the_level():
    env = Env(operator=OperatorChannel())
    await env.emit(shock())
    level = env.sup.level(RIDE)
    await env.sup.acknowledge(RIDE, Link.TRUSTED_CONTACT, false_alarm=True)
    assert env.sup.level(RIDE) is level  # RÈGLE D'OR : un accusé n'annule jamais l'alerte
    assert any(t["action"] == "acknowledge" for t in env.traces())


@async_test
async def test_a_driver_ack_is_traced_and_does_not_cancel_the_escalation():
    env = Env(operator=OperatorChannel())
    await env.emit(shock())
    await env.sup.acknowledge(RIDE, Link.DRIVER)
    traces = [t for t in env.traces() if t["action"] == "acknowledge"]
    assert traces and traces[0]["tool"] == "driver"


# --------------------------------------------------------------------------- #
# Canal opérateur
# --------------------------------------------------------------------------- #


def test_operator_channel_keeps_closed_incidents_for_history_and_trims_the_oldest_closed_first():
    channel = OperatorChannel(max_incidents=3)
    for i in range(3):
        channel.notify(f"r{i}", level="alert", reason="x", silent=False, mode="normal", position=None)
    channel.close("r0")
    channel.notify("r3", level="alert", reason="x", silent=False, mode="normal", position=None)
    assert [i.ride_id for i in channel.incidents()] == ["r1", "r2", "r3"]  # le clos le plus ancien est sorti
    assert [i.ride_id for i in channel.incidents(open_only=True)] == ["r1", "r2", "r3"]


def test_operator_channel_close_is_idempotent_and_records_who_and_why():
    channel = OperatorChannel()
    channel.notify("r1", level="alert", reason="x", silent=True, mode="normal", position=None)
    closed = channel.close("r1", by="op-7", note="rappelé le passager")
    assert closed is not None and closed.status == "closed" and closed.closed_by == "op-7"
    assert "rappelé le passager" in closed.notes
    assert channel.close("r1") is None


# --------------------------------------------------------------------------- #
# Configuration de sûreté
# --------------------------------------------------------------------------- #


def test_the_shipped_config_is_valid_and_matches_the_documented_thresholds():
    settings = load_settings()
    assert settings.approach.early_trigger_m == 200 and settings.approach.trigger_m == 50
    assert settings.supervisor.delays.passenger_s == 20 and settings.default_share_mode == "alert_only"
    assert settings.help_keywords and settings.confirmed is False  # valeurs provisoires, signalées comme telles


@pytest.mark.parametrize(
    "raw",
    [
        [],
        {"inconnu": 1},
        {"shock_threshold_g": 0},
        {"shock_threshold_g": True},
        {"sharing": {"default_mode": "toujours"}},
        {"help_keywords": ["ok", ""]},
        {"help_keywords": "aide"},
        {"confirmed": "oui"},
        {"approach": {"trigger_m": 50, "early_trigger_m": 20}},
        {"monitor": {"deviation_threshold_m": -1}},
        {"escalation": {"passenger_s": -5}},
        {"gps_filter": {"nope": 1}},
    ],
)
def test_invalid_configuration_is_refused_loudly(raw):
    with pytest.raises(SafetyConfigError):
        parse_settings(raw)


def test_missing_file_falls_back_to_code_defaults_but_a_broken_file_is_an_error(tmp_path):
    assert load_settings(tmp_path / "absent.json") == SafetySettings()
    broken = tmp_path / "broken.json"
    broken.write_text("{pas du json", encoding="utf-8")
    with pytest.raises(SafetyConfigError):
        load_settings(broken)


def test_share_default_env_var_overrides_the_file(monkeypatch):
    monkeypatch.setenv("RAFIK_SHARE_DEFAULT", "never")
    assert load_settings().default_share_mode == "never"
    monkeypatch.setenv("RAFIK_SHARE_DEFAULT", "nimporte")
    with pytest.raises(SafetyConfigError):
        load_settings()


def test_config_path_env_var(monkeypatch, tmp_path):
    path = tmp_path / "s.json"
    path.write_text(json.dumps({"shock_threshold_g": 5, "confirmed": True}), encoding="utf-8")
    monkeypatch.setenv("RAFIK_SAFETY_CONFIG", str(path))
    monkeypatch.delenv("RAFIK_SHARE_DEFAULT", raising=False)
    settings = load_settings()
    assert settings.shock_threshold_g == 5.0 and settings.confirmed is True


# --------------------------------------------------------------------------- #
# Garde d'urgence (règles, sans LLM)
# --------------------------------------------------------------------------- #

GUARD = EmergencyGuard(["au secours", "3awnouni", "نجدة"], shock_threshold_g=3.0)


@pytest.mark.parametrize(
    "text",
    ["Au secours !", "AU   SECOURS", "au-secours", "3awnouni", "3AWNOUNI svp", "نجدة", "aidez... au secours, vite"],
)
def test_help_keywords_are_found_whatever_the_case_spacing_or_punctuation(text):
    assert GUARD.has_help_keyword(text) is True


@pytest.mark.parametrize("text", ["", None, "bonjour", "secourisme", "je cherche un secours routier ?" if False else "pas d'urgence ici"])
def test_ordinary_text_is_not_an_emergency(text):
    assert GUARD.has_help_keyword(text) is False


def test_keywords_match_whole_words_only():
    assert GUARD.has_help_keyword("les secoursiers") is False


def test_normalize_removes_accents_and_case():
    assert normalize("  À L'AIDE  ") == normalize("a l aide")


def test_message_urgency_never_carries_the_text():
    urgency = GUARD.check_message(RIDE, Role.PASSENGER, SimpleNamespace(type="user_request", text="au secours"))
    assert urgency is not None and urgency.kind == "help_keyword" and urgency.silent is True
    assert "secours" not in repr(urgency)


def test_message_and_event_urgencies():
    assert GUARD.check_message(RIDE, Role.PASSENGER, SimpleNamespace(type="distress")).kind == "distress"
    assert GUARD.check_message(RIDE, Role.DRIVER, SimpleNamespace(type="driver_declaration", kind="accident")).silent is False
    assert GUARD.check_message(RIDE, Role.DRIVER, SimpleNamespace(type="driver_declaration", kind="breakdown")) is None
    assert GUARD.check_message(RIDE, Role.PASSENGER, SimpleNamespace(type="impact_hint", magnitude_g=2.9)) is None
    assert GUARD.check_message(RIDE, Role.PASSENGER, SimpleNamespace(type="impact_hint", magnitude_g=3.0)).kind == "shock"
    assert GUARD.check_event(SimpleNamespace(type="distress_received", ride_id=RIDE)).silent is True
    assert GUARD.check_event(SimpleNamespace(type="shock_suspected", ride_id=RIDE)).kind == "shock"
    assert GUARD.check_event(SimpleNamespace(type="route_deviation", ride_id=RIDE)) is None


# --------------------------------------------------------------------------- #
# Câblage dans l'application (vrais WebSocket)
# --------------------------------------------------------------------------- #

LIVE = "live1"


def _app(**kwargs):
    settings = dataclasses.replace(load_settings(), default_share_mode=kwargs.pop("mode", "always"))
    return create_app(settings=settings, **kwargs)


@contextmanager
def live(**kwargs):
    """Application complète ; les WebSocket ouvertes sont fermées AVANT l'arrêt du client (sinon il attend)."""
    with TestClient(_app(**kwargs)) as client:
        client.stack = ExitStack()
        try:
            yield client
        finally:
            client.stack.close()


def _join(client: TestClient, role: str, ride: str = LIVE):
    ws = client.stack.enter_context(client.websocket_connect("/ws"))
    ws.send_json({"type": "join", "protocol_version": 1, "course_id": ride, "role": role, "user_id": f"u-{role}"})
    assert ws.receive_json()["type"] == "joined"
    return ws


def _probe(ws) -> list[dict]:
    """Envoie un message invalide et lit tout jusqu'à l'erreur : ce qui précède est ce qui était en attente."""
    ws.send_json({"type": "nope"})
    seen = []
    while (msg := ws.receive_json())["type"] != "error":
        seen.append(msg)
    return seen


def test_contact_receives_joined_even_in_alert_only_mode():
    with live(mode="alert_only", safety=False) as client:
        contact = client.stack.enter_context(client.websocket_connect("/ws"))
        contact.send_json({"type": "join", "protocol_version": 1, "course_id": LIVE, "role": "trusted_contact", "user_id": "c"})
        assert contact.receive_json()["type"] == "joined"
        contact.send_json({"type": "nope"})
        assert contact.receive_json()["type"] == "error"  # les erreurs de protocole aussi


def test_share_settings_message_is_applied_and_never_relayed():
    with live(mode="always", safety=False) as client:
        passenger, driver = _join(client, "passenger"), _join(client, "driver")
        passenger.send_json({"type": "share_settings", "mode": "never", "share_position": False})
        _probe(passenger)  # une même connexion est traitée dans l'ordre : le réglage est appliqué après cette sonde
        assert _probe(driver) == []  # le chauffeur n'apprend pas le réglage
        assert client.app.state.sharing.settings(LIVE) == ShareSettings(mode=ShareMode.NEVER, share_position=False)


def test_the_driver_and_the_contact_cannot_change_the_sharing():
    with live(safety=False) as client:
        driver, contact = _join(client, "driver"), _join(client, "trusted_contact")
        for ws in (driver, contact):
            ws.send_json({"type": "share_settings", "mode": "never"})
            assert ws.receive_json()["code"] == "forbidden"
        assert client.app.state.sharing.settings(LIVE).mode is ShareMode.ALWAYS


def test_alert_only_contact_sees_nothing_of_the_ride():
    with live(mode="alert_only", safety=False) as client:
        passenger, contact = _join(client, "passenger"), _join(client, "trusted_contact")
        client.portal.call(lambda: client.app.state.rooms.broadcast(LIVE, POS))
        assert _probe(contact) == []
        passenger.send_json({"type": "user_request", "modality": "text", "text": "bonjour"})
        _probe(passenger)
        assert _probe(contact) == []


def test_a_help_keyword_from_the_passenger_is_a_silent_distress_and_is_never_relayed():
    with live(safety=False) as client:
        events = []

        async def collect(event):
            events.append(event)

        from app.core.events import DistressReceivedEvent

        client.app.state.bus.subscribe(DistressReceivedEvent, collect)
        passenger, driver = _join(client, "passenger"), _join(client, "driver")
        passenger.send_json({"type": "user_request", "modality": "text", "text": "3awnouni"})
        _probe(passenger)
        assert _probe(driver) == []  # le chauffeur ne doit pas l'apprendre
        client.portal.call(client.app.state.bus.drain)
        assert len(events) == 1 and events[0].ride_id == LIVE


def test_the_same_words_from_the_driver_are_just_a_message():
    with live(safety=False) as client:
        passenger, driver = _join(client, "passenger"), _join(client, "driver")
        driver.send_json({"type": "user_request", "modality": "text", "text": "au secours"})
        _probe(driver)
        assert [m["type"] for m in _probe(passenger)] == ["user_request"]


def test_escalation_ack_reaches_the_supervisor_and_is_not_relayed():
    with live() as client:
        driver, passenger = _join(client, "driver"), _join(client, "passenger")
        driver.send_json({"type": "escalation_ack"})
        _probe(driver)
        assert _probe(passenger) == []


def test_a_gps_point_filtered_out_is_neither_relayed_nor_used():
    with live(safety=False) as client:
        driver, passenger = _join(client, "driver"), _join(client, "passenger")
        driver.send_json({"type": "position", "lat": 36.8, "lon": 10.18, "ts": TS.isoformat(), "accuracy_m": 500})
        _probe(driver)
        assert _probe(passenger) == []  # trop imprécis (> 50 m) : écarté
        driver.send_json({"type": "position", "lat": 36.8, "lon": 10.18, "ts": TS.isoformat(), "accuracy_m": 8})
        _probe(driver)
        assert [m["type"] for m in _probe(passenger)] == ["position"]


# --------------------------------------------------------------------------- #
# API opérateur
# --------------------------------------------------------------------------- #


def _incident(client: TestClient, ride: str = LIVE) -> None:
    client.app.state.operator.notify(ride, level="emergency", reason="choc", silent=False, mode="degraded", position=None)


def test_operator_api_lists_and_closes_incidents():
    with live() as client:
        assert client.get("/operator/incidents").json() == []
        _incident(client)
        listed = client.get("/operator/incidents").json()
        assert [i["ride_id"] for i in listed] == [LIVE] and listed[0]["status"] == "open"
        assert client.post("/operator/incidents/inconnue/close").status_code == 404
        assert client.post(f"/operator/incidents/{LIVE}/close").json() == {"ride_id": LIVE, "status": "closed"}
        assert client.get("/operator/incidents", params={"open_only": True}).json() == []
        assert client.get("/operator/incidents").json()[0]["closed_by"] == "operator"


def test_operator_api_requires_the_token_when_one_is_configured(monkeypatch):
    monkeypatch.setenv("RAFIK_OPERATOR_TOKEN", "secret-de-test")
    with live() as client:
        _incident(client)
        assert client.get("/operator/incidents").status_code == 401
        assert client.post(f"/operator/incidents/{LIVE}/close").status_code == 401
        assert client.get("/operator/incidents", headers={"X-Operator-Token": "mauvais"}).status_code == 401
        ok = client.get("/operator/incidents", headers={"X-Operator-Token": "secret-de-test"})
        assert ok.status_code == 200 and len(ok.json()) == 1


def test_operator_close_is_refused_cleanly_when_the_supervisor_is_off():
    with live(safety=False) as client:
        assert client.post(f"/operator/incidents/{LIVE}/close").status_code == 409
