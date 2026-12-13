"""Lien permanent passager ↔ proche de confiance (A-14) : service, persistance, et bout en bout WebSocket + REST.

Le proche entre UN code une fois ; ensuite il rejoint tout seul chaque course de SON passager.

Lancer depuis backend/ :  python -m pytest tests/test_pairing.py
"""

from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.core.pairing import (
    CODE_TTL_S,
    FAILURE_WINDOW_S,
    MAX_FAILURES,
    MAX_LINKS,
    PairingError,
    PairingService,
)
from app.core.store import MemoryStore
from app.main import create_app
from app.safety.config import load_settings


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def service(**kwargs) -> tuple[PairingService, Clock]:
    clock = Clock()
    return PairingService(clock=clock, **kwargs), clock


# --------------------------------------------------------------------------- #
# Le service
# --------------------------------------------------------------------------- #


def test_the_code_has_six_digits_and_lives_fifteen_minutes():
    svc, _ = service()
    issued = svc.issue("alice")
    assert len(issued.code) == 6 and issued.code.isdigit()
    assert issued.expires_in_s == CODE_TTL_S == 900


def test_asking_again_repeats_the_same_code_and_renew_replaces_it():
    codes = iter(["111111", "222222"])
    svc, clock = service(generate=lambda: next(codes))
    first = svc.issue("alice")
    clock.advance(60)
    again = svc.issue("alice")
    assert again.code == first.code and again.expires_in_s == CODE_TTL_S - 60
    fresh = svc.issue("alice", renew=True)
    assert fresh.code == "222222"
    with pytest.raises(PairingError):
        svc.pair("111111", "tel", "proche-1")  # l'ancien code est mort
    assert svc.pair("222222", "tel", "proche-1").passenger_id == "alice"


def test_a_code_works_once_only():
    svc, _ = service()
    code = svc.issue("alice").code
    svc.pair(code, "tel-1", "proche-1")
    with pytest.raises(PairingError):
        svc.pair(code, "tel-2", "intrus")  # un code lu à haute voix ne peut pas être réutilisé par un autre


def test_a_link_opens_only_the_rides_of_its_own_passenger():
    svc, _ = service()
    svc.note_passenger("course-a", "alice")
    svc.note_passenger("course-b", "bob")
    token = svc.pair(svc.issue("alice").code, "tel", "proche-1").token
    assert svc.verify("course-a", token)
    assert not svc.verify("course-b", token)  # la course d'un autre passager
    assert not svc.verify("course-inconnue", token)
    assert not svc.verify("course-a", "autre-jeton-0123456789")
    assert not svc.verify("course-a", None)


def test_the_link_follows_the_passenger_to_every_new_ride_without_a_new_code():
    svc, _ = service()
    token = svc.pair(svc.issue("alice").code, "tel", "proche-1").token
    svc.note_passenger("matin", "alice")
    assert svc.verify("matin", token)
    svc.note_passenger("soir", "alice")  # une autre course, plus tard : aucun nouveau code
    assert svc.verify("soir", token)
    assert svc.active_rides(token) == ["matin", "soir"]


def test_active_rides_only_lists_rides_whose_passenger_is_connected():
    connected = {"matin"}
    svc, _ = service(is_active=lambda ride: ride in connected)
    token = svc.pair(svc.issue("alice").code, "tel", "proche-1").token
    svc.note_passenger("matin", "alice")
    svc.note_passenger("hier", "alice")
    assert svc.active_rides(token) == ["matin"]
    assert svc.active_rides("jeton-inconnu-0123456789") == []


def test_spaces_in_the_code_are_ignored_because_it_is_dictated_in_groups_of_three():
    svc, _ = service()
    code = svc.issue("alice").code
    assert svc.pair(f"{code[:3]} {code[3:]}", "tel", "proche-1").passenger_id == "alice"


def test_an_expired_code_is_refused_like_a_wrong_one():
    svc, clock = service()
    code = svc.issue("alice").code
    clock.advance(CODE_TTL_S + 1)
    with pytest.raises(PairingError) as expired:
        svc.pair(code, "tel", "proche-1")
    with pytest.raises(PairingError) as wrong:
        svc.pair("000000" if code != "000000" else "000001", "tel", "proche-1")
    assert expired.value.reason == wrong.value.reason == "invalid"  # même réponse : rien n'est révélé


def test_two_passengers_never_share_a_valid_code():
    sequence = iter(["123456", "123456", "654321"])
    svc, _ = service(generate=lambda: next(sequence))
    a = svc.issue("alice").code
    b = svc.issue("bob").code
    assert a == "123456" and b == "654321"
    assert svc.pair(b, "tel", "proche-1").passenger_id == "bob"


