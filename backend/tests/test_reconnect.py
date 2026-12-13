"""Tests de la reprise après reconnexion (A-10).

Lancer depuis backend/ :  python -m pytest tests/test_reconnect.py
Deux familles : de bout en bout (vraie application, client de test WebSocket) et unitaires sur `RoomManager`
avec de fausses sockets et une fausse horloge (aucun test n'attend réellement).
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.core.ride import RideRegistry
from app.core.rooms import DEFAULT_MAX_OPEN_ALERTS, Connection, RoomManager
from app.main import create_app
from app.safety.config import load_settings

# Ces tests couvrent le relais et la reprise, pas le contrôle du partage (test_sharing.py) : le proche voit la course.
SHARE_ALL = dataclasses.replace(load_settings(), default_share_mode="always")
from app.protocol import (
    Choice,
    GuardianQuestion,
    Place,
    RideState,
    Role,
    TrustedAlert,
    VehiclePosition,
)

TS = datetime(2026, 12, 13, 9, 41, 7, tzinfo=timezone.utc)


# --------------------------------------------------------------------------- #
# Messages et outils
# --------------------------------------------------------------------------- #


def pos(lat: float = 36.8065, ts: datetime = TS) -> VehiclePosition:
    return VehiclePosition(lat=lat, lon=10.1815, speed_mps=10.0, heading_deg=60.0, ts=ts)


def alert(text: str = "Un choc a été détecté.", level: str = "critical") -> TrustedAlert:
    return TrustedAlert(level=level, text=text, position=Place(lat=36.81, lon=10.19), ts=TS)


def question(qid: str = "q-1", timeout_s: int = 20) -> GuardianQuestion:
    return GuardianQuestion(
        question_id=qid,
        trigger="unexpected_stop",
        text="La voiture est arrêtée. Tout va bien ?",
        choices=[Choice(id="ok", label="Oui"), Choice(id="help", label="Non, aide")],
        timeout_s=timeout_s,
    )


def join_msg(ride_id: str, role: str) -> dict:
    return {"type": "join", "protocol_version": 1, "course_id": ride_id, "role": role, "user_id": f"u-{role}"}


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Sock:
    """Fausse socket : enregistre ce qu'on lui envoie ; peut échouer ou attendre une barrière."""

    def __init__(self, *, fail: bool = False, gate: asyncio.Event | None = None) -> None:
        self.sent: list[dict] = []
        self.fail = fail
        self.gate = gate

    async def send_text(self, data: str) -> None:
        if self.gate is not None and not self.gate.is_set():
            await self.gate.wait()
        if self.fail:
            raise ConnectionError("socket morte")
        self.sent.append(json.loads(data))


def types(messages: list) -> list[str]:
    return [m["type"] if isinstance(m, dict) else m.type for m in messages]


def resume(rooms: RoomManager, role: Role, ride_id: str = "r1") -> list:
    return rooms.resume_messages(ride_id, role)


# --------------------------------------------------------------------------- #
# De bout en bout (TestClient)
# --------------------------------------------------------------------------- #


@pytest.fixture
def client():
    with TestClient(create_app(settings=SHARE_ALL)) as c:
        c.sessions = []  # sessions WebSocket ouvertes par le test : fermées avant l'arrêt de l'application
        yield c
        for session in c.sessions:
            try:
                session.__exit__(None, None, None)
            except Exception:  # noqa: BLE001 — déjà fermée par le test
                pass


def rooms_of(client: TestClient) -> RoomManager:
    return client.app.state.rooms


def rides_of(client: TestClient) -> RideRegistry:
    return client.app.state.rides


def emit(client: TestClient, coro_func, *args, **kwargs):
    """Exécute une coroutine dans la boucle de l'application (comme le ferait un agent ou le rejeu)."""
    return client.portal.call(lambda: coro_func(*args, **kwargs))


def connect(client: TestClient, ride_id: str, role: str):
    session = client.websocket_connect("/ws")
    ws = session.__enter__()
    client.sessions.append(session)
    ws.send_json(join_msg(ride_id, role))
    return ws


def receive_welcome(ws, expected: int) -> list[dict]:
    return [ws.receive_json() for _ in range(expected)]


def assert_quiet(ws) -> None:
    """Rien d'autre n'est en attente : le message suivant est la réponse à notre mauvais message."""
    ws.send_json({"type": "nope"})
    assert ws.receive_json()["code"] == "invalid_message"


