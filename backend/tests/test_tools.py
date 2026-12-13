"""Tests de la passerelle d'outils : validation, droits, outils sensibles, journal et trace."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from typing import Any

import pytest
from pydantic import BaseModel

from app.agents.journal import Authorization, DecisionJournal
from app.agents.llm.base import Message, ToolCall
from app.agents.llm.fake import FakeLLM, tool_call
from app.agents.tools import SENSITIVE_TOOLS, Tool, ToolArgs, ToolContext, ToolRegistry
from app.agents.trace import TraceEmitter
from app.protocol import AgentTrace, parse_server_message

COURSE = "course-demo-1"
GUARDIAN = ToolContext(course_id=COURSE, agent="guardian")


# --------------------------------------------------------------------------- #
# Outils de test
# --------------------------------------------------------------------------- #


class EtatCourseArgs(ToolArgs):
    course_id: str


class AlerterProcheArgs(ToolArgs):
    niveau: str
    lat: float
    lon: float


class VideArgs(ToolArgs):
    pass


class RecordingSink:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def __call__(self, course_id: str, text: str) -> None:
        self.sent.append((course_id, text))

    def traces(self) -> list[AgentTrace]:
        return [parse_server_message(text) for _, text in self.sent]  # valide contre le contrat


class Spy:
    """Fonction d'outil qui note ses appels."""

    def __init__(self, result: Mapping[str, Any] | None = None) -> None:
        self.calls: list[ToolArgs] = []
        self.result = result or {"etat": "in_progress"}

    async def __call__(self, ctx: ToolContext, args: ToolArgs) -> Mapping[str, Any]:
        self.calls.append(args)
        return self.result


def build(
    sink: RecordingSink | None = None, passenger: RecordingSink | None = None
) -> tuple[ToolRegistry, DecisionJournal, dict[str, Spy]]:
    journal = DecisionJournal()
    registry = ToolRegistry(journal=journal, trace=TraceEmitter(sink, passenger_sink=passenger))
    spies = {"etat_course": Spy(), "alerter_proche": Spy({"envoye": True})}
    registry.register(
        Tool(
            name="etat_course",
            description="Donne l'état de la course.",
            args_model=EtatCourseArgs,
            fn=spies["etat_course"],
            allowed_agents=frozenset({"guardian", "trusted_copilot"}),
        )
    )
    registry.register(
        Tool(
            name="alerter_proche",
            description="Alerte le proche de confiance.",
            args_model=AlerterProcheArgs,
            fn=spies["alerter_proche"],
            allowed_agents=frozenset({"guardian"}),
        )
    )
    return registry, journal, spies


def call(name: str, **arguments: Any) -> ToolCall:
    return ToolCall(id=f"c-{name}", name=name, arguments=arguments)


def run(coro):
    return asyncio.run(coro)


ALERTE = {"niveau": "critical", "lat": 36.81, "lon": 10.19}


# --------------------------------------------------------------------------- #
# Demandés : argument invalide, appel valide
# --------------------------------------------------------------------------- #


def test_invalid_argument_is_refused_cleanly_and_returned_to_the_llm() -> None:
    sink = RecordingSink()
    registry, journal, spies = build(sink)

    outcome = run(registry.execute(GUARDIAN, call("etat_course", identifiant="C42"), reason="je vérifie"))

    assert outcome.status == "invalid_args"
    assert spies["etat_course"].calls == []  # l'outil n'a pas été exécuté
    assert "course_id" in json.dumps(outcome.observation)  # le LLM sait quoi corriger
    assert "C42" not in json.dumps(outcome.observation)  # sans recopier la valeur reçue
    assert outcome.to_message().role == "tool"
    assert journal.entries()[-1].status == "invalid_args"
    assert sink.traces()[-1].action == "observation"


def test_valid_call_is_journaled_and_traced() -> None:
    sink = RecordingSink()
    registry, journal, _ = build(sink)

    outcome = run(registry.execute(GUARDIAN, call("etat_course", course_id="C42"), reason="Arrêt prolongé"))

    assert outcome.status == "ok"
    assert outcome.observation == {"status": "ok", "result": {"etat": "in_progress"}}
    [entry] = journal.entries()
    assert (entry.command.agent, entry.command.tool) == ("guardian", "etat_course")
    assert entry.command.arguments == {"course_id": "C42"}
    assert entry.command.reason == "Arrêt prolongé"
    assert entry.result == {"etat": "in_progress"}
    assert entry.command.requested_at.tzinfo is not None
    traces = sink.traces()
    assert [t.action for t in traces] == ["tool_call", "observation"]
    assert all(t.agent == "guardian" and t.type == "agent_trace" for t in traces)
    assert traces[0].tool == "etat_course" and traces[0].args == {"course_id": "C42"}
    assert {course for course, _ in sink.sent} == {COURSE}  # envoyé à la salle de la course


