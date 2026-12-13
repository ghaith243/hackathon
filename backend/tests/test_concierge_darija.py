import json
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app import main
from app.agents.llm.fake import FakeLLM, final_text


@pytest.mark.parametrize(
    ("phrase", "destination", "response_type"),
    [("Clinique Pasteur", "pasteur", "ride_proposal"), ("el 3iyada", None, "guardian_question")],
)
def test_darija_request_reaches_concierge(monkeypatch, phrase, destination, response_type):
    draw = {"intention": "book_ride", "destination_id": destination, "heure": None,
            "manque": [] if destination else ["destination"]}

    class TestGateway(FakeLLM):
        async def aclose(self):
            pass

    gateway = TestGateway(default=final_text(json.dumps(draw)))
    monkeypatch.setattr(main, "load_gateway", lambda env: gateway)
    monkeypatch.setenv("RAFIK_STT_ENGINE", "off")
    monkeypatch.delenv("RAFIK_EMBEDDING_MODEL", raising=False)
    app = main.create_app()

    with TestClient(app) as client, client.websocket_connect("/ws") as passenger:
        passenger.send_json({"type": "join", "protocol_version": 1, "course_id": "c05",
                             "role": "passenger", "user_id": "test-passenger"})
        assert passenger.receive_json()["type"] == "joined"
        passenger.send_json({"type": "position", "lat": 36.8065, "lon": 10.1815,
                             "ts": datetime.now(timezone.utc).isoformat()})
        passenger.send_json({"type": "user_request", "modality": "text", "text": phrase})
        response = passenger.receive_json()

        assert response["type"] == response_type, response
        assert len(gateway.calls) == 3
        assert not app.state.rides.has("c05")
        if destination:
            assert response["dropoff"]["label"] == "Clinique Pasteur"
            assert response["proposal_id"]
        else:
            assert "Lequel voulez-vous ?" in response["text"]
            assert {choice["id"] for choice in response["choices"]} == {"pasteur", "taoufik", "none"}