def make_ride(client: TestClient, ride_id: str = "r1"):
    return rides_of(client).create(ride_id, passenger_id="p1", destination=Place(lat=36.85, lon=10.22), price_millimes=9000)


def test_contact_disconnected_during_alert_gets_it_after_reconnecting(client):
    """Le test demandé : déconnexion pendant une alerte, reconnexion, l'alerte est reçue."""
    first = connect(client, "r1", "trusted_contact")
    assert first.receive_json()["type"] == "joined"
    first.close()  # le proche perd le réseau
    emit(client, rooms_of(client).send_to_role, "r1", Role.TRUSTED_CONTACT, alert("Choc détecté"))

    second = connect(client, "r1", "trusted_contact")
    welcome = receive_welcome(second, 2)
    assert [m["type"] for m in welcome] == ["joined", "trusted_alert"]
    assert welcome[1]["text"] == "Choc détecté"
    assert welcome[1]["level"] == "critical"
    assert_quiet(second)


def test_alert_emitted_while_nobody_is_connected_is_still_replayed(client):
    # Salle supprimée (plus personne) : la mémoire de la course survit.
    emit(client, rooms_of(client).send_to_role, "r1", Role.TRUSTED_CONTACT, alert("Personne n'écoute"))
    assert rooms_of(client).ride_ids() == []
    ws = connect(client, "r1", "trusted_contact")
    assert [m["type"] for m in receive_welcome(ws, 2)] == ["joined", "trusted_alert"]


def test_fresh_ride_replays_nothing_but_joined(client):
    ws = connect(client, "r1", "passenger")
    assert ws.receive_json() == {"type": "joined", "course_id": "r1", "role": "passenger", "state": "requested"}
    assert_quiet(ws)


def test_known_ride_without_transition_replays_nothing_but_joined(client):
    make_ride(client)
    ws = connect(client, "r1", "passenger")
    assert ws.receive_json()["state"] == "requested"
    assert_quiet(ws)


def test_ride_state_is_replayed_with_state_previous_and_reason(client):
    make_ride(client)
    emit(client, rides_of(client).transition, "r1", RideState.DRIVER_ASSIGNED, driver_id="d1")
    emit(client, rides_of(client).transition, "r1", RideState.DRIVER_EN_ROUTE, reason="driver_leaving")
    ws = connect(client, "r1", "passenger")
    joined, state = receive_welcome(ws, 2)
    assert joined["state"] == "driver_en_route"
    assert state["type"] == "ride_state"
    assert (state["state"], state["previous_state"], state["reason"]) == (
        "driver_en_route",
        "driver_assigned",
        "driver_leaving",
    )
    assert_quiet(ws)


def test_ride_state_replay_matches_the_latest_transition_only(client):
    make_ride(client)
    emit(client, rides_of(client).transition, "r1", RideState.DRIVER_ASSIGNED, driver_id="d1")
    emit(client, rides_of(client).transition, "r1", RideState.DRIVER_EN_ROUTE)
    emit(client, rides_of(client).transition, "r1", RideState.DRIVER_ARRIVED)
    ws = connect(client, "r1", "driver")
    _, state = receive_welcome(ws, 2)
    assert (state["state"], state["previous_state"]) == ("driver_arrived", "driver_en_route")
    assert "reason" not in state
    assert_quiet(ws)


def test_ride_state_after_reset_is_requested(client):
    make_ride(client)
    emit(client, rides_of(client).transition, "r1", RideState.DRIVER_ASSIGNED, driver_id="d1")
    emit(client, rides_of(client).reset, "r1", reason="demo_reset")
    ws = connect(client, "r1", "passenger")
    joined, state = receive_welcome(ws, 2)
    assert joined["state"] == "requested"
    assert (state["state"], state["previous_state"], state["reason"]) == ("requested", "driver_assigned", "demo_reset")


