"""Page de suivi de la démo (carte, décisions, escalade) : lecture seule, active seulement avec la démo.

Lancer depuis backend/ :  python -m pytest tests/test_demo_watch.py
"""

from __future__ import annotations

import dataclasses

from fastapi.testclient import TestClient

from app.geo.demo import DemoOptions
from app.main import create_app
from app.safety.config import load_settings

SETTINGS = dataclasses.replace(load_settings(), default_share_mode="always")


def make(demo: DemoOptions | None = None) -> TestClient:
    return TestClient(create_app(demo=demo or DemoOptions(interval_s=0.01), safety=False, settings=SETTINGS))


def read_types(sock, wanted: set[str], limit: int = 60) -> list[dict]:
    seen = []
    for _ in range(limit):
        msg = sock.receive_json()
        seen.append(msg)
        if wanted <= {m["message"]["type"] for m in seen}:
            return seen
    raise AssertionError(f"types manquants : {wanted - {m['message']['type'] for m in seen}}")


def test_the_page_is_served_and_names_the_demo_scenarios():
    with make() as client:
        page = client.get("/demo/watch")
        assert page.status_code == 200 and "text/html" in page.headers["content-type"]
        for scenario in ("approach", "reset", "deviation", "breakdown", "shock"):
            assert f'data-s="{scenario}"' in page.text


def test_nothing_is_exposed_when_the_demo_is_disabled():
    with make(DemoOptions(enabled=False)) as client:
        assert client.get("/demo/watch").status_code == 404
        assert client.get("/demo/watch/route/c1").status_code == 404


def test_the_route_is_empty_before_the_course_exists_and_filled_after_a_trigger():
    with make() as client:
        assert client.get("/demo/watch/route/c1").json() == {"route": [], "state": None}
        client.post("/demo/c1/reset")
        data = client.get("/demo/watch/route/c1").json()
        assert len(data["route"]) > 10 and data["state"] == "in_progress"


def test_a_watcher_sees_the_state_and_the_vehicle_moving():
    with make() as client:
        with client.websocket_connect("/demo/watch/ws?ride_id=c1") as watcher:
            client.post("/demo/c1/reset")
            events = read_types(watcher, {"ride_state", "vehicle_position"})
        assert all(e["ride_id"] == "c1" for e in events)
        position = next(e for e in events if e["message"]["type"] == "vehicle_position")["message"]
        assert 36 < position["lat"] < 37 and 10 < position["lon"] < 11


def test_a_watcher_only_sees_its_own_ride():
    with make() as client:
        with client.websocket_connect("/demo/watch/ws?ride_id=autre") as watcher:
            client.post("/demo/c1/reset")
            with client.websocket_connect("/demo/watch/ws?ride_id=c1") as mine:
                read_types(mine, {"vehicle_position"})
            client.post("/demo/autre/reset")
            events = read_types(watcher, {"vehicle_position"})
        assert {e["ride_id"] for e in events} == {"autre"}


def test_free_text_of_the_passenger_never_reaches_the_watcher():
    with make() as client:
        with client.websocket_connect("/demo/watch/ws?ride_id=c1") as watcher:
            with client.websocket_connect("/ws") as passenger, client.websocket_connect("/ws") as driver:
                passenger.send_json({"type": "join", "protocol_version": 1, "course_id": "c1", "role": "passenger", "user_id": "p"})
                passenger.receive_json()
                driver.send_json({"type": "join", "protocol_version": 1, "course_id": "c1", "role": "driver", "user_id": "d"})
                driver.receive_json()
                passenger.send_json({"type": "user_request", "text": "SECRET-DESTINATION", "ts": "2026-12-13T10:00:00Z"})
                client.post("/demo/c1/reset")
                events = read_types(watcher, {"vehicle_position"})
        assert "SECRET-DESTINATION" not in str(events)
        assert {e["message"]["type"] for e in events} <= {
            "vehicle_position", "ride_state", "guardian_question", "trusted_alert", "escalation_update",
            "agent_trace", "spoken", "device_cue", "last_meter_guidance",
        }
