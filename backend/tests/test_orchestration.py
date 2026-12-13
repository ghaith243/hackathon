"""Orchestrateur branché dans l'application (A) : routage, urgences sans doublon, pannes d'agent ou de LLM.

Lancer depuis backend/ :  python -m pytest tests/test_orchestration.py
Les agents de B sont remplacés par des agents « enregistreurs » : on teste le CÂBLAGE, pas la logique des agents.
"""

from __future__ import annotations

import asyncio
import dataclasses
import time
from contextlib import ExitStack, contextmanager

import pytest
from fastapi.testclient import TestClient

from app.agents.llm.factory import LLMConfigError
from app.agents.orchestrator import Job
from app.core.events import DistressReceivedEvent, Event, RouteDeviationEvent
from app.main import create_app
from app.safety.config import load_settings


class Recorder:
    """Agent de test : retient les jobs reçus. `fail` : lève à chaque job (agent en panne)."""

    def __init__(self, name: str, *, fail: bool = False, hang: bool = False) -> None:
        self.name = name
        self.jobs: list[Job] = []
        self._fail, self._hang = fail, hang

    async def handle(self, job: Job) -> None:
        self.jobs.append(job)
        if self._fail:
            raise RuntimeError("agent en panne")
        if self._hang:
            await asyncio.sleep(3600)


def agents(**overrides):
    out = {n: Recorder(n) for n in ("concierge", "guardian", "last_meter", "trusted_copilot")}
    out.update(overrides)
    return out


@pytest.fixture(autouse=True)
def _no_llm_env(monkeypatch):
    for name in ("LLM_PROVIDER", "LLM_API_KEY", "LLM_MODEL"):
        monkeypatch.delenv(name, raising=False)  # les tests ne dépendent jamais du .env de la machine


@contextmanager
def live(*, workers=None, mode="always", **kwargs):
    settings = dataclasses.replace(load_settings(), default_share_mode=mode)
    kwargs.setdefault("agents", True)
    with TestClient(create_app(settings=settings, workers=workers, **kwargs)) as client:
        client.stack = ExitStack()
        client.events = []

        async def collect(event):
            client.events.append(event)

        client.app.state.bus.subscribe(Event, collect)
        try:
            yield client
        finally:
            client.stack.close()


def join(client, role: str, ride: str = "o1"):
    ws = client.stack.enter_context(client.websocket_connect("/ws"))
    ws.send_json({"type": "join", "protocol_version": 1, "course_id": ride, "role": role, "user_id": f"u-{role}"})
    assert ws.receive_json()["type"] == "joined"
    return ws


def probe(ws) -> list[dict]:
    """Tout ce qui précède l'erreur de sonde est ce qui était déjà en route vers ce téléphone."""
    ws.send_json({"type": "nope"})
    seen = []
    while (msg := ws.receive_json())["type"] != "error":
        seen.append(msg)
    return seen


def settle(client) -> None:
    """Attend la fin des agents lancés et des événements du bus."""
    client.portal.call(client.app.state.orchestrator.drain)
    client.portal.call(client.app.state.bus.drain)


def say(ws, text: str = "emmène-moi à la gare") -> None:
    ws.send_json({"type": "user_request", "modality": "text", "text": text})


# --------------------------------------------------------------------------- #
# Activation
# --------------------------------------------------------------------------- #


def test_by_default_only_the_concierge_is_wired_and_only_for_the_passenger():
    with TestClient(create_app()) as client:
        assert sorted(client.app.state.orchestrator._workers) == ["concierge"]
        assert client.app.state.orchestration is None


def test_agents_on_builds_one_orchestrator_with_the_four_agents_even_without_any_key(monkeypatch):
    # sans `workers` : les VRAIS agents de B (concierge sur le pipeline de C, gardien, dernier mètre, copilote)
    monkeypatch.delenv("LLM_PROVIDER", raising=False)  # comme un .env qui n'en parle pas : faux LLM, pas de crash
    with live(workers={}) as client:  # coquilles de B + faux LLM : aucune clé, aucun réseau
        assert client.app.state.orchestrator is not None
        assert sorted(client.app.state.orchestrator._workers) == ["concierge", "guardian", "last_meter", "trusted_copilot"]