def test_full_welcome_order_for_each_role(client):
    make_ride(client)
    emit(client, rides_of(client).transition, "r1", RideState.DRIVER_ASSIGNED, driver_id="d1")
    rooms = rooms_of(client)
    emit(client, rooms.broadcast, "r1", pos(36.8))
    emit(client, rooms.send_to_role, "r1", Role.TRUSTED_CONTACT, alert("A1"))
    emit(client, rooms.send_to_role, "r1", Role.TRUSTED_CONTACT, alert("A2"))
    emit(client, rooms.send_to_role, "r1", Role.PASSENGER, question())

    expected = {
        "passenger": ["joined", "ride_state", "vehicle_position", "guardian_question"],
        "driver": ["joined", "ride_state", "vehicle_position"],
        "trusted_contact": ["joined", "ride_state", "vehicle_position", "trusted_alert", "trusted_alert"],
    }
    for role, want in expected.items():
        ws = connect(client, "r1", role)
        got = receive_welcome(ws, len(want))
        assert [m["type"] for m in got] == want, role
        assert_quiet(ws)
        ws.close()


def test_privacy_each_role_gets_only_what_it_would_get_live(client):
    rooms = rooms_of(client)
    emit(client, rooms.send_to_role, "r1", Role.TRUSTED_CONTACT, alert())
    emit(client, rooms.send_to_role, "r1", Role.PASSENGER, question())
    assert types(resume(rooms, Role.DRIVER)) == []
    assert types(resume(rooms, Role.PASSENGER)) == ["guardian_question"]
    assert types(resume(rooms, Role.TRUSTED_CONTACT)) == ["trusted_alert"]


def test_only_most_recent_position_is_replayed(client):
    rooms = rooms_of(client)
    emit(client, rooms.broadcast, "r1", pos(36.1))
    emit(client, rooms.broadcast, "r1", pos(36.2))
    emit(client, rooms.broadcast, "r1", pos(36.3))
    ws = connect(client, "r1", "passenger")
    joined, position = receive_welcome(ws, 2)
    assert position["lat"] == 36.3
    assert_quiet(ws)


def test_reconnected_phone_then_receives_live_messages_normally(client):
    ws = connect(client, "r1", "trusted_contact")
    ws.receive_json()
    ws.close()
    emit(client, rooms_of(client).send_to_role, "r1", Role.TRUSTED_CONTACT, alert("Avant"))
    ws2 = connect(client, "r1", "trusted_contact")
    receive_welcome(ws2, 2)
    emit(client, rooms_of(client).send_to_role, "r1", Role.TRUSTED_CONTACT, alert("Après"))
    assert ws2.receive_json()["text"] == "Après"


def test_old_zombie_socket_and_new_socket_coexist(client):
    # Téléphone en mode avion : l'ancienne socket n'est pas encore détectée morte quand la nouvelle arrive.
    zombie = connect(client, "r1", "trusted_contact")
    zombie.receive_json()
    emit(client, rooms_of(client).send_to_role, "r1", Role.TRUSTED_CONTACT, alert("Pendant l'avion"))
    assert zombie.receive_json()["type"] == "trusted_alert"  # l'ancienne socket l'a « reçue » dans le vide
    fresh = connect(client, "r1", "trusted_contact")
    assert [m["type"] for m in receive_welcome(fresh, 2)] == ["joined", "trusted_alert"]
    assert_quiet(fresh)  # une seule fois, pas de doublon
    assert len(rooms_of(client).connections("r1", Role.TRUSTED_CONTACT)) == 2


def test_answered_question_by_passenger_answer_is_not_replayed(client):
    rooms = rooms_of(client)
    emit(client, rooms.send_to_role, "r1", Role.PASSENGER, question("q-9"))
    passenger = connect(client, "r1", "passenger")
    assert [m["type"] for m in receive_welcome(passenger, 2)] == ["joined", "guardian_question"]
    passenger.send_json({"type": "passenger_answer", "question_id": "q-9", "choice_id": "ok"})
    # attendre que le serveur ait traité : une requête invalide ensuite répond forcément après
    assert_quiet(passenger)
    passenger.close()

    again = connect(client, "r1", "passenger")
    assert again.receive_json()["type"] == "joined"
    assert_quiet(again)


def test_answered_question_by_spoken_reply_is_not_replayed(client):
    emit(client, rooms_of(client).send_to_role, "r1", Role.PASSENGER, question("q-9"))
    passenger = connect(client, "r1", "passenger")
    receive_welcome(passenger, 2)
    passenger.send_json({"type": "user_request", "modality": "text", "text": "ça va", "reply_to": "q-9"})
    assert_quiet(passenger)
    passenger.close()
    again = connect(client, "r1", "passenger")
    assert again.receive_json()["type"] == "joined"
    assert_quiet(again)


