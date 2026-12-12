"""Tests de /ws et du gestionnaire de salles (A-02).

Lancer depuis backend/ :  python -m pytest
Les messages sont construits par de petites fonctions : si le contrat change (A-01),
seules ces fonctions sont à adapter.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import main
from app.core.rooms import Connection, RoomManager
from app.main import create_app
from app.protocol import Role, TrustedAlert, parse_server_message

TS = "2026-12-13T09:41:07Z"


# --------------------------------------------------------------------------- #
# Messages du contrat (à adapter ici seulement si le contrat change)
# --------------------------------------------------------------------------- #


def join_msg(ride_id: str, role: str) -> dict:
    return {
        "type": "join",
        "protocol_version": 1,
        "course_id": ride_id,
        "role": role,
        "user_id": f"u-{role}",
    }


def position_msg(lat: float = 36.8065) -> dict:
    return {"type": "position", "lat": lat, "lon": 10.1815, "speed_mps": 5.0, "ts": TS}


# --------------------------------------------------------------------------- #
# /ws et /health (client de test, vraie application)
# --------------------------------------------------------------------------- #


@pytest.fixture
def client():
    # `with` : un seul event loop partagé par toutes les connexions du test.
    with TestClient(create_app()) as c:
        yield c


def join(client: TestClient, ws, ride_id: str, role: str) -> dict:
    ws.send_json(join_msg(ride_id, role))
    return ws.receive_json()


def test_message_of_one_client_reaches_the_other(client):
    with client.websocket_connect("/ws") as passenger, client.websocket_connect("/ws") as driver:
        assert join(client, passenger, "r1", "passenger")["type"] == "joined"
        assert join(client, driver, "r1", "driver")["type"] == "joined"

        passenger.send_json(position_msg(36.8))
        received = driver.receive_json()

        assert received["type"] == "position"
        assert received["lat"] == 36.8
        assert received["sender_role"] == "passenger"  # posé par le serveur

        # L'expéditeur ne reçoit pas son propre message : sa prochaine réception est l'erreur ci-dessous.
        passenger.send_json({"type": "nimporte_quoi"})
        assert passenger.receive_json()["type"] == "error"


def test_sender_role_cannot_be_spoofed(client):
    with client.websocket_connect("/ws") as passenger, client.websocket_connect("/ws") as driver:
        join(client, passenger, "r1", "passenger")
        join(client, driver, "r1", "driver")

        passenger.send_json({**position_msg(), "sender_role": "driver"})
        assert driver.receive_json()["sender_role"] == "passenger"


def test_invalid_message_returns_error_and_keeps_connection_open(client):
    with client.websocket_connect("/ws") as passenger, client.websocket_connect("/ws") as driver:
        join(client, passenger, "r1", "passenger")
        join(client, driver, "r1", "driver")

        passenger.send_json({**position_msg(), "lat": 95})  # hors bornes
        err = passenger.receive_json()
        assert err["type"] == "error" and err["code"] == "invalid_message"
        assert "lat" in err["detail"]

        passenger.send_text("pas du json")
        assert passenger.receive_json()["code"] == "invalid_json"

        passenger.send_json({"type": "position", "lat": 1, "lon": 1, "ts": TS, "champ_inconnu": 1})
        assert passenger.receive_json()["code"] == "invalid_message"

        # La connexion fonctionne toujours.
        passenger.send_json(position_msg(36.9))
        assert driver.receive_json()["lat"] == 36.9


def test_first_message_must_be_join_otherwise_closed_cleanly(client):
    with client.websocket_connect("/ws") as ws:
        ws.send_json(position_msg())
        assert ws.receive_json()["code"] == "not_joined"
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
        assert closed.value.code == main.WS_POLICY_VIOLATION


def test_invalid_first_message_closes_connection(client):
    with client.websocket_connect("/ws") as ws:
        ws.send_text("pas du json")
        assert ws.receive_json()["code"] == "invalid_json"
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()


def test_no_join_within_delay_closes_connection(client, monkeypatch):
    monkeypatch.setattr(main, "JOIN_TIMEOUT_S", 0.2)
    with client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["code"] == "not_joined"
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()


def test_join_twice_and_forbidden_role_are_refused_without_closing(client):
    with client.websocket_connect("/ws") as proche:
        join(client, proche, "r1", "trusted_contact")

        proche.send_json(join_msg("r1", "trusted_contact"))
        assert proche.receive_json()["code"] == "already_joined"

        proche.send_json(position_msg())  # le proche n'a pas le droit d'envoyer une position
        assert proche.receive_json()["code"] == "forbidden"


def test_rides_are_isolated(client):
    with (
        client.websocket_connect("/ws") as a,
        client.websocket_connect("/ws") as b,
        client.websocket_connect("/ws") as other,
    ):
        join(client, a, "r1", "passenger")
        join(client, b, "r1", "driver")
        join(client, other, "r2", "passenger")

        a.send_json(position_msg(36.8))
        assert b.receive_json()["lat"] == 36.8  # livré à la salle r1…

        other.send_json({"type": "nimporte_quoi"})  # …donc, s'il y avait une fuite, elle serait déjà dans la file de `other`
        assert other.receive_json()["type"] == "error"


def test_disconnect_leaves_room_healthy():
    rooms = RoomManager()
    with TestClient(create_app(rooms)) as client:
        with client.websocket_connect("/ws") as passenger:
            join(client, passenger, "r1", "passenger")
            with client.websocket_connect("/ws") as driver:
                join(client, driver, "r1", "driver")
            # le chauffeur est parti ; le passager continue à envoyer sans erreur
            passenger.send_json(position_msg())
            passenger.send_json({"type": "nimporte_quoi"})
            assert passenger.receive_json()["type"] == "error"
            assert len(rooms.connections("r1")) == 1
    assert rooms.ride_ids() == []  # tout le monde est parti : la salle est supprimée


def test_health_and_open_cors(client):
    r = client.get("/health", headers={"Origin": "http://example.com"})
    assert r.status_code == 200 and r.json() == {"status": "ok"}
    assert r.headers["access-control-allow-origin"] == "*"


# --------------------------------------------------------------------------- #
# RoomManager seul (fausses sockets, sans réseau)
# --------------------------------------------------------------------------- #


class FakeSocket:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.sent: list[str] = []

    async def send_text(self, data: str) -> None:
        if self.fail:
            raise RuntimeError("socket fermée")
        self.sent.append(data)


def alert() -> TrustedAlert:
    return TrustedAlert(
        level="critical", text="Choc détecté, sans réponse.", ts=datetime.now(timezone.utc)
    )


def make_room(**fails: bool) -> tuple[RoomManager, dict[str, Connection]]:
    rooms = RoomManager()
    conns = {
        name: Connection(ws=FakeSocket(fail=fails.get(name, False)), ride_id="r1", role=Role(role))
        for name, role in [("p", "passenger"), ("d", "driver"), ("t", "trusted_contact")]
    }
    for c in conns.values():
        rooms.join(c)
    return rooms, conns


def test_send_to_role_reaches_only_that_role():
    rooms, c = make_room()
    delivered = asyncio.run(rooms.send_to_role("r1", Role.TRUSTED_CONTACT, alert()))
    assert delivered == 1
    assert len(c["t"].ws.sent) == 1 and c["p"].ws.sent == [] and c["d"].ws.sent == []
    assert parse_server_message(c["t"].ws.sent[0]).type == "trusted_alert"


def test_broadcast_reaches_room_except_excluded_sender():
    rooms, c = make_room()
    delivered = asyncio.run(rooms.broadcast("r1", alert(), exclude=c["p"]))
    assert delivered == 2
    assert c["p"].ws.sent == [] and len(c["d"].ws.sent) == 1 and len(c["t"].ws.sent) == 1


def test_failed_send_drops_only_that_connection():
    rooms, c = make_room(d=True)  # la socket du chauffeur est morte
    delivered = asyncio.run(rooms.broadcast("r1", alert()))
    assert delivered == 2  # passager et proche ont bien reçu
    assert c["d"] not in rooms.connections("r1")
    assert len(rooms.connections("r1")) == 2


def test_leave_is_idempotent_and_empty_room_is_deleted():
    rooms, c = make_room()
    for conn in c.values():
        rooms.leave(conn)
        rooms.leave(conn)  # deuxième appel sans effet ni erreur
    assert rooms.ride_ids() == []
    assert asyncio.run(rooms.broadcast("r1", alert())) == 0  # salle inconnue : rien, sans erreur
