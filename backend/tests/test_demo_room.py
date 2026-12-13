"""Salle de contrôle de la démo : page, trajets, état de sûreté et interrupteur « couper l'IA »."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agents.demo_room import demo_room_router
from app.agents.llm.switch import AI_SWITCH


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(demo_room_router())
    return TestClient(app)


def test_page_is_served() -> None:
    r = _client().get("/salle")
    assert r.status_code == 200
    assert "Rafik — salle de contrôle" in r.text


def test_routes_give_planned_deviated_and_landmarks() -> None:
    g = _client().get("/salle/routes").json()
    assert len(g["planned"]) >= 2 and len(g["deviated"]) >= 2 and len(g["approach"]) >= 2
    assert g["pickup"] == g["planned"][0] and g["destination"] == g["planned"][-1]
    assert all({"name", "lat", "lon"} <= set(m) for m in g["landmarks"])


def test_cut_and_restore_the_ai() -> None:
    client = _client()
    try:
        assert client.post("/salle/ia", json={"on": False}).json() == {"on": False}
        assert AI_SWITCH.on is False
        assert client.get("/salle/etat/course-x").json()["ai_on"] is False
        assert client.post("/salle/ia", json={"on": True}).json() == {"on": True}
    finally:
        AI_SWITCH.set(True)  # ne jamais laisser l'IA coupée pour les autres tests


def test_ai_switch_rejects_unknown_fields() -> None:
    assert _client().post("/salle/ia", json={"on": False, "x": 1}).status_code == 422
    assert AI_SWITCH.on is True
