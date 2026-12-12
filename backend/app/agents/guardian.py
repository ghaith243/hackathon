"""Gardien de trajet : agent ReAct (pensée -> action -> observation), au plus 6 tours.

À chaque tour, le LLM lit tout ce qui s'est passé et choisit lui-même l'outil suivant. Le code garde :
- la gravité (matrice de A via get_alert_level) et l'autorisation des alertes ;
- la limite de tours ET de durée : au-delà, un opérateur humain prend le relais, par règle ;
- un seul outil par tour (une rafale de questions au passager est impossible) ;
- la panne du LLM : arrêt propre (« mode dégradé »), les minuteries du superviseur de A continuent sans lui.

Le gardien n'est qu'un AVIS : il peut accélérer l'escalade, jamais l'annuler (il n'a aucun outil pour ça).

Branché sur le superviseur de sûreté de A (`GuardianAdvisor`), par RÈGLES, sans LLM et donc sans délai :
- niveau watch : il formule la question au passager (un fait qu'il ne peut pas voir + une question qu'il peut
  vérifier), à la place de « Tout va bien ? » ;
- détresse : alerte silencieuse. Accélération, opérateur prévenu avec les faits, plus RIEN vers le passager
  ni le chauffeur ;
- « ça va » sur une situation verrouillée (A-08, ex. la voiture s'éloigne) : l'alerte reste ouverte, la trace
  dit pourquoi, l'opérateur reçoit les faits, le passager sent une vibration, et le gardien continue de surveiller.
Le superviseur reste le seul à poser les questions et à prévenir le proche : pas de double alerte.

Vie privée : la trace du gardien (et son registre d'outils) se branche sur le PROCHE SEUL (`trace.role_sink`),
comme celle du superviseur. Le chauffeur ne doit jamais lire « alerte maintenue » ni « alerte silencieuse ».
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, fields, is_dataclass
from pathlib import Path
from typing import Any, Literal

from app.core.alerts import AlertFacts, Decision, Level, PassengerResponse
from app.protocol import RideState
from app.safety.supervisor import Advice

from .emergency import EmergencySignal

from .guardian_tools import GuardianToolbox, interpret_reply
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
WATCH_INTERVAL_S = 30.0  # revérification de la matrice pendant une alerte maintenue (sans LLM)
MAX_WATCH_CHECKS = 20  # 10 min : au-delà, le superviseur et l'opérateur gardent seuls la main
REPLY_KINDS = frozenset({"passenger_answered", "user_request"})  # bouton, ou réponse parlée (reply_to)
DISTRESS_RULE = "detresse_silencieuse"
_DISTRESS_FALLBACK = (
    "Alerte silencieuse : le passager a envoyé un message de détresse. Ne contactez ni le passager ni le chauffeur."
)

# Question du niveau watch, par règle de la matrice : un fait que le passager ne peut pas voir, puis une question
# sur ce qu'il PEUT percevoir. Compatible avec les boutons de A (« Oui, tout va bien » / « J'ai besoin d'aide »).
ADVICE_WORDING: Mapping[str, str] = {
    "deviation": "La voiture a quitté l'itinéraire prévu. Le chauffeur vous a-t-il prévenu d'un détour ?",
    "prolonged_stop": "La voiture est arrêtée depuis plusieurs minutes. Le chauffeur vous a-t-il dit pourquoi ?",
    "breakdown": "Le chauffeur signale une panne. Vous a-t-il expliqué la suite ?",
    "driver_signal": "Le chauffeur a signalé un imprévu. Vous a-t-il expliqué ce qui se passe ?",
}
# Jamais envoyés au LLM : la position n'aide pas à raisonner et ne doit pas quitter nos serveurs.
_FIELDS_NOT_SENT = frozenset({"lat", "lon", "ride_id", "at"})


def load_prompt(path: Path = PROMPT_PATH) -> str:
    return path.read_text(encoding="utf-8")


@dataclass(frozen=True)
class GuardianReport:
    outcome: Literal["concluded", "handed_off", "handoff_failed", "degraded", "reply_noted", "alert_kept", "reset"]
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
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        watch_interval_s: float = WATCH_INTERVAL_S,
        max_watch_checks: int = MAX_WATCH_CHECKS,
    ) -> None:
        self.toolbox = toolbox
        self._llm = llm
        self._registry = registry
        self._trace = trace
        self._prompt = prompt if prompt is not None else load_prompt()
        self._max_steps = max_steps
        self._deadline_s = deadline_s
        self._sleep = sleep
        self._watch_interval_s = watch_interval_s
        self._max_watch_checks = max_watch_checks
        self._watchers: dict[str, asyncio.Task[None]] = {}
        self._background: set[asyncio.Task[None]] = set()

    # ------------------------------------------------------------------ #
    # Conseiller du superviseur de A (règles, sans LLM)
    # ------------------------------------------------------------------ #

    async def advise(self, ride_id: str, decision: Decision, facts: AlertFacts) -> Advice | None:
        """Appelé par le superviseur. Ne lève jamais et ne bloque pas : les envois partent en tâche de fond."""
        if decision.silent:
            self._start_silent_alarm(ride_id)
            return Advice(accelerate=True)
        if decision.level == Level.WATCH:
            wording = next((ADVICE_WORDING[r] for r in decision.rules if r in ADVICE_WORDING), None)
            return Advice(wording=wording)
        return Advice(accelerate=decision.level >= Level.EMERGENCY)

    async def on_emergency(self, signal: EmergencySignal) -> None:
        """Branché sur la règle d'urgence de l'orchestrateur. Couvre la détresse qui arrive alors que le niveau
        est DÉJÀ emergency (ex. après un choc) : le superviseur ne redemande alors pas d'avis."""
        if signal.kind == "distress":
            self._start_silent_alarm(signal.course_id)

    def _start_silent_alarm(self, course_id: str) -> None:
        if self.toolbox.is_silent(course_id):
            return  # déjà lancée (avis du superviseur ET règle d'urgence : une seule alerte)
        self.toolbox.silence(course_id)  # d'abord : aucun outil ne peut plus parler au passager
        self._in_background(self._silent_alarm(course_id))

    async def _silent_alarm(self, course_id: str) -> None:
        ctx = ToolContext(course_id=course_id, agent="guardian")
        await self._trace.decision(
            course_id, "guardian", "silent_alarm",
            "Alerte silencieuse (règle, sans LLM) : rien vers le passager ni le chauffeur ; proche prévenu par le "
            "superviseur, opérateur prévenu par le gardien avec la position.",
        )
        try:
            decision = await self.toolbox.current_decision(course_id)
            report = self.toolbox.facts_report(course_id, decision, headline=_DISTRESS_FALLBACK)
        except Exception:  # faits indisponibles : l'opérateur est prévenu quand même, sans les chiffres
            logger.exception("faits indisponibles pour l'alerte silencieuse (course %s)", course_id)
            report = _DISTRESS_FALLBACK
        # Même si l'opérateur a déjà reçu une alerte : il DOIT apprendre qu'il ne faut appeler personne.
        await self._alert_operator_by_rule(ctx, report, DISTRESS_RULE, even_if_alerted=True)

    # ------------------------------------------------------------------ #
    # Réponse du passager : « ça va » ne ferme pas une alerte verrouillée
    # ------------------------------------------------------------------ #

    async def _on_reply(self, job: Job) -> GuardianReport:
        course_id = job.course_id
        response = interpret_reply(getattr(job.payload, "choice_id", None), getattr(job.payload, "text", None))
        if response is None:  # le texte n'est jamais recopié : ni à la trace, ni au LLM
            await self._trace.decision(course_id, "guardian", "reply", "réponse non reconnue : aucun effet")
            return GuardianReport("reply_noted", 0)
        kept = self.toolbox.record_reply(course_id, response)
        decision = await self.toolbox.current_decision(course_id)
        if response != PassengerResponse.OK or decision.silent or decision.level < Level.ALERT or not decision.locked:
            await self._trace.decision(
                course_id, "guardian", "reply",
                f"réponse du passager : {response.value} (retenue : {kept.value}) ; niveau {decision.level.label}",
            )
            return GuardianReport("reply_noted", 0)
        await self._keep_alert_open(ToolContext(course_id=course_id, agent="guardian"), decision, kept)
        return GuardianReport("alert_kept", 0)

    def _on_ride_state(self, job: Job) -> GuardianReport:
        """Seule la remise à zéro (retour à `requested`) efface le dossier : l'arrivée ne coupe pas la sûreté."""
        if getattr(job.payload, "new", None) != RideState.REQUESTED:
            return GuardianReport("reply_noted", 0)
        self.toolbox.reset(job.course_id)
        watcher = self._watchers.pop(job.course_id, None)
        if watcher is not None:
            watcher.cancel()
        return GuardianReport("reset", 0)

    async def _keep_alert_open(self, ctx: ToolContext, decision: Decision, kept: PassengerResponse) -> None:
        course_id = ctx.course_id
        unseen = self.toolbox.unseen_fact(course_id, decision)
        await self._trace.decision(
            course_id, "guardian", "alert_kept",
            f"Alerte maintenue (A-08, situation verrouillée) : le passager a répondu « ça va », mais il ne peut pas "
            f"voir que {unseen}. Le proche et l'opérateur restent prévenus ; le gardien continue de surveiller.",
        )
        if self.toolbox.accelerate(course_id):
            await self._trace.decision(course_id, "guardian", "accelerate", "« ça va » ne suffit pas : escalade accélérée")
        earlier = "" if kept == PassengerResponse.OK else f" Réponse plus inquiétante retenue : {kept.value}."
        report = self.toolbox.facts_report(
            course_id, decision,
            headline=f"Le passager a répondu « ça va », mais il ne peut pas voir que {unseen}.{earlier}",
        )
        await self._alert_operator_by_rule(ctx, report, "ca_va_verrouille")
        await self._vibrate_by_rule(ctx, "alert_shared")
        self._start_watch(course_id)

    async def _alert_operator_by_rule(
        self, ctx: ToolContext, reason: str, rule: str, *, even_if_alerted: bool = False
    ) -> None:
        """Une fois par règle. Sauf `even_if_alerted`, rien si l'opérateur a déjà été alerté (par le LLM ou le relais)."""
        course_id = ctx.course_id
        async with self.toolbox.sensitive_lock(course_id):
            if self.toolbox.operator_rule_sent(course_id, rule):
                return
            if self.toolbox.operator_alerted(course_id) and not even_if_alerted:
                return
            outcome = await self._run_tool(
                ctx, ToolCall(id=f"rule-{rule}", name="alert_operator", arguments={"reason": reason[:500]}),
                f"Règle {rule} (sans LLM).", Authorization.rule(course_id=course_id, tool="alert_operator", name=rule),
            )
            if outcome.ok:
                self.toolbox.mark_operator_rule(course_id, rule)
        if not outcome.ok:
            logger.critical("OPÉRATEUR NON PRÉVENU (course %s, %s) : %s", course_id, rule, outcome.status)

    async def _vibrate_by_rule(self, ctx: ToolContext, pattern: str) -> None:
        if self.toolbox.mark_vibrated(ctx.course_id, pattern):
            call = ToolCall(id=f"rule-vibrate-{pattern}", name="vibrate_passenger", arguments={"pattern": pattern})
            await self._run_tool(ctx, call, "Information discrète du passager (règle).", None)

    # ------------------------------------------------------------------ #
    # Surveillance continue (règles, sans LLM) : le gardien ne ferme jamais l'alerte
    # ------------------------------------------------------------------ #

    def _start_watch(self, course_id: str) -> None:
        if course_id in self._watchers:
            return
        task = self._in_background(self._watch(course_id))
        self._watchers[course_id] = task
        task.add_done_callback(lambda t: self._watchers.pop(course_id, None) if self._watchers.get(course_id) is t else None)

    async def _watch(self, course_id: str) -> None:
        n, highest = self._max_watch_checks, Level.ALERT
        for i in range(1, n + 1):
            await self._sleep(self._watch_interval_s)
            try:
                decision = await self.toolbox.current_decision(course_id)
            except Exception:  # panne passagère du moniteur : on réessaie au tour suivant
                logger.exception("vérification %d/%d impossible (course %s)", i, n, course_id)
                continue
            if decision.level < Level.ALERT:  # course remise à zéro par A : plus rien à surveiller
                await self._trace.decision(course_id, "guardian", "watch", "plus d'alerte en cours : surveillance arrêtée")
                return
            if decision.level > highest:
                highest = decision.level
                self.toolbox.accelerate(course_id)
                await self._trace.decision(course_id, "guardian", "accelerate", f"niveau monté à {highest.label}")
            await self._trace.decision(
                course_id, "guardian", "watch",
                f"vérification {i}/{n} (règles) : niveau {decision.level.label}, alerte toujours ouverte",
            )
        await self._trace.decision(
            course_id, "guardian", "watch", "durée de surveillance atteinte : l'alerte reste ouverte, le superviseur garde la main"
        )

    def _in_background(self, coro: Any) -> asyncio.Task[None]:
        task = asyncio.get_running_loop().create_task(coro)
        self._background.add(task)  # référence forte
        task.add_done_callback(self._background.discard)
        task.add_done_callback(_log_failure)
        return task

    async def drain(self) -> None:
        """Attend la fin des tâches de fond (tests)."""
        while self._background:
            await asyncio.gather(*list(self._background), return_exceptions=True)

    async def aclose(self) -> None:
        for task in list(self._background):
            task.cancel()
        await asyncio.gather(*list(self._background), return_exceptions=True)

    # ------------------------------------------------------------------ #
    # Enquête ReAct (LLM) sur une anomalie
    # ------------------------------------------------------------------ #

    async def handle(self, job: Job) -> GuardianReport:
        """Ne lève jamais : toute panne imprévue devient un rapport « degraded »."""
        ctx = ToolContext(course_id=job.course_id, agent="guardian")
        if job.kind == "ride_state_changed":
            return self._on_ride_state(job)
        if job.kind in REPLY_KINDS:
            try:
                return await self._on_reply(job)
            except Exception:
                logger.exception("réponse du passager non traitée (course %s)", job.course_id)
                return GuardianReport("degraded", 0)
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
        self.toolbox.open_case(course_id, job.kind, job.payload)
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


def _log_failure(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and task.exception() is not None:
        logger.critical("tâche de sûreté du gardien en échec", exc_info=task.exception())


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
