"""Le serveur tel qu'il tourne vraiment : `create_app(agents=True)` avec les VRAIS agents de B, le pipeline darija de C
et la plateforme de A. Seul Gemini est remplacé (faux LLM, ou LLM en panne).

Ces tests reproduisent les quatre défauts trouvés en jouant de faux téléphones contre le vrai serveur, invisibles des
autres tests (qui remplacent soit les agents, soit le LLM) :
1. le copilote du proche n'avait pas les outils du concierge (« Outil inconnu : comprendre_demande ») ;
2. sans Gemini (quota épuisé, HTTP 429), le passager ne pouvait plus commander (« reformulez ») ;
3. le texte libre du proche était relayé au passager et au chauffeur ;
4. la réponse du passager à une question de sûreté (« j'ai besoin d'aide ») était relayée au chauffeur.
"""

from __future__ import annotations

import dataclasses
import json
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app import main
from app.agents.llm.base import LLMUnavailableError
from app.agents.llm.fake import FakeLLM, final_text
from app.safety.config import load_settings

RIDE = "live-1"


class Gateway(FakeLLM):
    """Faux Gemini pour le pipeline de C : trois tirages identiques."""

    async def aclose(self) -> None:
        pass


class QuotaExhausted(Gateway):
    """Gemini qui répond HTTP 429 à chaque appel (quota épuisé), comme observé avec la vraie clé."""

    async def chat(self, messages, tools=()):
        raise LLMUnavailableError("Gemini indisponible après 2 tentative(s) : HTTP 429", status_code=429)


def draw(destination: str | None) -> str:
    return json.dumps({"intention": "book_ride", "destination_id": destination, "heure": None,
                       "manque": [] if destination else ["destination"]})


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    for name in ("LLM_PROVIDER", "LLM_API_KEY", "LLM_MODEL", "RAFIK_EMBEDDING_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("RAFIK_STT_ENGINE", "off")


@contextmanager
def live(monkeypatch, gateway: Gateway):
    monkeypatch.setattr(main, "load_gateway", lambda env: gateway)
    settings = dataclasses.replace(load_settings(), default_share_mode="always")
    with TestClient(main.create_app(settings=settings, agents=True)) as client, ExitStack() as stack:
        client.stack = stack
        yield client


def join(client, role: str):
    ws = client.stack.enter_context(client.websocket_connect("/ws"))
    ws.send_json({"type": "join", "protocol_version": 1, "course_id": RIDE, "role": role, "user_id": f"u-{role}"})
    assert ws.receive_json()["type"] == "joined"
    return ws


def position(ws) -> None:
    ws.send_json({"type": "position", "lat": 36.8065, "lon": 10.1815, "ts": datetime.now(timezone.utc).isoformat()})


def settle(client) -> None:
    client.portal.call(client.app.state.orchestrator.drain)
    client.portal.call(client.app.state.bus.drain)


def pending(ws) -> list[dict]:
    """Tout ce qui est déjà en route vers ce téléphone (sonde : un message invalide, sa réponse d'erreur ferme)."""
    ws.send_json({"type": "nope"})
    seen = []
    while (message := ws.receive_json()).get("code") != "invalid_message":
        seen.append(message)
    return seen


def of_type(messages: list[dict], type_: str) -> list[dict]:
    return [m for m in messages if m["type"] == type_]


def test_the_relative_orders_through_the_copilot_with_the_concierge_tools(monkeypatch) -> None:
    with live(monkeypatch, Gateway(default=final_text(draw("pasteur")))) as client:
        passenger, relative = join(client, "passenger"), join(client, "trusted_contact")
        position(passenger)

        relative.send_json({"type": "user_request", "modality": "text", "text": "commande-lui une course à Pasteur"})
        settle(client)

        [proposal] = of_type(pending(passenger), "ride_proposal")
        assert proposal["spoken_text"].startswith("Votre proche vous propose une course vers Clinique Pasteur")
        told = [m["text"] for m in of_type(pending(relative), "trusted_alert")]
        assert told and "indisponible" not in told[0]  # plus de « service indisponible » (outil inconnu)


def test_without_gemini_a_clear_destination_is_still_proposed_by_the_rules(monkeypatch) -> None:
    with live(monkeypatch, QuotaExhausted()) as client:
        passenger = join(client, "passenger")
        position(passenger)

        passenger.send_json({"type": "user_request", "modality": "text", "text": "Clinique Pasteur"})
        settle(client)

        proposals = of_type(pending(passenger), "ride_proposal")
        assert proposals, "sans Gemini, les règles doivent encore proposer la course (le passager confirme toujours)"
        assert proposals[0]["dropoff"]["label"] == "Clinique Pasteur"
        assert not client.app.state.rides.has(RIDE)  # rien n'est commandé sans le « oui »


def test_without_gemini_an_ambiguous_place_is_still_asked_back(monkeypatch) -> None:
    with live(monkeypatch, QuotaExhausted()) as client:
        passenger = join(client, "passenger")
        position(passenger)

        passenger.send_json({"type": "user_request", "modality": "text", "text": "نحب نمشي للعيادة"})
        settle(client)

        questions = [m for m in of_type(pending(passenger), "guardian_question") if m["question_id"].startswith("cq-")]
        assert questions and {"pasteur", "taoufik"} <= {choice["id"] for choice in questions[0]["choices"]}


def test_the_relative_free_text_is_never_relayed_to_the_passenger_nor_the_driver(monkeypatch) -> None:
    with live(monkeypatch, Gateway(default=final_text(draw("pasteur")))) as client:
        passenger, driver, relative = join(client, "passenger"), join(client, "driver"), join(client, "trusted_contact")

        relative.send_json({"type": "user_request", "modality": "text", "text": "dis-lui qu'il me doit 100 dinars"})
        settle(client)

        for ws in (passenger, driver):
            assert of_type(pending(ws), "user_request") == []


def test_the_passenger_safety_answer_is_never_relayed_to_the_driver(monkeypatch) -> None:
    with live(monkeypatch, Gateway(default=final_text(draw(None)))) as client:
        passenger, driver = join(client, "passenger"), join(client, "driver")

        passenger.send_json({"type": "passenger_answer", "question_id": "q-0-1", "choice_id": "help"})
        passenger.send_json({"type": "user_request", "modality": "text", "text": "non ça va pas", "reply_to": "q-0-1"})
        settle(client)

        received = pending(driver)
        assert of_type(received, "passenger_answer") == []
        assert [m for m in of_type(received, "user_request") if m.get("reply_to")] == []
