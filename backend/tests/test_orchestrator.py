"""Tests de l'orchestrateur et de la règle d'urgence.

Les événements de A (backend/app/core/events.py, branche feat/backend-core) sont imités ici :
l'orchestrateur ne lit que `type` et `ride_id` (et `distance_m` pour l'approche).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, ClassVar

import pytest

from app.agents.emergency import EmergencyRule, EmergencySignal, normalize
from app.agents.journal import AgentName
from app.agents.llm.base import LLMResponse, Message, ToolSpec
from app.agents.llm.fake import FakeLLM, final_text
from app.agents.orchestrator import Job, Orchestrator
from app.agents.shells import build_shells
from app.agents.trace import TraceEmitter
from app.protocol import AgentTrace, UserRequest, parse_server_message

COURSE = "course-demo-1"
AGENTS: tuple[AgentName, ...] = ("concierge", "guardian", "last_meter", "trusted_copilot")


# --------------------------------------------------------------------------- #
# Imitation du bus et des événements de A
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, kw_only=True)
class FakeEvent:
    type: ClassVar[str] = "event"
    ride_id: str


def event(kind: str, ride_id: str = COURSE, **fields: Any) -> FakeEvent:
    cls = type(f"Ev_{kind}", (FakeEvent,), {"type": kind, "__annotations__": {}})
    instance = cls(ride_id=ride_id)
    for key, value in fields.items():
        object.__setattr__(instance, key, value)
    return instance


class FakeBus:
    """Même interface que EventBus de A : subscribe(classe, callback async) -> désabonnement."""

    def __init__(self) -> None:
        self.subscribers: list[tuple[type, Callable[[Any], Awaitable[None]]]] = []

    def subscribe(self, event_type: type, callback: Callable[[Any], Awaitable[None]]) -> Callable[[], None]:
        entry = (event_type, callback)
        self.subscribers.append(entry)
        return lambda: self.subscribers.remove(entry)

    async def publish(self, ev: Any) -> None:
        for event_type, callback in list(self.subscribers):
            if isinstance(ev, event_type):
                await callback(ev)


# --------------------------------------------------------------------------- #
# Agents et LLM de test
# --------------------------------------------------------------------------- #


class RecordingWorker:
    def __init__(self, name: AgentName, gate: asyncio.Event | None = None, fail: bool = False) -> None:
        self.name = name
        self.jobs: list[Job] = []
        self.gate = gate
        self.fail = fail

    async def handle(self, job: Job) -> None:
        self.jobs.append(job)
        if self.gate is not None:
            await self.gate.wait()
        if self.fail:
            raise RuntimeError("agent en panne")


class ExplodingLLM:
    """Prouve qu'aucun appel au LLM n'a lieu : le moindre appel fait échouer le test."""

    provider = "explosif"
    model = "aucun"

    def __init__(self) -> None:
        self.calls = 0

    async def chat(self, messages: list[Message], tools: tuple[ToolSpec, ...] = ()) -> LLMResponse:
        self.calls += 1
        raise AssertionError("le LLM a été appelé")


class RecordingSink:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def __call__(self, course_id: str, text: str) -> None:
        self.sent.append((course_id, text))

    def traces(self) -> list[AgentTrace]:
        return [parse_server_message(text) for _, text in self.sent]


@dataclass
class Setup:
    orchestrator: Orchestrator
    workers: dict[AgentName, RecordingWorker]
    alarms: list[EmergencySignal] = field(default_factory=list)
    room: RecordingSink = field(default_factory=RecordingSink)


def build(gates: dict[AgentName, asyncio.Event] | None = None, fail: AgentName | None = None) -> Setup:
    gates = gates or {}
    workers = {name: RecordingWorker(name, gates.get(name), fail == name) for name in AGENTS}
    room = RecordingSink()
    alarms: list[EmergencySignal] = []

    async def on_emergency(signal: EmergencySignal) -> None:
        alarms.append(signal)

    orchestrator = Orchestrator(
        workers=workers, emergency=EmergencyRule(), on_emergency=on_emergency, trace=TraceEmitter(room)
    )
    return Setup(orchestrator, workers, alarms, room)


def text_request(text: str) -> UserRequest:
    return UserRequest(modality="text", text=text)


def received(setup: Setup) -> dict[AgentName, list[str]]:
    return {name: [job.kind for job in w.jobs] for name, w in setup.workers.items() if w.jobs}


def run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------------- #
# Routage : chaque entrée arrive au bon agent, et à lui seul
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "kind", ["route_deviation", "destination_moving_away", "prolonged_stop", "shock_suspected", "driver_declared"]
)
def test_guardian_events_reach_the_guardian_only(kind: str) -> None:
    setup = build()
    bus = FakeBus()

    async def scenario() -> None:
        setup.orchestrator.attach(bus, FakeEvent)
        await bus.publish(event(kind))
        await setup.orchestrator.drain()

    run(scenario())

    assert received(setup) == {"guardian": [kind]}
    assert setup.workers["guardian"].jobs[0].course_id == COURSE


@pytest.mark.parametrize("modality", ["text", "voice"])
def test_passenger_requests_reach_the_concierge(modality: str) -> None:
    setup = build()
    message = (
        text_request("Je veux aller à la gare")
        if modality == "text"
        else UserRequest(modality="voice", audio_b64="UklGRg==", audio_format="m4a")
    )

    async def scenario() -> None:
        await setup.orchestrator.handle_message(COURSE, "passenger", message)
        await setup.orchestrator.drain()

    run(scenario())

    assert received(setup) == {"concierge": ["user_request"]}
    assert setup.workers["concierge"].jobs[0].payload is message


def test_trusted_contact_messages_reach_the_copilot() -> None:
    setup = build()

    async def scenario() -> None:
        await setup.orchestrator.handle_message(COURSE, "trusted_contact", text_request("Où est Sami ?"))
        await setup.orchestrator.drain()

    run(scenario())

    assert received(setup) == {"trusted_copilot": ["user_request"]}


def test_driver_approach_under_50_m_reaches_the_last_meter_agent() -> None:
    setup = build()

    async def scenario() -> None:
        await setup.orchestrator.handle_event(event("driver_approaching", distance_m=120.0))
        await setup.orchestrator.handle_event(event("driver_approaching", distance_m=30.0))
        await setup.orchestrator.drain()

    run(scenario())

    assert received(setup) == {"last_meter": ["driver_approaching"]}


def test_unrouted_inputs_reach_no_agent_and_are_traced() -> None:
    setup = build()

    async def scenario() -> None:
        await setup.orchestrator.handle_event(event("ride_state_changed"))
        await setup.orchestrator.handle_message(COURSE, "driver", text_request("Je suis en bas"))
        await setup.orchestrator.drain()

    run(scenario())

    assert received(setup) == {}
    assert [t.action for t in setup.room.traces()] == ["ignored", "ignored"]


def test_routing_decision_is_traced_by_the_orchestrator() -> None:
    setup = build()

    async def scenario() -> None:
        await setup.orchestrator.handle_event(event("prolonged_stop"))
        await setup.orchestrator.drain()

    run(scenario())

    [trace] = setup.room.traces()
    assert (trace.agent, trace.action) == ("orchestrator", "route")
    assert "prolonged_stop" in trace.result and "guardian" in trace.result


# --------------------------------------------------------------------------- #
# Urgence : alerte immédiate, sans agent ni LLM
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "text",
    ["Aidez-moi !", "au secours", "À l'aide", "c'est une URGENCE", "3AWNOUNI", "ya 3bed rabbi", "عاونوني", "help"],
)
def test_help_keywords_raise_the_alarm_without_any_llm_call(text: str) -> None:
    llm = ExplodingLLM()
    room = RecordingSink()
    alarms: list[EmergencySignal] = []

    async def on_emergency(signal: EmergencySignal) -> None:
        alarms.append(signal)

    orchestrator = Orchestrator(
        workers=build_shells(llm, TraceEmitter(room)),
        emergency=EmergencyRule(),
        on_emergency=on_emergency,
        trace=TraceEmitter(room),
    )

    async def scenario() -> None:
        await orchestrator.handle_message(COURSE, "passenger", text_request(text))
        await orchestrator.drain()

    run(scenario())

    assert [(a.course_id, a.kind) for a in alarms] == [(COURSE, "help_keyword")]
    assert llm.calls == 0
    [trace] = room.traces()
    assert (trace.agent, trace.action) == ("emergency_rule", "emergency")
    # Texte écrit par le code : les mots du passager ne partent pas à toute la course.
    assert trace.result == "help_keyword (message:user_request) -> superviseur"


def test_distress_event_raises_the_alarm_and_reaches_no_agent() -> None:
    setup = build()

    async def scenario() -> None:
        await setup.orchestrator.handle_event(event("distress_received"))
        await setup.orchestrator.drain()

    run(scenario())

    assert [a.kind for a in setup.alarms] == ["distress"]
    assert received(setup) == {}


def test_emergency_message_type_raises_the_alarm() -> None:
    @dataclass(frozen=True)
    class EmergencyButton:  # nom du futur message du contrat, à confirmer avec A
        type: str = "emergency_button"

    setup = build()

    async def scenario() -> None:
        await setup.orchestrator.handle_message(COURSE, "passenger", EmergencyButton())
        await setup.orchestrator.drain()

    run(scenario())

    assert [a.kind for a in setup.alarms] == ["panic_button"]


def test_emergency_bypasses_a_busy_agent() -> None:
    gate = asyncio.Event()
    setup = build(gates={"concierge": gate})

    async def scenario() -> int:
        await setup.orchestrator.handle_message(COURSE, "passenger", text_request("Je veux aller à Carthage"))
        await asyncio.sleep(0)
        await setup.orchestrator.handle_message(COURSE, "passenger", text_request("aidez moi"))
        await asyncio.sleep(0)
        alarms_while_busy = len(setup.alarms)
        gate.set()
        await setup.orchestrator.drain()
        return alarms_while_busy

    assert run(scenario()) == 1  # l'alerte est partie pendant que le concierge travaillait


def test_ordinary_request_does_not_raise_the_alarm() -> None:
    setup = build()

    async def scenario() -> None:
        await setup.orchestrator.handle_message(COURSE, "passenger", text_request("Je veux aller à la gare de Tunis"))
        await setup.orchestrator.drain()

    run(scenario())

    assert setup.alarms == []
    assert received(setup) == {"concierge": ["user_request"]}


def test_failing_alarm_callback_never_breaks_the_orchestrator() -> None:
    async def broken(signal: EmergencySignal) -> None:
        raise RuntimeError("superviseur indisponible")

    room = RecordingSink()
    orchestrator = Orchestrator(
        workers={}, emergency=EmergencyRule(), on_emergency=broken, trace=TraceEmitter(room)
    )

    async def scenario() -> None:
        await orchestrator.handle_message(COURSE, "passenger", text_request("urgence"))
        await orchestrator.drain()

    run(scenario())

    assert room.traces()[0].action == "emergency"


def test_normalize_strips_accents_case_and_punctuation() -> None:
    assert normalize("  À L'AIDE !! ") == "a l aide"
    assert normalize("3awnouni") == "3awnouni"  # chiffres arabizi conservés


@pytest.mark.parametrize(
    "text",
    ["عاو\u200cنوني", "\u200fعاونوني\u200f", "3aw\u00adnouni", "au\u200b secours"],
)
def test_invisible_characters_do_not_hide_a_keyword(text: str) -> None:
    assert EmergencyRule().has_help_keyword(text)


# --------------------------------------------------------------------------- #
# Une seule exécution à la fois par (course, agent, type)
# --------------------------------------------------------------------------- #


def test_duplicate_event_is_dropped_while_the_agent_runs() -> None:
    gate = asyncio.Event()
    setup = build(gates={"guardian": gate})

    async def scenario() -> None:
        await setup.orchestrator.handle_event(event("route_deviation"))
        await asyncio.sleep(0)
        await setup.orchestrator.handle_event(event("route_deviation"))  # doublon pendant le traitement
        gate.set()
        await setup.orchestrator.drain()
        await setup.orchestrator.handle_event(event("route_deviation"))  # nouvel épisode : accepté
        await setup.orchestrator.drain()

    run(scenario())

    assert received(setup) == {"guardian": ["route_deviation", "route_deviation"]}
    assert "ignored" in [t.action for t in setup.room.traces()]


def test_other_event_types_and_other_courses_are_not_blocked() -> None:
    gate = asyncio.Event()
    setup = build(gates={"guardian": gate})

    async def scenario() -> None:
        await setup.orchestrator.handle_event(event("route_deviation"))
        await setup.orchestrator.handle_event(event("prolonged_stop"))
        await setup.orchestrator.handle_event(event("route_deviation", ride_id="course-2"))
        await asyncio.sleep(0)
        gate.set()
        await setup.orchestrator.drain()

    run(scenario())

    jobs = [(j.course_id, j.kind) for j in setup.workers["guardian"].jobs]
    assert sorted(jobs) == [("course-2", "route_deviation"), (COURSE, "prolonged_stop"), (COURSE, "route_deviation")]


def test_passenger_messages_are_never_lost_latest_one_is_handled_next() -> None:
    gate = asyncio.Event()
    setup = build(gates={"concierge": gate})
    first, second, third = text_request("gare"), text_request("non, aéroport"), text_request("plutôt Carthage")

    async def scenario() -> None:
        await setup.orchestrator.handle_message(COURSE, "passenger", first)
        await asyncio.sleep(0)
        await setup.orchestrator.handle_message(COURSE, "passenger", second)
        await setup.orchestrator.handle_message(COURSE, "passenger", third)
        gate.set()
        await setup.orchestrator.drain()

    run(scenario())

    assert [job.payload for job in setup.workers["concierge"].jobs] == [first, third]


def test_failing_agent_does_not_block_the_next_job() -> None:
    setup = build(fail="guardian")

    async def scenario() -> None:
        await setup.orchestrator.handle_event(event("route_deviation"))
        await setup.orchestrator.drain()
        await setup.orchestrator.handle_event(event("route_deviation"))
        await setup.orchestrator.drain()

    run(scenario())

    assert len(setup.workers["guardian"].jobs) == 2


def test_handle_message_returns_before_the_agent_finishes() -> None:
    gate = asyncio.Event()
    setup = build(gates={"concierge": gate})

    async def scenario() -> None:
        # Le WebSocket ne doit jamais attendre un agent : handle_message rend la main tout de suite.
        await asyncio.wait_for(
            setup.orchestrator.handle_message(COURSE, "passenger", text_request("gare")), timeout=0.5
        )
        gate.set()
        await setup.orchestrator.drain()

    run(scenario())


# --------------------------------------------------------------------------- #
# Coquilles d'agents
# --------------------------------------------------------------------------- #


def test_shell_agents_use_the_llm_and_write_a_trace() -> None:
    room = RecordingSink()
    llm = FakeLLM(default=final_text("Bien reçu."))

    async def no_alarm(signal: EmergencySignal) -> None:
        raise AssertionError("aucune alerte attendue")

    orchestrator = Orchestrator(
        workers=build_shells(llm, TraceEmitter(room)),
        emergency=EmergencyRule(),
        on_emergency=no_alarm,
        trace=TraceEmitter(room),
    )

    async def scenario() -> None:
        await orchestrator.handle_event(event("shock_suspected"))
        await orchestrator.drain()

    run(scenario())

    traces = room.traces()
    assert [(t.agent, t.action) for t in traces] == [("orchestrator", "route"), ("guardian", "shell")]
    assert len(llm.calls) == 1
    assert set(build_shells(llm, TraceEmitter(None))) == set(AGENTS)


# --------------------------------------------------------------------------- #
# Défauts trouvés en relecture
# --------------------------------------------------------------------------- #


class StallingSink(RecordingSink):
    """Salle dont l'envoi bloque (téléphone qui ne lit plus son WebSocket)."""

    def __init__(self) -> None:
        super().__init__()
        self.release = asyncio.Event()

    async def __call__(self, course_id: str, text: str) -> None:
        await self.release.wait()
        await super().__call__(course_id, text)