def test_too_many_wrong_codes_lock_the_client_out_even_for_the_right_code():
    svc, clock = service()
    good = svc.issue("alice").code
    wrong = "000000" if good != "000000" else "000001"
    for _ in range(MAX_FAILURES):
        with pytest.raises(PairingError) as err:
            svc.pair(wrong, "pirate", "x")
        assert err.value.reason == "invalid"
    with pytest.raises(PairingError) as locked:
        svc.pair(good, "pirate", "x")
    assert locked.value.reason == "rate_limited"
    clock.advance(FAILURE_WINDOW_S + 1)
    assert svc.pair(good, "pirate", "x").passenger_id == "alice"  # la fenêtre est passée


def test_guesses_spread_over_many_clients_are_stopped_by_the_global_limit():
    svc, _ = service()
    svc.issue("alice")
    refused = 0
    for i in range(200):
        try:
            svc.pair("999999" if i % 2 else "888888", f"ip-{i}", f"c-{i}")
        except PairingError as err:
            refused += err.reason == "rate_limited"
    assert refused > 100


def test_the_same_contact_pairing_again_replaces_its_own_link_only():
    svc, _ = service()
    old = svc.pair(svc.issue("alice").code, "tel", "proche-1").token
    other = svc.pair(svc.issue("alice").code, "tel", "proche-2").token
    new = svc.pair(svc.issue("alice").code, "tel", "proche-1").token  # ré-appariement (nouveau téléphone, etc.)
    svc.note_passenger("c", "alice")
    assert not svc.verify("c", old) and svc.verify("c", new) and svc.verify("c", other)
    assert len(svc.links_of("alice")) == 2


def test_a_passenger_has_at_most_max_links_contacts_and_a_refusal_keeps_existing_links():
    svc, _ = service()
    tokens = [svc.pair(svc.issue("alice").code, "tel", f"proche-{i}").token for i in range(MAX_LINKS)]
    with pytest.raises(PairingError):
        svc.pair(svc.issue("alice").code, "tel", "proche-de-trop")
    svc.note_passenger("c", "alice")
    assert all(svc.verify("c", t) for t in tokens)
    again = svc.pair(svc.issue("alice").code, "tel", "proche-0").token  # un proche déjà lié peut se ré-apparier
    assert svc.verify("c", again)


def test_revoking_cuts_every_token_and_kills_a_pending_code():
    svc, _ = service()
    code_a = svc.issue("alice").code
    t1 = svc.pair(code_a, "tel", "proche-1").token
    t2 = svc.pair(svc.issue("alice").code, "tel", "proche-2").token
    pending = svc.issue("alice").code
    svc.note_passenger("c", "alice")
    assert svc.revoke_all("alice") == 2
    assert not svc.verify("c", t1) and not svc.verify("c", t2)
    assert svc.authenticate(t1) is None
    with pytest.raises(PairingError):
        svc.pair(pending, "tel", "proche-3")  # le code encore valable ne rouvre pas la porte
    assert svc.revoke_all("alice") == 0


def test_a_contact_can_leave_the_link_and_the_passenger_is_not_affected():
    svc, _ = service()
    leaver = svc.pair(svc.issue("alice").code, "tel", "proche-1").token
    stayer = svc.pair(svc.issue("alice").code, "tel", "proche-2").token
    svc.note_passenger("c", "alice")
    assert svc.leave(leaver) is True
    assert svc.leave(leaver) is False  # déjà parti
    assert not svc.verify("c", leaver) and svc.verify("c", stayer)


def test_only_hashes_reach_the_store_and_a_link_survives_a_restart():
    store = MemoryStore()
    svc, clock = service(store=store)
    code = svc.issue("alice").code
    token = svc.pair(code, "tel", "proche-1", "Maman").token
    (record,) = store.load_links()
    assert code not in str(record) and token not in str(record)  # jamais en clair
    assert record.contact_name == "Maman" and record.revoked_at is None
    restarted = PairingService(store=store, clock=clock)
    assert restarted.restore() == 1
    restarted.note_passenger("c", "alice")
    assert restarted.verify("c", token)  # le proche lié le reste après un redémarrage
    restarted.revoke_all("alice")
    again = PairingService(store=store, clock=clock)
    assert again.restore() == 0  # le retrait aussi survit
    assert not again.verify("c", token)


# --------------------------------------------------------------------------- #
# Bout en bout
# --------------------------------------------------------------------------- #


def app_client(**kwargs):
    settings = dataclasses.replace(load_settings(), default_share_mode="always")
    return TestClient(create_app(settings=settings, **kwargs))