def test_a_driver_cannot_close_the_passengers_question(client):
    emit(client, rooms_of(client).send_to_role, "r1", Role.PASSENGER, question("q-9"))
    driver = connect(client, "r1", "driver")
    driver.receive_json()
    driver.send_json({"type": "user_request", "modality": "text", "text": "tout va bien", "reply_to": "q-9"})
    assert_quiet(driver)
    passenger = connect(client, "r1", "passenger")
    assert [m["type"] for m in receive_welcome(passenger, 2)] == ["joined", "guardian_question"]


def test_a_trusted_contact_cannot_close_the_passengers_question(client):
    emit(client, rooms_of(client).send_to_role, "r1", Role.PASSENGER, question("q-9"))
    contact = connect(client, "r1", "trusted_contact")
    contact.receive_json()
    contact.send_json({"type": "user_request", "modality": "text", "text": "ok", "reply_to": "q-9"})
    assert_quiet(contact)
    passenger = connect(client, "r1", "passenger")
    assert [m["type"] for m in receive_welcome(passenger, 2)] == ["joined", "guardian_question"]


def test_answer_to_an_older_question_does_not_close_the_current_one(client):
    rooms = rooms_of(client)
    emit(client, rooms.send_to_role, "r1", Role.PASSENGER, question("q-old"))
    emit(client, rooms.send_to_role, "r1", Role.PASSENGER, question("q-new"))
    passenger = connect(client, "r1", "passenger")
    receive_welcome(passenger, 2)
    passenger.send_json({"type": "passenger_answer", "question_id": "q-old", "choice_id": "ok"})
    assert_quiet(passenger)
    again = connect(client, "r1", "passenger")
    _, q = receive_welcome(again, 2)
    assert q["question_id"] == "q-new"


def test_unrelated_request_does_not_close_the_question(client):
    emit(client, rooms_of(client).send_to_role, "r1", Role.PASSENGER, question("q-9"))
    passenger = connect(client, "r1", "passenger")
    receive_welcome(passenger, 2)
    passenger.send_json({"type": "user_request", "modality": "text", "text": "el 3iyada"})
    clarification = passenger.receive_json()
    assert clarification["type"] == "guardian_question" and clarification["question_id"].startswith("cq-")
    again = connect(client, "r1", "passenger")
    _, pending_safety_question = receive_welcome(again, 2)
    assert pending_safety_question["question_id"] == "q-9"


def test_alerts_and_question_end_when_ride_arrives(client):
    make_ride(client)
    rides = rides_of(client)
    emit(client, rides.transition, "r1", RideState.DRIVER_ASSIGNED, driver_id="d1")
    emit(client, rides.transition, "r1", RideState.DRIVER_EN_ROUTE)
    emit(client, rides.transition, "r1", RideState.DRIVER_ARRIVED)
    emit(client, rides.transition, "r1", RideState.PICKED_UP)
    emit(client, rides.transition, "r1", RideState.IN_PROGRESS)
    emit(client, rooms_of(client).send_to_role, "r1", Role.TRUSTED_CONTACT, alert())
    assert resume(rooms_of(client), Role.TRUSTED_CONTACT)  # encore ouverte en cours de route
    emit(client, rides.transition, "r1", RideState.ARRIVED)
    assert resume(rooms_of(client), Role.TRUSTED_CONTACT) == []


# --------------------------------------------------------------------------- #
# Unitaires : mémoire de reprise
# --------------------------------------------------------------------------- #


def run(coro):
    return asyncio.run(coro)


def test_memory_records_on_every_send_path_even_with_empty_room():
    rooms = RoomManager()
    conn = Connection(ws=Sock(), ride_id="r1", role=Role.PASSENGER)
    run(rooms.broadcast("r1", pos(1.0)))
    run(rooms.send_to_role("r1", Role.TRUSTED_CONTACT, alert()))
    run(rooms.send_to(conn, question()))  # send_to : la connexion n'est même pas dans la salle
    assert types(resume(rooms, Role.PASSENGER)) == ["vehicle_position", "guardian_question"]
    assert types(resume(rooms, Role.TRUSTED_CONTACT)) == ["vehicle_position", "trusted_alert"]


def test_memory_is_per_ride():
    rooms = RoomManager()
    run(rooms.broadcast("r1", pos(1.0)))
    run(rooms.send_to_role("r1", Role.TRUSTED_CONTACT, alert()))
    assert resume(rooms, Role.TRUSTED_CONTACT, "r2") == []
    assert resume(rooms, Role.PASSENGER, "unknown") == []