def test_alarm_never_waits_for_a_stalled_trace() -> None:
    room = StallingSink()
    alarms: list[EmergencySignal] = []

    async def on_emergency(signal: EmergencySignal) -> None:
        alarms.append(signal)

    orchestrator = Orchestrator(
        workers={}, emergency=EmergencyRule(), on_emergency=on_emergency, trace=TraceEmitter(room)
    )

    async def scenario() -> int:
        await asyncio.wait_for(
            orchestrator.handle_message(COURSE, "passenger", text_request("au secours")), timeout=0.5
        )
        await asyncio.sleep(0.01)
        sent_before_trace = len(alarms)
        room.release.set()
        await orchestrator.drain()
        return sent_before_trace

    assert run(scenario()) == 1


def test_alarm_survives_the_cancellation_of_the_caller() -> None:
    room = StallingSink()
    alarms: list[EmergencySignal] = []

    async def on_emergency(signal: EmergencySignal) -> None:
        alarms.append(signal)

    orchestrator = Orchestrator(
        workers={}, emergency=EmergencyRule(), on_emergency=on_emergency, trace=TraceEmitter(room)
    )

    async def scenario() -> None:
        caller = asyncio.create_task(orchestrator.handle_message(COURSE, "passenger", text_request("urgence")))
        await asyncio.sleep(0)
        caller.cancel()  # le WebSocket du passager se ferme
        await asyncio.gather(caller, return_exceptions=True)
        room.release.set()
        await orchestrator.drain()

    run(scenario())

    assert [a.kind for a in alarms] == ["help_keyword"]


def test_cancelled_caller_never_leaves_a_stuck_key() -> None:
    room = StallingSink()
    setup = build()
    orchestrator = Orchestrator(
        workers=setup.workers, emergency=EmergencyRule(), on_emergency=lambda s: asyncio.sleep(0),
        trace=TraceEmitter(room),
    )

    async def scenario() -> None:
        caller = asyncio.create_task(orchestrator.handle_event(event("route_deviation")))
        await asyncio.sleep(0)
        caller.cancel()  # la tâche du bus est annulée pendant l'envoi de la trace
        await asyncio.gather(caller, return_exceptions=True)
        room.release.set()
        await orchestrator.drain()
        await orchestrator.handle_event(event("route_deviation"))
        await orchestrator.drain()

    run(scenario())

    assert len(setup.workers["guardian"].jobs) >= 1  # le gardien n'est pas désactivé pour cette course