def join(client, role: str, ride: str, user: str | None = None, **extra):
    ws = client.websocket_connect("/ws")
    sock = ws.__enter__()
    sock.send_json(
        {"type": "join", "protocol_version": 1, "course_id": ride, "role": role, "user_id": user or f"u-{role}", **extra}
    )
    return ws, sock


def read_until(sock, wanted: str, limit: int = 12) -> dict:
    for _ in range(limit):
        msg = sock.receive_json()
        if msg["type"] == wanted:
            return msg
    raise AssertionError(f"pas de message {wanted}")


def link_contact(client, passenger_sock, contact_id: str = "proche-1", name: str | None = "Maman") -> str:
    passenger_sock.send_json({"type": "contact_code_request"})
    code = read_until(passenger_sock, "contact_code")["code"]
    body = {"code": f"{code[:3]} {code[3:]}", "contact_id": contact_id}
    if name:
        body["name"] = name
    response = client.post("/pairing", json=body)
    assert response.status_code == 200, response.text
    return response.json()["token"]


def test_pair_once_then_the_contact_follows_every_ride_of_the_passenger():
    with app_client(pairing=True) as client:
        pws, passenger = join(client, "passenger", "matin", "alice")
        assert passenger.receive_json()["type"] == "joined"
        passenger.send_json({"type": "contact_code_request"})
        code = read_until(passenger, "contact_code")
        assert len(code["code"]) == 6 and code["expires_in_s"] == 900

        response = client.post("/pairing", json={"code": code["code"], "contact_id": "proche-1", "name": "Maman"})
        assert response.status_code == 200 and set(response.json()) == {"token", "link_id"}
        token = response.json()["token"]
        spoken = read_until(passenger, "spoken")  # le passager aveugle ENTEND que son proche est lié
        assert spoken["phrase_id"] == "contact_paired"

        # Le proche demande « quelle course ? » : celle du passager, sans qu'on lui donne un identifiant.
        active = client.get("/links/active", headers={"X-Contact-Token": token})
        assert active.status_code == 200 and active.json() == {"rides": [{"course_id": "matin"}]}
        cws, contact = join(client, "trusted_contact", "matin", "proche-1", pair_token=token)
        assert contact.receive_json()["type"] == "joined"
        cws.__exit__(None, None, None)

        # Plus tard, NOUVELLE course du même passager : aucun nouveau code.
        pws.__exit__(None, None, None)
        pws2, passenger2 = join(client, "passenger", "soir", "alice")
        passenger2.receive_json()
        assert client.get("/links/active", headers={"X-Contact-Token": token}).json() == {"rides": [{"course_id": "soir"}]}
        cws2, contact2 = join(client, "trusted_contact", "soir", "proche-1", pair_token=token)
        assert contact2.receive_json()["type"] == "joined"
        cws2.__exit__(None, None, None)
        pws2.__exit__(None, None, None)


def test_a_contact_without_a_token_or_with_a_wrong_one_is_refused():
    with app_client(pairing=True) as client:
        pws, passenger = join(client, "passenger", "c1", "alice")
        passenger.receive_json()
        for extra in ({}, {"pair_token": "faux-jeton-0123456789"}):
            ws, sock = join(client, "trusted_contact", "c1", "intrus", **extra)
            error = sock.receive_json()
            assert error["type"] == "error" and error["code"] == "forbidden"
            with pytest.raises(WebSocketDisconnect):
                sock.receive_json()
            ws.__exit__(None, None, None)
        pws.__exit__(None, None, None)


def test_the_token_of_one_passenger_does_not_open_the_ride_of_another():
    with app_client(pairing=True) as client:
        aws, alice = join(client, "passenger", "course-alice", "alice")
        alice.receive_json()
        bws, bob = join(client, "passenger", "course-bob", "bob")
        bob.receive_json()
        token = link_contact(client, alice)
        ws, sock = join(client, "trusted_contact", "course-bob", "proche-1", pair_token=token)
        assert sock.receive_json()["code"] == "forbidden"
        ws.__exit__(None, None, None)
        assert client.get("/links/active", headers={"X-Contact-Token": token}).json() == {"rides": [{"course_id": "course-alice"}]}
        aws.__exit__(None, None, None)
        bws.__exit__(None, None, None)


def test_revoking_kicks_the_open_connection_blocks_rejoining_and_tells_the_passenger():
    with app_client(pairing=True) as client:
        pws, passenger = join(client, "passenger", "c1", "alice")
        passenger.receive_json()
        token = link_contact(client, passenger)
        cws, contact = join(client, "trusted_contact", "c1", "proche-1", pair_token=token)
        assert contact.receive_json()["type"] == "joined"

        passenger.send_json({"type": "contact_revoke"})
        assert read_until(passenger, "spoken")["phrase_id"] in ("contact_paired", "contact_revoked")
        with pytest.raises(WebSocketDisconnect):  # sa socket ouverte est coupée
            for _ in range(10):
                contact.receive_json()
        cws.__exit__(None, None, None)

        assert client.get("/links/active", headers={"X-Contact-Token": token}).status_code == 401
        ws, sock = join(client, "trusted_contact", "c1", "proche-1", pair_token=token)
        assert sock.receive_json()["code"] == "forbidden"
        ws.__exit__(None, None, None)
        pws.__exit__(None, None, None)