def test_other_message_types_are_not_remembered():
    from app.protocol import AgentTrace, RideStateChanged

    rooms = RoomManager()
    run(rooms.broadcast("r1", AgentTrace(agent="guardian", action="x", ts=TS)))
    run(rooms.broadcast("r1", RideStateChanged(state=RideState.ARRIVED, ts=TS)))
    assert rooms._memory == {}
    for role in Role:
        assert resume(rooms, role) == []


def test_last_position_wins():
    rooms = RoomManager()
    for lat in (1.0, 2.0, 3.0):
        run(rooms.broadcast("r1", pos(lat)))
    (only,) = resume(rooms, Role.DRIVER)
    assert only.lat == 3.0


def test_alerts_keep_order_oldest_first():
    rooms = RoomManager()
    for i in range(4):
        run(rooms.send_to_role("r1", Role.TRUSTED_CONTACT, alert(f"a{i}")))
    assert [a.text for a in resume(rooms, Role.TRUSTED_CONTACT)] == ["a0", "a1", "a2", "a3"]


def test_alerts_are_capped_keeping_the_most_recent():
    rooms = RoomManager(max_open_alerts=3)
    for i in range(7):
        run(rooms.send_to_role("r1", Role.TRUSTED_CONTACT, alert(f"a{i}")))
    assert [a.text for a in resume(rooms, Role.TRUSTED_CONTACT)] == ["a4", "a5", "a6"]


def test_default_alert_cap_is_documented_value():
    rooms = RoomManager()
    for i in range(DEFAULT_MAX_OPEN_ALERTS + 5):
        run(rooms.send_to_role("r1", Role.TRUSTED_CONTACT, alert(f"a{i}")))
    got = resume(rooms, Role.TRUSTED_CONTACT)
    assert len(got) == DEFAULT_MAX_OPEN_ALERTS
    assert got[-1].text == f"a{DEFAULT_MAX_OPEN_ALERTS + 4}"


@pytest.mark.parametrize("bad", [0, -1, 1.5, True, "3", None])
def test_invalid_alert_cap_rejected(bad):
    with pytest.raises(ValueError):
        RoomManager(max_open_alerts=bad)  # type: ignore[arg-type]


def test_cap_of_one_keeps_only_the_last_alert():
    rooms = RoomManager(max_open_alerts=1)
    run(rooms.send_to_role("r1", Role.TRUSTED_CONTACT, alert("a")))
    run(rooms.send_to_role("r1", Role.TRUSTED_CONTACT, alert("b")))
    assert [a.text for a in resume(rooms, Role.TRUSTED_CONTACT)] == ["b"]


def test_new_question_replaces_the_previous_one():
    rooms = RoomManager()
    run(rooms.send_to_role("r1", Role.PASSENGER, question("q-1")))
    run(rooms.send_to_role("r1", Role.PASSENGER, question("q-2")))
    (q,) = resume(rooms, Role.PASSENGER)
    assert q.question_id == "q-2"


def test_question_timeout_is_the_remaining_time():
    clock = Clock()
    rooms = RoomManager(clock=clock)
    run(rooms.send_to_role("r1", Role.PASSENGER, question(timeout_s=20)))
    assert resume(rooms, Role.PASSENGER)[0].timeout_s == 20
    clock.now += 7.2
    assert resume(rooms, Role.PASSENGER)[0].timeout_s == 13  # ceil(12.8)
    clock.now += 11.0  # 18,2 s écoulées
    assert resume(rooms, Role.PASSENGER)[0].timeout_s == 2  # ceil(1.8)


@pytest.mark.parametrize("elapsed", [19.5, 20.0, 20.001, 45.0, 10_000.0])
def test_expired_question_is_replayed_with_one_second(elapsed):
    clock = Clock()
    rooms = RoomManager(clock=clock)
    run(rooms.send_to_role("r1", Role.PASSENGER, question(timeout_s=20)))
    clock.now += elapsed
    (q,) = resume(rooms, Role.PASSENGER)
    assert q.timeout_s == 1


def test_replay_does_not_restart_the_question_clock():
    clock = Clock()
    rooms = RoomManager(clock=clock)
    run(rooms.send_to_role("r1", Role.PASSENGER, question(timeout_s=20)))
    clock.now += 5
    assert resume(rooms, Role.PASSENGER)[0].timeout_s == 15
    clock.now += 5
    assert resume(rooms, Role.PASSENGER)[0].timeout_s == 10  # pas 20 : le replay n'a rien réinitialisé


