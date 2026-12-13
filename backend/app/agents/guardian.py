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

Panne déclarée par le chauffeur (avec `breakdown`, module breakdown.py) : le gardien RÉSOUT le problème.
- Cohérente (A met la course en `replacement_pending`, voiture à l'arrêt) : passager prévenu, nouveau chauffeur
  labellisé, `driver_assigned` puis `driver_en_route`, trajet en panne non facturé, proche informé ; le
  dernier mètre se ré-arme pour la nouvelle voiture. Tout par règles, via la passerelle d'outils (journal).
- Incohérente (la voiture roule encore après le délai de vérification de A) : pas de remplacement,
  surveillance renforcée.

Vie privée : la trace du gardien (et son registre d'outils) se branche sur le PROCHE SEUL (`trace.role_sink`),
comme celle du superviseur. Le chauffeur ne doit jamais lire « alerte maintenue » ni « alerte silencieuse ».
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, fields, is_dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from app.core.alerts import AlertFacts, Decision, Level, PassengerResponse
from app.protocol import RideState
from app.safety.supervisor import Advice

from .breakdown import STOP_SPEED_MPS, BreakdownDesk, spoken_name
from .emergency import EmergencySignal
from .phrases import format_minutes, render

from .guardian_tools import GuardianToolbox, interpret_reply
from .journal import Authorization, to_jsonable
from .llm.base import LLMClient, LLMError, LLMResponse, Message, ToolCall
from .orchestrator import Job
from .tools import ToolContext, ToolOutcome, ToolRegistry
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
REINFORCED_INTERVAL_S = 10.0  # surveillance renforcée après une panne incohérente
# Délai avant de juger une panne : le même que la revérification d'arrêt du superviseur de A (stop_check_s).
COHERENCE_DELAY_S = 2.0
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
    # même règle, mais la voiture roule : formulation propre au cas incohérent (choisie dans `advise`)
    "breakdown_moving": "Le chauffeur signale une panne, mais la voiture roule encore. Vous a-t-il expliqué ce qui se passe ?",
    "driver_signal": "Le chauffeur a signalé un imprévu. Vous a-t-il expliqué ce qui se passe ?",
}
# Jamais envoyés au LLM : la position n'aide pas à raisonner et ne doit pas quitter nos serveurs.
_FIELDS_NOT_SENT = frozenset({"lat", "lon", "ride_id", "at"})


def load_prompt(path: Path = PROMPT_PATH) -> str:
    return path.read_text(encoding="utf-8")


@dataclass(frozen=True)
class GuardianReport:
    outcome: Literal[
        "concluded", "handed_off", "handoff_failed", "degraded", "reply_noted", "alert_kept", "reset",
        "replaced", "replacement_failed", "breakdown_checked",
    ]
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
        breakdown: BreakdownDesk | None = None,
        coherence_delay_s: float = COHERENCE_DELAY_S,
        reinforced_interval_s: float = REINFORCED_INTERVAL_S,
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
        self.breakdown = breakdown
        self._coherence_delay_s = coherence_delay_s
        self._reinforced_interval_s = reinforced_interval_s
        self._watchers: dict[tuple[str, str], asyncio.Task[None]] = {}  # (course, type de surveillance)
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
            rules = ["breakdown_moving" if r == "breakdown" and not facts.vehicle_stopped else r for r in decision.rules]
            wording = next((ADVICE_WORDING[r] for r in rules if r in ADVICE_WORDING), None)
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

    async def _guarded(self, coro: Any, job: Job) -> GuardianReport:
        """Les chemins de règles ne lèvent jamais vers l'orchestrateur : une panne devient « degraded », tracée."""
        try:
            return await coro
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("gardien en échec (course %s, %s)", job.course_id, job.kind)
            await self._trace.decision(job.course_id, "guardian", "degraded", f"{job.kind} : erreur interne")
            return GuardianReport("degraded", 0)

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

    async def _on_ride_state(self, job: Job) -> GuardianReport:
        """Remise à zéro : le dossier est effacé (l'arrivée, elle, ne coupe pas la sûreté). Affectation : on retient
        le chauffeur. Panne jugée cohérente par A : on la résout."""
        new, course_id = getattr(job.payload, "new", None), job.course_id
        if new == RideState.REQUESTED:
            self.toolbox.reset(course_id)
            if self.breakdown is not None:
                self.breakdown.forget(course_id)
            for key in [k for k in self._watchers if k[0] == course_id]:
                self._watchers.pop(key).cancel()
            return GuardianReport("reset", 0)
        if self.breakdown is None:
            return GuardianReport("reply_noted", 0)
        if new == RideState.DRIVER_ASSIGNED:
            self.breakdown.remember_driver(course_id)
            return GuardianReport("reply_noted", 0)
        if new == RideState.REPLACEMENT_PENDING:
            return await self._resolve_breakdown(ToolContext(course_id=course_id, agent="guardian"), job.payload.previous)
        return GuardianReport("reply_noted", 0)

    # ------------------------------------------------------------------ #
    # Panne : l'agent résout le problème (règles, sans LLM)
    # ------------------------------------------------------------------ #

    async def _resolve_breakdown(self, ctx: ToolContext, previous: RideState) -> GuardianReport:
        desk, course_id = self.breakdown, ctx.course_id
        if desk is None:
            return GuardianReport("replacement_failed", 0)
        desk.note_breakdown(course_id, previous)
        old = spoken_name(desk.broken_driver(course_id))
        await self._tell_by_rule(ctx, render("breakdown_replacing", ancien=old).text)
        if not desk.can_replace(course_id):
            return GuardianReport("replacement_failed", 0)
        outcome = await self._run_tool(
            ctx, ToolCall(id="rule-replace_driver", name="replace_driver", arguments={}),
            "Panne jugée cohérente par A (voiture à l'arrêt) : remplacement automatique (règle).",
            Authorization.rule(course_id=course_id, tool="replace_driver", name="panne_coherente"),
        )
        replacement = desk.replacement(course_id)
        if replacement is None and not desk.can_replace(course_id):
            # La course a changé entre-temps (remise à zéro, annulation) : rien à annoncer, rien à alerter.
            await self._trace.decision(course_id, "guardian", "replacement_failed",
                                       f"course passée en {desk.ride_state(course_id)} : remplacement abandonné")
            return GuardianReport("replacement_failed", 0)
        if replacement is None:
            await self._tell_by_rule(ctx, render("replacement_unavailable").text)
            await self._alert_operator_by_rule(
                ctx, f"Panne de {old} : aucun chauffeur remplaçant avec le label d'assistance n'a pu être affecté "
                     f"({outcome.status}). Le passager attend ; la course reste en attente de remplacement "
                     "(jamais annulée par l'agent).",
                "remplacement_impossible", even_if_alerted=True,
            )
            await self._trace.decision(course_id, "guardian", "replacement_failed", "aucun remplaçant : opérateur prévenu")
            return GuardianReport("replacement_failed", 0)

        new, minutes = replacement.new_driver, format_minutes(replacement.minutes)
        phrase = (
            render("replacement_coming", nouveau=spoken_name(new), minutes=minutes, voiture=new.car, ancien=old)
            if replacement.on_board
            else render("replacement_coming_pickup", nouveau=spoken_name(new), minutes=minutes, voiture=new.car)
        )
        await self._tell_by_rule(ctx, phrase.text)
        if desk.can_inform(course_id):
            await self._run_tool(
                ctx, ToolCall(id="rule-inform_relative", name="inform_relative", arguments={}),
                "Remplacement effectué : le proche est informé (règle).",
                Authorization.rule(course_id=course_id, tool="inform_relative", name="panne_remplacement"),
            )
        fare = replacement.fare
        await self._trace.decision(
            course_id, "guardian", "resolved",
            f"Panne résolue sans intervention humaine : {spoken_name(new)} ({new.car}, label d'assistance) arrive "
            f"dans {minutes} ; trajet en panne facturé {fare.broken_leg_millimes} millimes, à payer "
            f"{fare.charged_millimes} au lieu de {fare.quoted_millimes} ; dernier mètre ré-armé sur "
            f"{'le lieu de la panne' if replacement.on_board else 'le point de départ'}.",
        )
        return GuardianReport("replaced", 0)

    async def _check_breakdown(self, ctx: ToolContext, declared_at: datetime | None) -> GuardianReport:
        """Panne déclarée : cohérente seulement si la voiture est à l'arrêt (même règle et même délai que A)."""
        desk, course_id = self.breakdown, ctx.course_id
        if desk is None:
            return GuardianReport("breakdown_checked", 0)
        await self._sleep(self._coherence_delay_s)
        speed = desk.vehicle_speed_mps(course_id)
        # A a déjà jugé la panne cohérente (remplacement en cours, ou fait depuis la déclaration) : la vitesse lue
        # maintenant pourrait être celle de la NOUVELLE voiture.
        replacing = desk.replaced_since(course_id, declared_at) or desk.ride_state(course_id) in (RideState.REPLACEMENT_PENDING, RideState.DRIVER_ASSIGNED)
        if replacing or (speed is not None and speed < STOP_SPEED_MPS):
            await self._trace.decision(course_id, "guardian", "breakdown_coherent", "panne cohérente : voiture à l'arrêt")
            return GuardianReport("breakdown_checked", 0)
        how = f"la voiture roule à {round(speed * 3.6)} km/h" if speed is not None else "la vitesse est inconnue"
        await self._trace.decision(
            course_id, "guardian", "breakdown_incoherent",
            f"Panne déclarée mais {how} : incohérent, pas de remplacement. Surveillance renforcée "
            f"(toutes les {self._reinforced_interval_s:g} s).",
        )
        self._start_watch(course_id, interval_s=self._reinforced_interval_s, floor=Level.WATCH,
                          label="surveillance renforcée")
        return GuardianReport("breakdown_checked", 0)

    async def _tell_by_rule(self, ctx: ToolContext, text: str) -> None:
        """À voix haute si possible ; sinon (alerte en cours) par vibration, jamais de silence ; rien en détresse."""
        call = ToolCall(id="rule-tell", name="tell_passenger", arguments={"text": text[:200]})
        outcome = await self._run_tool(ctx, call, "Information du passager (règle).", None)
        result = outcome.observation.get("result") if outcome.ok else None
        if isinstance(result, Mapping) and result.get("annonce") == "faite":
            return
        if self.toolbox.is_silent(ctx.course_id) or (await self.toolbox.current_decision(ctx.course_id)).silent:
            return
        await self._vibrate_by_rule(ctx, "help_coming")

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

    def _start_watch(
        self, course_id: str, *, interval_s: float | None = None, floor: Level = Level.ALERT, label: str = "vérification"
    ) -> None:
        key = (course_id, label)  # une surveillance renforcée et une surveillance d'alerte coexistent
        if key in self._watchers:
            return
        interval = self._watch_interval_s if interval_s is None else interval_s
        task = self._in_background(self._watch(course_id, interval, floor, label))
        self._watchers[key] = task
        task.add_done_callback(lambda t: self._watchers.pop(key, None) if self._watchers.get(key) is t else None)

    async def _watch(self, course_id: str, interval_s: float, floor: Level, label: str) -> None:
        """S'arrête si le niveau passe sous `floor` (course remise à zéro). Ne ferme jamais rien lui-même."""
        n, highest = self._max_watch_checks, floor
        for i in range(1, n + 1):
            await self._sleep(interval_s)
            try:
                decision = await self.toolbox.current_decision(course_id)
            except Exception:  # panne passagère du moniteur : on réessaie au tour suivant
                logger.exception("vérification %d/%d impossible (course %s)", i, n, course_id)
                continue
            if decision.level < floor:  # course remise à zéro par A : plus rien à surveiller
                await self._trace.decision(course_id, "guardian", "watch", "plus d'alerte en cours : surveillance arrêtée")
                return
            if decision.level > highest:
                highest = decision.level
                self.toolbox.accelerate(course_id)
                await self._trace.decision(course_id, "guardian", "accelerate", f"niveau monté à {highest.label}")
            await self._trace.decision(
                course_id, "guardian", "watch",
                f"{label} {i}/{n} (règles) : niveau {decision.level.label}"
                + (", alerte toujours ouverte" if decision.level >= Level.ALERT else ""),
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
            return await self._guarded(self._on_ride_state(job), job)
        if job.kind == "driver_declared" and self.breakdown is not None and getattr(job.payload, "kind", None) == "breakdown":
            return await self._guarded(self._check_breakdown(ctx, getattr(job.payload, "at", None)), job)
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
        if not self._registry.is_sensitive(call.name):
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
