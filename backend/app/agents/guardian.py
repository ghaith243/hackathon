"""Gardien de trajet : agent ReAct (pensée -> action -> observation), au plus 6 tours.

À chaque tour, le LLM lit tout ce qui s'est passé et choisit lui-même l'outil suivant. Le code garde :
- la gravité (matrice de A via get_alert_level) et l'autorisation des alertes ;
- la limite de tours ET de durée : au-delà, un opérateur humain prend le relais, par règle ;
- un seul outil par tour (une rafale de questions au passager est impossible) ;
- la panne du LLM : arrêt propre (« mode dégradé »), les minuteries du superviseur de A continuent sans lui.

Le gardien n'est qu'un AVIS : il peut accélérer l'escalade, jamais l'annuler (il n'a aucun outil pour ça).
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, fields, is_dataclass
from pathlib import Path
from typing import Any, Literal

from .guardian_tools import GuardianToolbox
from .journal import Authorization, to_jsonable
from .llm.base import LLMClient, LLMError, LLMResponse, Message, ToolCall
from .orchestrator import Job
from .tools import SENSITIVE_TOOLS, ToolContext, ToolOutcome, ToolRegistry
from .trace import TraceEmitter

logger = logging.getLogger("rafik.guardian")

PROMPT_PATH = Path(__file__).parent / "prompts" / "guardian.md"
MAX_STEPS = 6
# Budget total d'une enquête (questions au passager comprises). Le superviseur de A n'attend pas le gardien :
# ses minuteries d'escalade tournent de toute façon.
DEFAULT_DEADLINE_S = 90.0
MAX_CONCLUSION_CHARS = 300
# Jamais envoyés au LLM : la position n'aide pas à raisonner et ne doit pas quitter nos serveurs.
_FIELDS_NOT_SENT = frozenset({"lat", "lon", "ride_id", "at"})


def load_prompt(path: Path = PROMPT_PATH) -> str:
    return path.read_text(encoding="utf-8")


@dataclass(frozen=True)
class GuardianReport:
    outcome: Literal["concluded", "handed_off", "handoff_failed", "degraded"]
    steps: int
    conclusion: str | None = None


class Guardian:
    name = "guardian"

    def __init__(
        self,
        *,
        llm: LLMClient,
        registry: ToolRegistry,
        toolbox: GuardianToolbox,
        trace: TraceEmitter,
        prompt: str | None = None,
        max_steps: int = MAX_STEPS,
        deadline_s: float = DEFAULT_DEADLINE_S,
    ) -> None:
        self.toolbox = toolbox
        self._llm = llm
        self._registry = registry
        self._trace = trace
        self._prompt = prompt if prompt is not None else load_prompt()
        self._max_steps = max_steps
        self._deadline_s = deadline_s

    async def handle(self, job: Job) -> GuardianReport:
        """Ne lève jamais : toute panne imprévue devient un rapport « degraded »."""
        ctx = ToolContext(course_id=job.course_id, agent="guardian")
        try:
            async with asyncio.timeout(self._deadline_s):
                report = await self._investigate(ctx, job)
            if report is not None:
                return report
        except TimeoutError:
            await self._trace.decision(
                ctx.course_id, "guardian", "timeout", f"enquête non terminée en {self._deadline_s:g} s"
            )
        except Exception:
            logger.exception("gardien en échec (course %s, %s)", ctx.course_id, job.kind)
            await self._trace.decision(
                ctx.course_id, "guardian", "degraded", "erreur interne : mode dégradé, l'escalade par minuteries continue"
            )
            return GuardianReport("degraded", 0)
        return await self._hand_off(ctx, job)

    async def _investigate(self, ctx: ToolContext, job: Job) -> GuardianReport | None:
        """La boucle ReAct. None = limite de tours atteinte sans conclusion."""
        course_id = ctx.course_id
        self.toolbox.open_case(course_id, job.kind)
        messages = [Message.system(self._prompt), Message.user(describe_anomaly(job))]
        specs = self._registry.specs("guardian")

        for step in range(1, self._max_steps + 1):
            await self._trace.decision(course_id, "guardian", "step", f"étape {step}/{self._max_steps}")
            try:
                response = await self._llm.chat(messages, specs)
            except LLMError as exc:
                await self._trace.decision(
                    course_id, "guardian", "degraded",
                    f"LLM indisponible ({type(exc).__name__}) : mode dégradé, l'escalade par minuteries continue",
                )
                return GuardianReport("degraded", step)
            if response.is_final:
                return await self._conclude(course_id, response.text or "", step)
            messages.append(response.to_message())
            messages.extend(await self._act(ctx, response))
        return None

    async def _act(self, ctx: ToolContext, response: LLMResponse) -> list[Message]:
        """Exécute UN appel par tour ; les autres reçoivent une réponse « ignoré » (le fournisseur
        exige une réponse par appel proposé)."""
        first, *others = response.tool_calls
        results = [(await self._execute(ctx, first, response.reasoning)).to_message()]
        results.extend(
            Message.tool_result(call, {"status": "skipped", "error": {"message": _ONE_TOOL_PER_TURN}})
            for call in others
        )
        return results

    async def _execute(self, ctx: ToolContext, call: ToolCall, reason: str | None) -> ToolOutcome:
        """L'autorisation des outils sensibles est fabriquée ici, par le code, sous verrou de course."""
        if call.name not in SENSITIVE_TOOLS:
            return await self._run_tool(ctx, call, reason, None)
        async with self.toolbox.sensitive_lock(ctx.course_id):
            try:
                authorization = await self.toolbox.authorization_for(ctx.course_id, call.name)
            except Exception:  # faits indisponibles : pas d'autorisation -> l'appel est refusé (« blocked »)
                logger.exception("autorisation impossible à évaluer (course %s, %s)", ctx.course_id, call.name)
                authorization = None
            return await self._run_tool(ctx, call, reason, authorization)

    async def _run_tool(
        self, ctx: ToolContext, call: ToolCall, reason: str | None, authorization: Authorization | None
    ) -> ToolOutcome:
        return await self._registry.execute(
            ctx, call, reason=reason, authorization=authorization,
            speak_reason=False,  # la pensée va au journal ; au passager, seul tell_passenger parle
        )

    async def _conclude(self, course_id: str, text: str, step: int) -> GuardianReport:
        conclusion = text.strip()[:MAX_CONCLUSION_CHARS]
        try:
            decision = await self.toolbox.current_decision(course_id)
            level = f"niveau {decision.level.label} ({', '.join(decision.rules) or 'aucune règle'})"
        except Exception:
            logger.exception("niveau final indisponible (course %s)", course_id)
            level = "niveau indisponible"
        await self._trace.decision(course_id, "guardian", "conclusion", f"{conclusion} | {level}")
        return GuardianReport("concluded", step, conclusion)

    async def _hand_off(self, ctx: ToolContext, job: Job) -> GuardianReport:
        """Passage à l'humain, par règle. Un échec est signalé haut et fort, jamais masqué."""
        reason = f"Le gardien n'a pas conclu ({job.kind}) : un opérateur humain prend le relais."
        async with self.toolbox.sensitive_lock(ctx.course_id):
            if self.toolbox.operator_alerted(ctx.course_id):
                await self._trace.decision(ctx.course_id, "guardian", "handoff", "opérateur déjà alerté")
                return GuardianReport("handed_off", self._max_steps)
            await self._trace.decision(ctx.course_id, "guardian", "handoff", reason)
            outcome = await self._run_tool(
                ctx,
                ToolCall(id=f"handoff-{job.kind}", name="alert_operator", arguments={"reason": reason}),
                "Limite d'étapes ou de durée atteinte (règle, sans le LLM).",
                Authorization.rule(course_id=ctx.course_id, tool="alert_operator", name="limite_gardien"),
            )
        if not outcome.ok:
            logger.critical("PASSAGE À L'HUMAIN IMPOSSIBLE (course %s) : %s", ctx.course_id, outcome.status)
            await self._trace.decision(
                ctx.course_id, "guardian", "handoff_failed", f"opérateur non joint ({outcome.status})"
            )
            return GuardianReport("handoff_failed", self._max_steps)
        return GuardianReport("handed_off", self._max_steps)


_ONE_TOOL_PER_TURN = "Un seul outil par tour : appelle-le au tour suivant si c'est encore utile."


def describe_anomaly(job: Job) -> str:
    """Ce que le LLM apprend de l'anomalie : son type et les mesures utiles, jamais la position GPS."""
    facts = _public_fields(job.payload)
    return (
        f"Anomalie détectée : {job.kind}.\n"
        f"Mesures transmises par le moniteur : {json.dumps(facts, ensure_ascii=False)}\n"
        "Enquête avec tes outils, puis agis selon les règles."
    )


def _public_fields(payload: Any) -> dict[str, Any]:
    if payload is None or not is_dataclass(payload):
        return {}
    return {f.name: to_jsonable(getattr(payload, f.name)) for f in fields(payload) if f.name not in _FIELDS_NOT_SENT}