def test_replay_has_no_side_effect_on_memory():
    rooms = RoomManager()
    run(rooms.broadcast("r1", pos()))
    run(rooms.send_to_role("r1", Role.TRUSTED_CONTACT, alert()))
    before = [m.model_dump() for m in resume(rooms, Role.TRUSTED_CONTACT)]
    for _ in range(3):
        resume(rooms, Role.TRUSTED_CONTACT)
    assert [m.model_dump() for m in resume(rooms, Role.TRUSTED_CONTACT)] == before


def test_replayed_messages_are_copies():
    rooms = RoomManager()
    run(rooms.broadcast("r1", pos(1.0)))
    run(rooms.send_to_role("r1", Role.TRUSTED_CONTACT, alert("original")))
    run(rooms.send_to_role("r1", Role.PASSENGER, question()))
    resume(rooms, Role.DRIVER)[0].lat = -1.0
    resume(rooms, Role.TRUSTED_CONTACT)[-1].text = "modifié"
    resume(rooms, Role.PASSENGER)[-1].timeout_s = 999
    assert resume(rooms, Role.DRIVER)[0].lat == 1.0
    assert resume(rooms, Role.TRUSTED_CONTACT)[-1].text == "original"
    assert resume(rooms, Role.PASSENGER)[-1].timeout_s == 20


def test_memory_is_not_aliased_to_the_sent_object():
    rooms = RoomManager()
    sent = alert("original")
    run(rooms.send_to_role("r1", Role.TRUSTED_CONTACT, sent))
    sent.text = "changé après coup"
    assert resume(rooms, Role.TRUSTED_CONTACT)[0].text == "original"
    p = pos(1.0)
    run(rooms.broadcast("r1", p))
    p.lat = 9.0
    assert resume(rooms, Role.DRIVER)[0].lat == 1.0
    q = question()
    run(rooms.send_to_role("r1", Role.PASSENGER, q))
    q.text = "changé"
    assert resume(rooms, Role.PASSENGER)[-1].text != "changé"


def test_answer_question_semantics():
    rooms = RoomManager()
    assert rooms.answer_question("r1", "q-1") is False  # rien en mémoire
    run(rooms.send_to_role("r1", Role.PASSENGER, question("q-1")))
    assert rooms.answer_question("r1", "autre") is False
    assert rooms.answer_question("r2", "q-1") is False  # autre course
    assert resume(rooms, Role.PASSENGER)
    assert rooms.answer_question("r1", "q-1") is True
    assert resume(rooms, Role.PASSENGER) == []
    assert rooms.answer_question("r1", "q-1") is False


def test_answering_does_not_touch_alerts_or_position():
    rooms = RoomManager()
    run(rooms.broadcast("r1", pos()))
    run(rooms.send_to_role("r1", Role.TRUSTED_CONTACT, alert()))
    run(rooms.send_to_role("r1", Role.PASSENGER, question("q-1")))
    rooms.answer_question("r1", "q-1")
    assert types(resume(rooms, Role.TRUSTED_CONTACT)) == ["vehicle_position", "trusted_alert"]


def test_close_alerts_keeps_position_and_question():
    rooms = RoomManager()
    run(rooms.broadcast("r1", pos()))
    run(rooms.send_to_role("r1", Role.TRUSTED_CONTACT, alert()))
    run(rooms.send_to_role("r1", Role.PASSENGER, question()))
    rooms.close_alerts("r1")
    rooms.close_alerts("inconnue")  # sans effet, sans erreur
    assert types(resume(rooms, Role.TRUSTED_CONTACT)) == ["vehicle_position"]
    assert types(resume(rooms, Role.PASSENGER)) == ["vehicle_position", "guardian_question"]


def test_end_of_ride_clears_alerts_and_question_but_keeps_position():
    rooms = RoomManager()
    run(rooms.broadcast("r1", pos()))
    run(rooms.send_to_role("r1", Role.TRUSTED_CONTACT, alert()))
    run(rooms.send_to_role("r1", Role.PASSENGER, question()))
    rooms.end_of_ride("r1")
    rooms.end_of_ride("inconnue")
    assert types(resume(rooms, Role.TRUSTED_CONTACT)) == ["vehicle_position"]
    assert types(resume(rooms, Role.PASSENGER)) == ["vehicle_position"]