# --------------------------------------------------------------------------- #
# Outils sensibles
# --------------------------------------------------------------------------- #


def test_sensitive_tools_list() -> None:
    assert {"alerter_proche", "alerter_assistance", "commander"} <= SENSITIVE_TOOLS


def test_sensitive_tool_without_authorization_is_blocked() -> None:
    registry, journal, spies = build()

    outcome = run(registry.execute(GUARDIAN, call("alerter_proche", **ALERTE), reason="pas de réponse"))

    assert outcome.status == "blocked"
    assert spies["alerter_proche"].calls == []
    assert journal.entries()[-1].status == "blocked"


def test_sensitive_tool_runs_with_a_confirmation_or_a_rule_of_the_same_course() -> None:
    registry, journal, spies = build()
    confirmation = Authorization.confirmation(course_id=COURSE, tool="alerter_proche", by="passenger", reference="q-17")
    rule = Authorization.rule(course_id=COURSE, tool="alerter_proche", name="T3_sans_reponse")

    first = run(registry.execute(GUARDIAN, call("alerter_proche", **ALERTE), reason="r", authorization=confirmation))
    second = run(registry.execute(GUARDIAN, call("alerter_proche", **ALERTE), reason="r", authorization=rule))

    assert (first.status, second.status) == ("ok", "ok")
    assert len(spies["alerter_proche"].calls) == 2
    assert journal.entries()[-1].authorization == rule


def test_authorization_from_another_course_is_refused() -> None:
    registry, _, spies = build()
    other = Authorization.confirmation(course_id="autre-course", tool="alerter_proche", by="passenger", reference="q-1")

    outcome = run(registry.execute(GUARDIAN, call("alerter_proche", **ALERTE), reason="r", authorization=other))

    assert outcome.status == "blocked"
    assert spies["alerter_proche"].calls == []


# --------------------------------------------------------------------------- #
# Droits, outils inconnus, pannes
# --------------------------------------------------------------------------- #


def test_each_agent_sees_and_uses_only_its_tools() -> None:
    registry, _, spies = build()
    copilot = ToolContext(course_id=COURSE, agent="trusted_copilot")
    auth = Authorization.rule(course_id=COURSE, tool="alerter_proche", name="test")

    outcome = run(registry.execute(copilot, call("alerter_proche", **ALERTE), reason="r", authorization=auth))

    assert [s.name for s in registry.specs("trusted_copilot")] == ["etat_course"]
    assert [s.name for s in registry.specs("guardian")] == ["etat_course", "alerter_proche"]
    assert outcome.status == "forbidden"
    assert spies["alerter_proche"].calls == []


def test_specs_use_the_pydantic_schema() -> None:
    registry, _, _ = build()

    [spec] = [s for s in registry.specs("guardian") if s.name == "etat_course"]

    assert spec.description == "Donne l'état de la course."
    assert spec.parameters["required"] == ["course_id"]


def test_unknown_tool_is_an_observation_not_a_crash() -> None:
    registry, journal, _ = build()

    outcome = run(registry.execute(GUARDIAN, call("ouvrir_portiere"), reason="r"))

    assert outcome.status == "unknown_tool"
    assert journal.entries()[-1].status == "unknown_tool"


def test_failing_and_slow_tools_become_observations() -> None:
    registry, journal, _ = build()

    async def boom(ctx: ToolContext, args: ToolArgs) -> Mapping[str, Any]:
        raise RuntimeError("base de données inaccessible")

    async def slow(ctx: ToolContext, args: ToolArgs) -> Mapping[str, Any]:
        await asyncio.sleep(1)
        return {}

    everyone = frozenset({"guardian"})
    registry.register(Tool("plante", "Plante.", VideArgs, boom, everyone))
    registry.register(Tool("lent", "Lent.", VideArgs, slow, everyone, timeout_s=0.05))

    failed = run(registry.execute(GUARDIAN, call("plante"), reason="r"))
    timed_out = run(registry.execute(GUARDIAN, call("lent"), reason="r"))

    assert (failed.status, timed_out.status) == ("failed", "timeout")
    assert "base de données" not in json.dumps(failed.observation)  # détail interne non renvoyé au LLM
    assert [e.status for e in journal.entries()] == ["failed", "timeout"]