def test_the_passenger_hears_the_confirmation_of_the_revocation():
    with app_client(pairing=True) as client:
        pws, passenger = join(client, "passenger", "c1", "alice")
        passenger.receive_json()
        link_contact(client, passenger)
        passenger.send_json({"type": "contact_revoke"})
        seen = [read_until(passenger, "spoken")["phrase_id"] for _ in range(2)]
        assert seen == ["contact_paired", "contact_revoked"]
        pws.__exit__(None, None, None)


def test_the_contact_can_leave_the_link_himself():
    with app_client(pairing=True) as client:
        pws, passenger = join(client, "passenger", "c1", "alice")
        passenger.receive_json()
        token = link_contact(client, passenger)
        assert client.delete("/links", headers={"X-Contact-Token": token}).json() == {"left": True}
        assert client.get("/links/active", headers={"X-Contact-Token": token}).status_code == 401
        assert client.delete("/links", headers={"X-Contact-Token": token}).json() == {"left": False}
        pws.__exit__(None, None, None)


def test_only_the_passenger_can_ask_for_a_code_or_revoke_and_nobody_else_receives_the_code():
    with app_client(pairing=True) as client:
        pws, passenger = join(client, "passenger", "c1", "alice")
        passenger.receive_json()
        dws, driver = join(client, "driver", "c1")
        driver.receive_json()
        for forbidden in ("contact_code_request", "contact_revoke"):
            driver.send_json({"type": forbidden})
            assert driver.receive_json()["code"] == "forbidden"
        passenger.send_json({"type": "contact_code_request"})
        read_until(passenger, "contact_code")
        driver.send_json({"type": "nope"})
        seen = []
        while (msg := driver.receive_json())["type"] != "error":
            seen.append(msg["type"])
        assert "contact_code" not in seen  # jamais relayé au chauffeur
        dws.__exit__(None, None, None)
        pws.__exit__(None, None, None)


def test_wrong_codes_are_refused_then_rate_limited_over_http():
    with app_client(pairing=True) as client:
        body = {"code": "000000", "contact_id": "proche-1"}
        statuses = [client.post("/pairing", json=body).status_code for _ in range(MAX_FAILURES + 1)]
        assert statuses[:MAX_FAILURES] == [404] * MAX_FAILURES and statuses[-1] == 429
        assert client.post("/pairing", json={"code": "abc", "contact_id": "x"}).status_code in (404, 429)


def test_a_missing_or_unknown_token_is_unauthorised_on_the_rest_routes():
    with app_client(pairing=True) as client:
        assert client.get("/links/active").status_code == 401
        assert client.get("/links/active", headers={"X-Contact-Token": "inconnu-0123456789"}).status_code == 401


def test_a_link_survives_a_server_restart_through_the_store():
    store = MemoryStore()
    with app_client(pairing=True, store=store) as client:
        pws, passenger = join(client, "passenger", "c1", "alice")
        passenger.receive_json()
        token = link_contact(client, passenger)
        pws.__exit__(None, None, None)
    with app_client(pairing=True, store=store) as client:  # « redémarrage » : nouvelle application, même base
        pws, passenger = join(client, "passenger", "c2", "alice")
        passenger.receive_json()
        cws, contact = join(client, "trusted_contact", "c2", "proche-1", pair_token=token)
        assert contact.receive_json()["type"] == "joined"
        cws.__exit__(None, None, None)
        pws.__exit__(None, None, None)


def test_pairing_is_off_by_default_so_the_demo_with_a_fixed_course_still_works():
    with app_client() as client:
        ws, sock = join(client, "trusted_contact", "c1")
        assert sock.receive_json()["type"] == "joined"  # rien n'est exigé
        ws.__exit__(None, None, None)
        assert client.post("/pairing", json={"code": "123456", "contact_id": "x"}).status_code == 404
        assert client.get("/links/active", headers={"X-Contact-Token": "x" * 20}).status_code == 404
        pws, passenger = join(client, "passenger", "c1")
        passenger.receive_json()
        for message in ("contact_code_request", "contact_revoke"):
            passenger.send_json({"type": message})
            assert passenger.receive_json()["code"] == "forbidden"
        pws.__exit__(None, None, None)