def test_forget_clears_everything_of_that_ride_only():
    rooms = RoomManager()
    for ride in ("r1", "r2"):
        run(rooms.broadcast(ride, pos()))
        run(rooms.send_to_role(ride, Role.TRUSTED_CONTACT, alert()))
    rooms.forget("r1")
    rooms.forget("inconnue")
    assert resume(rooms, Role.TRUSTED_CONTACT, "r1") == []
    assert types(resume(rooms, Role.TRUSTED_CONTACT, "r2")) == ["vehicle_position", "trusted_alert"]


@pytest.mark.parametrize("final", [RideState.ARRIVED, RideState.CANCELLED])
def test_terminal_transition_closes_alerts_and_question(final):
    rooms = RoomManager()
    rides = RideRegistry(rooms)
    rides.create("r1", passenger_id="p", destination=Place(lat=1, lon=1), price_millimes=1)
    run(rides.transition("r1", RideState.DRIVER_ASSIGNED, driver_id="d1"))
    if final is RideState.ARRIVED:
        for s in (RideState.DRIVER_EN_ROUTE, RideState.DRIVER_ARRIVED, RideState.PICKED_UP, RideState.IN_PROGRESS):
            run(rides.transition("r1", s))
    run(rooms.broadcast("r1", pos()))
    run(rooms.send_to_role("r1", Role.TRUSTED_CONTACT, alert()))
    run(rooms.send_to_role("r1", Role.PASSENGER, question()))
    run(rides.transition("r1", final))
    assert types(resume(rooms, Role.TRUSTED_CONTACT)) == ["vehicle_position"]
    assert types(resume(rooms, Role.PASSENGER)) == ["vehicle_position"]


def test_non_terminal_transition_keeps_alerts_and_question():
    rooms = RoomManager()
    rides = RideRegistry(rooms)
    rides.create("r1", passenger_id="p", destination=Place(lat=1, lon=1), price_millimes=1)
    run(rooms.send_to_role("r1", Role.TRUSTED_CONTACT, alert()))
    run(rooms.send_to_role("r1", Role.PASSENGER, question()))
    run(rides.transition("r1", RideState.DRIVER_ASSIGNED, driver_id="d1"))
    run(rides.transition("r1", RideState.DRIVER_EN_ROUTE))
    assert types(resume(rooms, Role.TRUSTED_CONTACT)) == ["trusted_alert"]
    assert types(resume(rooms, Role.PASSENGER)) == ["guardian_question"]


def test_reset_forgets_position_alerts_and_question():
    rooms = RoomManager()
    rides = RideRegistry(rooms)
    rides.create("r1", passenger_id="p", destination=Place(lat=1, lon=1), price_millimes=1)
    run(rooms.broadcast("r1", pos()))
    run(rooms.send_to_role("r1", Role.TRUSTED_CONTACT, alert()))
    run(rooms.send_to_role("r1", Role.PASSENGER, question()))
    run(rides.reset("r1", reason="demo"))
    for role in Role:
        assert resume(rooms, role) == []


def test_registry_last_change_semantics():
    rooms = RoomManager()
    rides = RideRegistry(rooms)
    assert rides.last_change("inconnue") is None
    rides.create("r1", passenger_id="p", destination=Place(lat=1, lon=1), price_millimes=1)
    assert rides.last_change("r1") is None
    run(rides.transition("r1", RideState.DRIVER_ASSIGNED, driver_id="d1", reason="auto"))
    change = rides.last_change("r1")
    assert (change.state, change.previous_state, change.reason) == (
        RideState.DRIVER_ASSIGNED,
        RideState.REQUESTED,
        "auto",
    )


def test_refused_transition_leaves_last_change_untouched():
    from app.core.ride import InvalidTransition

    rooms = RoomManager()
    rides = RideRegistry(rooms)
    rides.create("r1", passenger_id="p", destination=Place(lat=1, lon=1), price_millimes=1)
    run(rides.transition("r1", RideState.DRIVER_ASSIGNED, driver_id="d1"))
    before = rides.last_change("r1")
    with pytest.raises(InvalidTransition):
        run(rides.transition("r1", RideState.ARRIVED))
    assert rides.last_change("r1") is before


# --------------------------------------------------------------------------- #
# Unitaires : accueil sans trou ni désordre
# --------------------------------------------------------------------------- #