def test_an_incomplete_llm_configuration_fails_loudly_at_startup_without_leaking_anything(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    with pytest.raises(LLMConfigError) as err:
        create_app(agents=True)
    assert "LLM_API_KEY" in str(err.value)  # jamais de bascule silencieuse vers le faux LLM


# --------------------------------------------------------------------------- #
# Routage des messages (rôle de la CONNEXION)
# --------------------------------------------------------------------------- #


def test_a_passenger_request_reaches_the_concierge_and_a_contact_request_the_copilot():
    workers = agents()
    with live(workers=workers) as client:
        passenger, contact = join(client, "passenger"), join(client, "trusted_contact")
        say(passenger)
        probe(passenger)
        say(contact, "commande une course pour elle")
        probe(contact)
        settle(client)
    assert [j.kind for j in workers["concierge"].jobs] == ["user_request"]
    assert workers["concierge"].jobs[0].sender_role == "passenger"
    assert [j.sender_role for j in workers["trusted_copilot"].jobs] == ["trusted_contact"]


def test_the_yes_of_the_passenger_goes_to_the_concierge():
    workers = agents()
    with live(workers=workers) as client:
        passenger = join(client, "passenger")
        passenger.send_json({"type": "ride_confirm", "proposal_id": "p1", "accepted": True})
        probe(passenger)
        settle(client)
    assert [j.kind for j in workers["concierge"].jobs] == ["ride_confirm"]


def test_a_driver_cannot_pretend_to_be_the_passenger_the_connection_role_decides():
    workers = agents()
    with live(workers=workers) as client:
        driver = join(client, "driver")
        driver.send_json({"type": "user_request", "modality": "text", "text": "bonjour", "sender_role": "passenger"})
        probe(driver)
        settle(client)
    assert workers["concierge"].jobs == []  # ce n'est pas le passager qui parle


def test_an_answer_to_a_concierge_question_goes_to_the_concierge_and_another_one_does_not():
    workers = agents()
    with live(workers=workers) as client:
        passenger = join(client, "passenger")
        passenger.send_json({"type": "passenger_answer", "question_id": "cq-1", "choice_id": "oui"})
        passenger.send_json({"type": "passenger_answer", "question_id": "q-autre", "choice_id": "ok"})
        probe(passenger)
        settle(client)
    assert [j.payload.question_id for j in workers["concierge"].jobs] == ["cq-1"]  # l'autre est celle du gardien


def test_messages_the_orchestrator_cannot_route_are_never_sent_to_it():
    workers = agents()
    with live(workers=workers) as client:
        passenger = join(client, "passenger")
        passenger.send_json({"type": "position", "lat": 36.8, "lon": 10.18, "ts": "2026-12-13T09:41:07Z"})
        passenger.send_json({"type": "impact_hint", "magnitude_g": 1.0, "ts": "2026-12-13T09:41:08Z"})
        probe(passenger)
        settle(client)
        assert not any(w.jobs for w in workers.values())
        assert [m for m in probe(passenger) if m["type"] == "agent_trace"] == []  # pas de bruit de trace non plus


# --------------------------------------------------------------------------- #
# Routage des événements du bus
# --------------------------------------------------------------------------- #


def test_a_bus_event_reaches_the_guardian():
    workers = agents()
    with live(workers=workers, safety=False) as client:
        join(client, "passenger")
        client.portal.call(lambda: client.app.state.bus.publish(RouteDeviationEvent(ride_id="o1", lat=36.8, lon=10.2, distance_m=350.0)))
        settle(client)
    assert [j.kind for j in workers["guardian"].jobs] == ["route_deviation"]


# --------------------------------------------------------------------------- #
# Urgences : une seule escalade, jamais de fuite
# --------------------------------------------------------------------------- #


def distress_events(client) -> list:
    return [e for e in client.events if isinstance(e, DistressReceivedEvent)]


def test_a_help_keyword_from_the_passenger_escalates_exactly_once():
    with live(workers=agents()) as client:
        passenger = join(client, "passenger")
        say(passenger, "au secours")
        probe(passenger)
        settle(client)
        assert len(distress_events(client)) == 1  # le garde l'a publiée ; l'orchestrateur ne la double pas
        assert len(client.app.state.operator.incidents()) == 1


def test_the_button_distress_escalates_exactly_once_with_agents_on():
    with live(workers=agents()) as client:
        passenger = join(client, "passenger")
        passenger.send_json({"type": "distress"})
        probe(passenger)
        settle(client)
        assert len(distress_events(client)) == 1 and len(client.app.state.operator.incidents()) == 1


def test_a_silent_distress_never_shows_up_at_the_driver_nor_in_the_passenger_traces():
    with live(workers=agents()) as client:
        passenger, driver, contact = join(client, "passenger"), join(client, "driver"), join(client, "trusted_contact")
        passenger.send_json({"type": "distress"})
        probe(passenger)
        settle(client)
        driver_msgs = [m for m in probe(driver) if m["type"] not in ("escalation_update",)]
        assert not any("emergency" in str(m) or m["type"] in ("trusted_alert", "guardian_question") for m in driver_msgs)
        passenger_traces = [m for m in probe(passenger) if m["type"] == "agent_trace"]
        assert not any(m.get("agent") == "emergency_rule" for m in passenger_traces)
        contact_msgs = probe(contact)
        assert any(m["type"] == "trusted_alert" for m in contact_msgs)
        assert any(m["type"] == "agent_trace" and m.get("agent") == "emergency_rule" for m in contact_msgs)  # le proche seul


def test_a_help_keyword_from_the_driver_is_escalated_too_safer_to_raise_a_false_alarm():
    with live(workers=agents()) as client:
        driver = join(client, "driver")
        say(driver, "au secours")
        probe(driver)
        settle(client)
        assert len(distress_events(client)) == 1


def test_an_ordinary_driver_message_is_no_emergency():
    with live(workers=agents()) as client:
        driver = join(client, "driver")
        say(driver, "je suis devant la gare")
        probe(driver)
        settle(client)
        assert distress_events(client) == []


# --------------------------------------------------------------------------- #
# Pannes : la sûreté ne dépend ni d'un agent ni du LLM
# --------------------------------------------------------------------------- #


def test_a_crashing_agent_never_breaks_the_websocket_nor_the_alerts():
    workers = agents(concierge=Recorder("concierge", fail=True))
    with live(workers=workers) as client:
        passenger = join(client, "passenger")
        say(passenger)
        probe(passenger)
        say(passenger, "au secours")  # l'urgence passe quand même
        probe(passenger)
        settle(client)
        assert len(workers["concierge"].jobs) == 1 and len(distress_events(client)) == 1
        assert probe(passenger) == []  # la connexion vit toujours


def test_an_agent_that_never_answers_never_blocks_the_websocket_nor_the_escalation():
    workers = agents(concierge=Recorder("concierge", hang=True))
    with live(workers=workers) as client:
        passenger = join(client, "passenger")
        say(passenger)  # l'agent s'endort pour une heure
        started = time.monotonic()
        probe(passenger)  # le WebSocket répond sans l'attendre
        passenger.send_json({"type": "distress"})
        probe(passenger)
        assert time.monotonic() - started < 5
        client.portal.call(client.app.state.bus.drain)
        assert len(distress_events(client)) == 1 and len(client.app.state.operator.incidents()) == 1


def test_default_agents_are_the_real_ones_and_the_concierge_answers_the_passenger():
    with live() as client:  # aucune injection : vrais agents de B, pipeline darija de C, faux LLM
        passenger = join(client, "passenger")
        say(passenger, "el 3iyada")
        seen = probe(passenger)
        settle(client)
        seen += probe(passenger)
        assert any(m["type"] == "agent_trace" and m["action"] == "route" for m in seen)  # décision de routage visible
        assert any(m["type"] == "guardian_question" and m["question_id"].startswith("cq-") for m in seen)  # le concierge répond


def test_the_trace_of_a_routing_decision_does_not_leak_the_passenger_text():
    with live(workers=agents()) as client:
        passenger, driver = join(client, "passenger"), join(client, "driver")
        say(passenger, "emmène-moi chez 12 rue Mohamed V")
        probe(passenger)
        settle(client)
        traces = [m for m in probe(driver) + probe(passenger) if m["type"] == "agent_trace"]
        assert traces and "Mohamed" not in str(traces)  # le texte relayé est le contrat ; la TRACE, elle, n'en recopie rien
