"""Assemblage de l'orchestrateur et des agents dans l'application (A) : le câblage, pas la logique.

Un SEUL orchestrateur (B, `agents/orchestrator.py`) route chaque entrée vers un agent. Ici on lui donne ce dont il a besoin :
- un LLM, choisi par `LLM_PROVIDER` (faux LLM par défaut : aucune clé, aucun réseau) ;
- les VRAIS agents de B : concierge (pipeline darija de C, commandes via la plateforme de A), gardien de trajet,
  dernier mètre, copilote du proche, bureau des pannes. Une COQUILLE de B (`agents/shells.py`) tient la place d'un agent
  qu'on ne fournit pas, et `workers={...}` remplace n'importe quel agent (tests) ;
- la trace : actions et décisions vers toute la salle, pensées vers le passager seul, alertes (gardien, urgences) vers le
  PROCHE SEUL : une détresse est silencieuse, ni le passager ni le chauffeur ne la voient passer ;
- le bus d'événements de A, auquel il s'abonne.

Le gardien est branché de DEUX façons, sans doublon :
1. comme CONSEILLER du superviseur de sûreté (`SafetySupervisor.set_advisor`) : par règles, sans LLM, donc sans délai.
   C'est le chemin de la sûreté : il formule la question au passager et peut accélérer l'escalade, jamais l'annuler ;
2. comme agent de l'orchestrateur pour ce que le superviseur ne fait pas : panne déclarée par le chauffeur (remplacement),
   remise à zéro d'une course, réponses du passager. Les ANOMALIES (écart, arrêt, choc) restent au superviseur : le
   gardien ne lance PAS en plus une enquête ReAct qui poserait une seconde question au passager. Choix assumé : un
   passager aveugle ne doit pas entendre deux questions à la fois. L'enquête ReAct reste disponible dans le code de B.

Règle d'or : la sûreté ne dépend PAS de cet assemblage. Le superviseur écoute le bus tout seul. Si un agent plante ou si
le LLM est en panne, l'orchestrateur le journalise et continue ; l'alerte et l'escalade ne passent jamais par un LLM.

Urgences : le garde de `main.py` (mots-clés du PASSAGER, bouton) et le superviseur traitent déjà les urgences. La règle
d'urgence de l'orchestrateur ne doit donc PAS escalader une deuxième fois :
- urgence venue du BUS (ex. `distress_received`) : déjà vue par le superviseur -> on ne fait que la tracer ;
- urgence venue d'un MESSAGE qui n'a pas été consommé avant (mot d'aide du chauffeur ou du proche) : on publie
  `distress_received`. Choix de sécurité assumé, repris de B : mieux vaut une fausse alerte qu'une alerte manquée.
Dans les deux cas le gardien est prévenu (`Guardian.on_emergency`) : l'alerte silencieuse part une seule fois.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal

from .agents.breakdown import BreakdownDesk
from .agents.concierge import Concierge
from .agents.emergency import HELP_KEYWORDS, EmergencyRule, EmergencySignal
from .agents.guardian import Guardian
from .agents.guardian_tools import GuardianToolbox, SensoryQuestion, SupervisorMonitor
from .agents.journal import DecisionJournal
from .agents.last_meter import LastMeter, LastMeterToolbox
from .agents.llm.base import LLMClient
from .agents.llm.factory import LLMSettings, build_llm
from .agents.orchestrator import Job, Orchestrator, Worker
from .agents.relative_copilot import RelativeCopilot, RoomRelativeOutbox
from .agents.shells import build_shells
from .agents.tools import ToolRegistry
from .agents.wiring import build_concierge
from .agents.trace import TraceEmitter, role_sink
from .core.alerts import AlertFacts
from .core.events import DistressReceivedEvent, Event, EventBus, PassengerAnsweredEvent, RideStateChangedEvent
from .core.ride import RideRegistry
from .core.rooms import RoomManager
from .protocol import Choice, DeviceCue, GuardianQuestion, Place, Role, Spoken, TrustedAlert, parse_server_message
from .nlu.concierge import PassengerChannel
from .nlu.pipeline import DarijaPipeline
from .platforms.simulator import SimulatorPlatform
from .safety.operator import OperatorChannel
from .safety.supervisor import SafetySupervisor

logger = logging.getLogger("rafik.assembly")

# Types de messages client que l'orchestrateur sait router (cf. MESSAGE_ROUTES). Les autres (positions, indices de
# choc, réglages…) ne lui sont JAMAIS envoyés : il les tracerait comme « ignorés » et ferait du bruit.
ORCHESTRATED_MESSAGE_TYPES = frozenset({"user_request", "ride_confirm", "passenger_answer"})

# Entrées du gardien qui restent au superviseur de A (voir l'en-tête) : le gardien ne les reçoit pas de l'orchestrateur.
SUPERVISOR_OWNED = frozenset({"route_deviation", "destination_moving_away", "prolonged_stop", "shock_suspected"})
GUARDIAN_QUESTION_TIMEOUT_S = 30


# --------------------------------------------------------------------------- #
# Adaptateurs de production des ports du gardien (B les a définis, A les branche sur les salles)
# --------------------------------------------------------------------------- #


class RoomPassengerLine:
    """`PassengerLine` : le téléphone du passager, par la salle de la course. Jamais vers le chauffeur ni le proche."""

    def __init__(self, rooms: RoomManager, bus: EventBus) -> None:
        self._rooms = rooms
        self._waiting: dict[tuple[str, str], asyncio.Future[str | None]] = {}
        bus.subscribe(PassengerAnsweredEvent, self._on_answer)

    async def _on_answer(self, event: PassengerAnsweredEvent) -> None:
        waiter = self._waiting.get((event.ride_id, event.question_id))
        if waiter is not None and not waiter.done():
            waiter.set_result(event.choice_id)

    async def ask(self, course_id: str, question: SensoryQuestion, trigger: str) -> str | None:
        key = (course_id, question.id)
        waiter: asyncio.Future[str | None] = asyncio.get_running_loop().create_future()
        self._waiting[key] = waiter
        try:
            await self._rooms.send_to_role(
                course_id,
                Role.PASSENGER,
                GuardianQuestion(
                    question_id=question.id,
                    trigger=trigger if trigger in ("route_deviation", "unexpected_stop", "impact", "breakdown") else "other",
                    text=question.text,
                    choices=[Choice(id=cid, label=label) for cid, label in question.choices],
                    timeout_s=GUARDIAN_QUESTION_TIMEOUT_S,
                ),
            )
            return await waiter  # le délai est posé par l'appelant (boîte à outils du gardien)
        finally:
            self._waiting.pop(key, None)

    async def tell(self, course_id: str, text: str) -> None:
        await self._rooms.send_to_role(course_id, Role.PASSENGER, Spoken(phrase_id="guardian_info", text=text[:400]), remember=False)

    async def vibrate(self, course_id: str, pattern: str) -> None:
        await self._rooms.send_to_role(
            course_id, Role.PASSENGER, DeviceCue(pattern=pattern), remember=False  # type: ignore[arg-type]
        )


class RoomResponders:
    """`Responders` : chauffeur (voix), proche (alerte), opérateur humain (file d'incidents). Le filtre de partage de A
    s'applique à tout envoi : le proche ne reçoit que ce que le passager a autorisé."""

    def __init__(
        self,
        rooms: RoomManager,
        operator: OperatorChannel | None,
        mode_of: Callable[[str], str],
        silent_of: Callable[[str], bool],
    ) -> None:
        self._rooms = rooms
        self._operator = operator
        self._mode_of = mode_of
        self._silent_of = silent_of

    async def call_driver(self, course_id: str, text: str) -> None:
        await self._rooms.send_to_role(course_id, Role.DRIVER, Spoken(phrase_id="guardian_driver", text=text[:400]), remember=False)

    async def alert_relative(self, course_id: str, level: Literal["warning", "critical"], text: str) -> None:
        position = self._rooms.last_position(course_id)
        await self._rooms.send_to_role(
            course_id,
            Role.TRUSTED_CONTACT,
            TrustedAlert(
                level=level,
                text=text,
                position=None if position is None else Place(lat=position.lat, lon=position.lon),
                ts=datetime.now(timezone.utc),
            ),
        )

    async def alert_operator(self, course_id: str, reason: str, position: Place | None = None) -> None:
        if self._operator is None:
            raise RuntimeError("aucun canal vers l'opérateur humain")
        silent = self._silent_of(course_id)
        current = self._operator.current(course_id)
        # Jamais de rétrogradation : un incident déjà « emergency » le reste ; une alerte silencieuse l'est d'emblée.
        level = "emergency" if silent else (current.level if current is not None else "alert")
        self._operator.notify(
            course_id, level=level, reason=reason, silent=silent, mode=self._mode_of(course_id), position=position
        )


# --------------------------------------------------------------------------- #
# Le LLM
# --------------------------------------------------------------------------- #


def llm_from_environment() -> LLMClient:
    """LLM choisi par `LLM_PROVIDER`. Variable ABSENTE ou vide : faux LLM (aucune clé, aucun réseau), journalisé.

    Une configuration explicitement incomplète (ex. `gemini` sans `LLM_API_KEY`) échoue FORT au démarrage : jamais de
    bascule silencieuse vers le faux LLM quand quelqu'un a demandé un vrai fournisseur (règle de B, `llm/factory.py`).
    Aucune valeur de clé n'est jamais journalisée."""
    env = dict(os.environ)
    if not env.get("LLM_PROVIDER", "").strip():
        logger.warning("LLM_PROVIDER absent : faux LLM (aucune réponse réelle). Mettre LLM_PROVIDER=gemini dans .env pour la vraie IA.")
        env["LLM_PROVIDER"] = "fake"
    return build_llm(LLMSettings.from_env(env))


# --------------------------------------------------------------------------- #
# Phase 1 : ce qui ne dépend ni du pipeline darija ni du concierge (donc disponible dès `create_app`)
# --------------------------------------------------------------------------- #


@dataclass
class Orchestration:
    orchestrator: Orchestrator
    llm: LLMClient
    workers: Mapping[str, Worker]
    guardian: Guardian | None = None
    detach: list = field(default_factory=list)  # désabonnements du bus


@dataclass
class SafetyAgents:
    """Le gardien et le dernier mètre, construits AVANT le superviseur (qui prend le gardien comme conseiller)."""

    llm: LLMClient
    guardian: Guardian
    last_meter: LastMeter
    breakdown: BreakdownDesk
    trace: TraceEmitter  # salle + passager
    alarm_trace: TraceEmitter  # le proche seul
    journal: DecisionJournal


def build_safety_agents(
    *,
    rooms: RoomManager,
    bus: EventBus,
    rides: RideRegistry,
    operator: OperatorChannel | None,
    safety: Callable[[], SafetySupervisor | None],
    llm: LLMClient | None = None,
    journal: DecisionJournal | None = None,
) -> SafetyAgents:
    """`safety` rend le superviseur (créé après) : le gardien lit ses faits et peut accélérer son escalade."""
    llm = llm if llm is not None else llm_from_environment()
    journal = journal if journal is not None else DecisionJournal()

    async def room_sink(course_id: str, text: str) -> None:
        await rooms.broadcast(course_id, parse_server_message(text))

    trace = TraceEmitter(room_sink, passenger_sink=role_sink(rooms, Role.PASSENGER))
    alarm_trace = TraceEmitter(role_sink(rooms, Role.TRUSTED_CONTACT))  # la trace du gardien : le proche seul

    def facts(ride_id: str) -> AlertFacts:
        supervisor = safety()
        return AlertFacts() if supervisor is None else supervisor.facts(ride_id)

    def runs(ride_id: str):
        supervisor = safety()
        return [] if supervisor is None else supervisor.runs(ride_id)

    def mode(ride_id: str) -> str:
        supervisor = safety()
        return "degraded" if supervisor is None else supervisor.mode(ride_id)

    monitor = SupervisorMonitor(facts=facts, rooms=rooms, runs=runs)
    guardian_registry = ToolRegistry(journal=journal, trace=alarm_trace)
    toolbox = GuardianToolbox(
        monitor=monitor,
        line=RoomPassengerLine(rooms, bus),
        responders=RoomResponders(rooms, operator, mode, silent_of=lambda ride_id: toolbox.is_silent(ride_id)),
        escalation=monitor,
    )
    toolbox.register(guardian_registry)
    desk = BreakdownDesk(rides=rides, rooms=rooms)
    desk.register(guardian_registry)
    guardian = Guardian(llm=llm, registry=guardian_registry, toolbox=toolbox, trace=alarm_trace, breakdown=desk)

    last_meter_registry = ToolRegistry(journal=journal, trace=trace)
    last_meter_toolbox = LastMeterToolbox(rides=rides, rooms=rooms, is_silent=toolbox.is_silent)
    last_meter_toolbox.register(last_meter_registry)
    last_meter_toolbox.attach(bus)
    last_meter = LastMeter(registry=last_meter_registry, toolbox=last_meter_toolbox, trace=trace)
    return SafetyAgents(llm, guardian, last_meter, desk, trace, alarm_trace, journal)


class _GuardianWorker:
    """Le gardien tel que l'orchestrateur le voit : sans les anomalies que le superviseur de A traite déjà."""

    name = "guardian"

    def __init__(self, guardian: Guardian) -> None:
        self._guardian = guardian
        self.toolbox = guardian.toolbox

    async def handle(self, job: Job):
        if job.kind in SUPERVISOR_OWNED:
            return None  # le superviseur pose la question ; le conseil du gardien lui est déjà parvenu (`advise`)
        return await self._guardian.handle(job)


# --------------------------------------------------------------------------- #
# Phase 2 : l'orchestrateur (concierge et copilote existent une fois le pipeline darija prêt)
# --------------------------------------------------------------------------- #


def build_app_concierge(
    pipeline: DarijaPipeline,
    passenger: PassengerChannel,
    platform: SimulatorPlatform,
    rides: RideRegistry,
    bus: EventBus,
    agents: SafetyAgents,
) -> Concierge:
    """Le concierge de B sur le pipeline darija de C et la plateforme de A (même raccord que `nlu.wire_concierge`), mais
    avec la trace et le journal de l'application : ses décisions apparaissent dans le panneau de trace de la démo."""
    registry = ToolRegistry(journal=agents.journal, trace=agents.trace)
    concierge = build_concierge(
        platform=platform, rides=rides, understanding=pipeline, places=pipeline.search,
        positions=passenger, outbox=passenger, registry=registry, trace=agents.trace,
    )
    bus.subscribe(RideStateChangedEvent, concierge.toolbox.on_ride_state)
    return concierge


def build_orchestration(
    *,
    rooms: RoomManager,
    bus: EventBus,
    agents: SafetyAgents,
    concierge: Concierge | None = None,
    help_keywords: tuple[str, ...] = (),
    workers: Mapping[str, Worker] | None = None,
) -> Orchestration:
    """Construit l'orchestrateur et l'abonne au bus. `workers` remplace les agents, un par un."""
    pool: dict[str, Worker] = dict(build_shells(agents.llm, agents.trace))  # filet : un agent absent = une coquille
    pool["guardian"] = _GuardianWorker(agents.guardian)
    pool["last_meter"] = agents.last_meter
    if concierge is not None:
        pool["concierge"] = concierge
        # MÊME registre que le concierge : le copilote prépare la course avec ses outils (comprendre_demande,
        # search_place, estimate_price, assign_driver, propose_ride). Un registre à part n'avait que `tell_relative` :
        # « Outil inconnu : comprendre_demande ». Les droits par agent restent : jamais `create_ride` pour le copilote.
        copilot_registry = concierge.registry
        copilot = RelativeCopilot(
            registry=copilot_registry, toolbox=concierge.toolbox, relative=RoomRelativeOutbox(rooms), trace=agents.trace
        )
        copilot.register(copilot_registry)
        pool["trusted_copilot"] = copilot
    pool.update(workers or {})

    async def on_emergency(signal: EmergencySignal) -> None:
        await agents.guardian.on_emergency(signal)  # alerte silencieuse du gardien : une seule fois (il s'en souvient)
        if not signal.source.startswith("message:"):
            return  # déjà sur le bus : le superviseur l'a vue, on ne la double pas
        last = rooms.last_position(signal.course_id)
        await bus.publish(
            DistressReceivedEvent(
                ride_id=signal.course_id,
                lat=None if last is None else last.lat,
                lon=None if last is None else last.lon,
            )
        )

    rule = EmergencyRule(frozenset(help_keywords) if help_keywords else HELP_KEYWORDS)
    orchestrator = Orchestrator(
        workers=pool, emergency=rule, on_emergency=on_emergency, trace=agents.trace, alarm_trace=agents.alarm_trace
    )
    detach = [orchestrator.attach(bus, Event)]
    logger.info("orchestrateur branché (agents : %s)", ", ".join(sorted(pool)))
    return Orchestration(orchestrator=orchestrator, llm=agents.llm, workers=pool, guardian=agents.guardian, detach=detach)