def test_join_with_welcome_registers_and_sends_in_order():
    rooms = RoomManager()
    sock = Sock()
    conn = Connection(ws=sock, ride_id="r1", role=Role.TRUSTED_CONTACT)
    run(rooms.broadcast("r1", pos()))
    run(rooms.send_to_role("r1", Role.TRUSTED_CONTACT, alert("a")))
    ok = run(rooms.join_with_welcome(conn, lambda: [pos(5.0), *rooms.resume_messages("r1", conn.role)]))
    assert ok is True
    assert rooms.connections("r1") == [conn]
    assert types(sock.sent) == ["vehicle_position", "vehicle_position", "trusted_alert"]


def test_live_message_during_welcome_arrives_after_it_and_nothing_is_lost():
    async def scenario():
        rooms = RoomManager()
        await rooms.broadcast("r1", pos(1.0))  # ancienne position, dans la mémoire
        gate = asyncio.Event()
        sock = Sock(gate=gate)
        conn = Connection(ws=sock, ride_id="r1", role=Role.PASSENGER)
        welcome = asyncio.create_task(
            rooms.join_with_welcome(conn, lambda: rooms.resume_messages("r1", conn.role))
        )
        await asyncio.sleep(0)
        await asyncio.sleep(0)  # l'accueil est en cours : socket bloquée, connexion déjà inscrite
        assert rooms.connections("r1") == [conn]
        live = asyncio.create_task(rooms.broadcast("r1", pos(2.0)))  # message en direct pendant l'accueil
        await asyncio.sleep(0)
        assert sock.sent == []  # rien n'est passé devant l'accueil
        gate.set()
        await asyncio.gather(welcome, live)
        return sock.sent

    sent = run(scenario())
    assert [m["lat"] for m in sent] == [1.0, 2.0]  # ancienne puis récente : jamais l'inverse


def test_message_emitted_before_snapshot_is_in_welcome_not_lost():
    async def scenario():
        rooms = RoomManager()
        sock = Sock()
        conn = Connection(ws=sock, ride_id="r1", role=Role.TRUSTED_CONTACT)

        def build():
            return rooms.resume_messages("r1", conn.role)

        await rooms.send_to_role("r1", Role.TRUSTED_CONTACT, alert("avant"))
        await rooms.join_with_welcome(conn, build)
        await rooms.send_to_role("r1", Role.TRUSTED_CONTACT, alert("après"))
        return sock.sent

    assert [m["text"] for m in run(scenario())] == ["avant", "après"]


def test_dead_socket_during_welcome_removes_connection_and_returns_false():
    rooms = RoomManager()
    healthy = Connection(ws=Sock(), ride_id="r1", role=Role.DRIVER)
    rooms.join(healthy)
    dead = Connection(ws=Sock(fail=True), ride_id="r1", role=Role.PASSENGER)
    assert run(rooms.join_with_welcome(dead, lambda: [pos()])) is False
    assert rooms.connections("r1") == [healthy]
    run(rooms.broadcast("r1", pos(7.0)))  # la salle continue de fonctionner
    assert healthy.ws.sent[-1]["lat"] == 7.0


def test_empty_welcome_is_fine():
    rooms = RoomManager()
    conn = Connection(ws=Sock(), ride_id="r1", role=Role.DRIVER)
    assert run(rooms.join_with_welcome(conn, lambda: [])) is True
    assert conn.ws.sent == []
    assert rooms.connections("r1") == [conn]


def test_exception_in_snapshot_does_not_send_anything():
    rooms = RoomManager()
    conn = Connection(ws=Sock(), ride_id="r1", role=Role.DRIVER)

    def boom():
        raise RuntimeError("x")

    with pytest.raises(RuntimeError):
        run(rooms.join_with_welcome(conn, boom))
    assert conn.ws.sent == []


def test_replay_goes_through_the_connection_lock():
    # Pendant l'accueil le verrou est tenu : un envoi concurrent sur la même connexion attend.
    async def scenario():
        rooms = RoomManager()
        gate = asyncio.Event()
        sock = Sock(gate=gate)
        conn = Connection(ws=sock, ride_id="r1", role=Role.DRIVER)
        task = asyncio.create_task(rooms.join_with_welcome(conn, lambda: [pos(1.0)]))
        await asyncio.sleep(0)
        assert conn._send_lock.locked()
        gate.set()
        await task
        assert not conn._send_lock.locked()

    run(scenario())