def test_registry_refuses_duplicates_and_permissive_argument_models() -> None:
    registry, _, _ = build()

    class Permissive(BaseModel):
        x: int

    with pytest.raises(ValueError):
        registry.register(Tool("etat_course", "Doublon.", EtatCourseArgs, Spy(), frozenset({"guardian"})))
    with pytest.raises(TypeError):
        registry.register(Tool("laxiste", "Laxiste.", Permissive, Spy(), frozenset({"guardian"})))  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# Journal et trace
# --------------------------------------------------------------------------- #


def test_journal_exports_json_and_filters_by_course() -> None:
    registry, journal, _ = build()
    other = ToolContext(course_id="course-2", agent="guardian")
    run(registry.execute(GUARDIAN, call("etat_course", course_id="C42"), reason="r1"))
    run(registry.execute(other, call("etat_course", course_id="C43"), reason="r2"))

    exported = json.loads(journal.to_json(course_id=COURSE))

    assert len(exported) == 1
    assert exported[0]["command"]["reason"] == "r1"
    assert exported[0]["status"] == "ok"
    assert len(journal.entries()) == 2


def test_trace_masks_positions_but_journal_keeps_them() -> None:
    sink = RecordingSink()
    registry, journal, _ = build(sink)
    auth = Authorization.rule(course_id=COURSE, tool="alerter_proche", name="test")

    run(registry.execute(GUARDIAN, call("alerter_proche", **ALERTE), reason="r", authorization=auth))

    action = next(t for t in sink.traces() if t.action == "tool_call")
    assert action.args == {"niveau": "critical", "lat": "***", "lon": "***"}
    assert journal.entries()[-1].command.arguments["lat"] == 36.81


def test_trace_truncates_to_the_contract_limits() -> None:
    passenger = RecordingSink()
    registry, _, _ = build(RecordingSink(), passenger)

    run(registry.execute(GUARDIAN, call("etat_course", course_id="C42"), reason="x" * 2000))

    [thought] = passenger.traces()
    assert thought.action == "thought"
    assert len(thought.result) <= 500


def test_a_broken_trace_never_blocks_the_agent() -> None:
    async def broken(course_id: str, text: str) -> None:
        raise ConnectionError("salle fermée")

    journal = DecisionJournal()
    registry = ToolRegistry(journal=journal, trace=TraceEmitter(broken))
    registry.register(Tool("etat_course", "État.", EtatCourseArgs, Spy(), frozenset({"guardian"})))

    outcome = run(registry.execute(GUARDIAN, call("etat_course", course_id="C42"), reason="r"))

    assert outcome.status == "ok"
    assert journal.entries()[-1].status == "ok"


def test_fake_llm_loop_through_the_registry() -> None:
    """Le LLM propose, le registre dispose : boucle complète sans réseau."""
    registry, journal, _ = build()
    llm = FakeLLM([tool_call("etat_course", reasoning="Je vérifie.", course_id="C42")])

    async def one_step() -> Message:
        response = await llm.chat([Message.user("avis ?")], registry.specs("guardian"))
        [proposed] = response.tool_calls
        outcome = await registry.execute(GUARDIAN, proposed, reason=response.reasoning)
        return outcome.to_message()

    message = run(one_step())

    assert message.result == {"status": "ok", "result": {"etat": "in_progress"}}
    assert journal.entries()[-1].command.reason == "Je vérifie."


def test_agent_names_match_the_contract() -> None:
    from typing import get_args

    from app.agents.journal import AgentName

    assert set(get_args(AgentName)) == set(get_args(AgentTrace.model_fields["agent"].annotation))


# --------------------------------------------------------------------------- #
# Défauts trouvés en relecture
# --------------------------------------------------------------------------- #


def guardian_tool(registry: ToolRegistry, name: str, fn, **kwargs: Any) -> None:
    registry.register(Tool(name, f"{name}.", VideArgs, fn, frozenset({"guardian"}), **kwargs))


def test_unserializable_tool_result_never_breaks_execute() -> None:
    sink = RecordingSink()
    registry, journal, _ = build(sink)

    async def odd(ctx: ToolContext, args: ToolArgs) -> Mapping[str, Any]:
        return {(1, 2): "clé tuple", "nan": float("nan"), "ensemble": {1, 2}}

    guardian_tool(registry, "bizarre", odd)

    outcome = run(registry.execute(GUARDIAN, call("bizarre"), reason="r"))
    exported = journal.to_json()

    assert outcome.status == "ok"
    assert sink.traces()[-1].action == "observation"
    assert "NaN" not in exported  # JSON standard (NaN n'en fait pas partie)
    json.loads(exported)


def test_cancelled_call_is_journaled_then_cancellation_propagates() -> None:
    registry, journal, _ = build()

    async def slow(ctx: ToolContext, args: ToolArgs) -> Mapping[str, Any]:
        await asyncio.sleep(5)
        return {}

    guardian_tool(registry, "lent", slow, timeout_s=10)

    async def scenario() -> None:
        task = asyncio.create_task(registry.execute(GUARDIAN, call("lent"), reason="r"))
        await asyncio.sleep(0.05)
        task.cancel()
        await task

    with pytest.raises(asyncio.CancelledError):
        run(scenario())
    assert journal.entries()[-1].status == "cancelled"


def test_masking_catches_key_variants_but_not_lookalikes() -> None:
    emitter = TraceEmitter(None)

    masked = emitter.mask(
        {"Latitude": 1, "pickupLat": 2, "position_gps": {"x": 1}, "telephone_proche": "20", "relation": "sœur"}
    )

    assert masked == {
        "Latitude": "***",
        "pickupLat": "***",
        "position_gps": "***",
        "telephone_proche": "***",
        "relation": "sœur",
    }


def test_authorization_is_bound_to_one_tool_and_single_use() -> None:
    registry, _, spies = build()
    for_order = Authorization.confirmation(course_id=COURSE, tool="commander", by="passenger", reference="prop-42")
    for_alert = Authorization.confirmation(course_id=COURSE, tool="alerter_proche", by="passenger", reference="q-17")

    wrong_tool = run(registry.execute(GUARDIAN, call("alerter_proche", **ALERTE), reason="r", authorization=for_order))
    first = run(registry.execute(GUARDIAN, call("alerter_proche", **ALERTE), reason="r", authorization=for_alert))
    replay = run(registry.execute(GUARDIAN, call("alerter_proche", **ALERTE), reason="r", authorization=for_alert))

    assert (wrong_tool.status, first.status, replay.status) == ("blocked", "ok", "blocked")
    assert len(spies["alerter_proche"].calls) == 1


def test_authorized_sensitive_call_that_times_out_keeps_its_authorization() -> None:
    registry, journal, _ = build()

    async def slow(ctx: ToolContext, args: ToolArgs) -> Mapping[str, Any]:
        await asyncio.sleep(1)
        return {}

    guardian_tool(registry, "alerter_assistance", slow, timeout_s=0.05)
    auth = Authorization.rule(course_id=COURSE, tool="alerter_assistance", name="T4")

    outcome = run(registry.execute(GUARDIAN, call("alerter_assistance"), reason="r", authorization=auth))

    assert outcome.status == "timeout"
    assert journal.entries()[-1].authorization == auth
    assert "inconnu" in json.dumps(outcome.observation, ensure_ascii=False)  # ne pas réessayer à l'aveugle


def test_journal_is_not_changed_by_mutating_the_observation() -> None:
    registry, journal, _ = build()

    async def nested(ctx: ToolContext, args: ToolArgs) -> Mapping[str, Any]:
        return {"course": {"etat": "in_progress"}}

    guardian_tool(registry, "imbrique", nested)

    outcome = run(registry.execute(GUARDIAN, call("imbrique"), reason="r"))
    outcome.observation["result"]["course"]["etat"] = "falsifié"

    assert journal.entries()[-1].result == {"course": {"etat": "in_progress"}}


def test_thought_goes_to_the_journal_and_the_passenger_only() -> None:
    """La pensée est lue à voix haute au passager : jamais diffusée au chauffeur ni au proche."""
    room, passenger = RecordingSink(), RecordingSink()
    registry, journal, _ = build(room, passenger)
    reason = "Arrêt de 3 minutes rue de Marseille, je vérifie l'état de la course."

    run(registry.execute(GUARDIAN, call("etat_course", course_id="C42"), reason=reason))

    [thought] = passenger.traces()
    assert (thought.action, thought.agent, thought.result) == ("thought", "guardian", reason)  # non masquée
    assert passenger.sent[0][0] == COURSE
    assert all(t.action != "thought" for t in room.traces())
    assert reason not in "".join(text for _, text in room.sent)
    assert journal.entries()[-1].command.reason == reason


def test_without_passenger_channel_the_thought_is_only_journaled() -> None:
    room = RecordingSink()
    registry, journal, _ = build(room)

    run(registry.execute(GUARDIAN, call("etat_course", course_id="C42"), reason="secret"))

    assert "secret" not in "".join(text for _, text in room.sent)
    assert journal.entries()[-1].command.reason == "secret"
