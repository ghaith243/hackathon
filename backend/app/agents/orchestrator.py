"""Orchestrateur (pattern Orchestrateur–travailleurs) : il ROUTE, rien d'autre.

1. Règle d'urgence d'abord (sans LLM). Urgence -> superviseur de sûreté, et le routage s'arrête.
2. Sinon, table de routage déterministe : type d'entrée (+ rôle de l'expéditeur) -> agent.
3. Une seule exécution à la fois par (course, agent, type d'entrée) :
   - événement capteur : un doublon arrivé pendant le traitement est ignoré (et tracé) ;
   - message d'une personne : le DERNIER message en attente est traité ensuite, il n'est jamais perdu.
4. L'agent tourne dans sa propre tâche : ni le WebSocket ni le bus n'attendent un agent.
5. L'alerte aussi part dans sa propre tâche, AVANT toute trace : ni un téléphone lent, ni la fermeture
   du WebSocket de l'appelant (annulation) ne peuvent la retarder ou la perdre.

Aucune logique métier ici : pas de calcul de distance, pas de décision d'alerte, pas d'appel au LLM.

Entrées :
- `attach(bus, Event)` : abonnement au bus d'événements de A (on ne lit que `type`, `ride_id`, et
  `distance_m` pour l'approche du chauffeur) ;
- `handle_message(course_id, sender_role, message)` : appelé par la passerelle WebSocket (main.py)
  avec le rôle de la CONNEXION, jamais celui déclaré par le client.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from .emergency import EmergencyRule, EmergencySignal
from .journal import AgentName
from .trace import TraceEmitter

logger = logging.getLogger("rafik.orchestrator")

# --------------------------------------------------------------------------- #
# Table de routage (lisible telle quelle par le jury)
# --------------------------------------------------------------------------- #

EVENT_ROUTES: Mapping[str, AgentName] = {
    "route_deviation": "guardian",
    "destination_moving_away": "guardian",
    "prolonged_stop": "guardian",
    "shock_suspected": "guardian",
    "driver_declared": "guardian",
    "passenger_answered": "guardian",  # bouton d'une question du superviseur (« ça va » / « aide »)
    "ride_state_changed": "guardian",  # remise à zéro, affectation, panne (voir GUARDIAN_RIDE_STATES)
    "driver_approaching": "last_meter",  # nom d'événement à confirmer avec A
}

MESSAGE_ROUTES: Mapping[tuple[str, str], AgentName] = {
    ("user_request", "passenger"): "concierge",  # texte ou voix
    ("user_request", "trusted_contact"): "trusted_copilot",
    ("ride_confirm", "passenger"): "concierge",  # le « oui » (ou le « non ») à une proposition
    ("passenger_answer", "passenger"): "concierge",  # seulement pour les questions du concierge (voir plus bas)
}
# Réponse PARLÉE (user_request.reply_to) à une question qui n'est pas celle du concierge -> gardien. Un bouton
# (passenger_answer) arrive au gardien par l'événement `passenger_answered` du bus. Un éventuel double envoi
# est sans effet : le gardien ne vibre, n'alerte et ne surveille qu'une fois par règle.

# Les questions du concierge ont un identifiant préfixé : une réponse au GARDIEN (A la lui remet) ne lui
# est jamais envoyée par erreur.
CONCIERGE_QUESTION_PREFIX = "cq-"
# Questions du dernier mètre (« j'ai trouvé la voiture » / « je ne la trouve pas ») : réponses -> last_meter.
LAST_METER_QUESTION_PREFIX = "lm-"

# `requested` : remise à zéro (on n'y revient que par là) ; `driver_assigned` : le gardien retient le chauffeur
# (A l'efface en cas de panne) ; `replacement_pending` : panne jugée cohérente par A, le gardien la résout.
GUARDIAN_RIDE_STATES = frozenset({"requested", "driver_assigned", "replacement_pending"})

# Garde de routage, pas un calcul : la distance vient de l'événement publié par A.
LAST_METER_RADIUS_M = 50.0


@dataclass(frozen=True)
class Job:
    """Ce qu'un agent reçoit : la course, le type d'entrée, et l'entrée elle-même (événement ou message)."""

    course_id: str
    kind: str
    payload: Any
    sender_role: str | None = None


class Worker(Protocol):
    name: AgentName

    async def handle(self, job: Job) -> None: ...


AlarmCallback = Callable[[EmergencySignal], Awaitable[None]]
_Key = tuple[str, AgentName, str]


class Orchestrator:
    def __init__(
        self,
        *,
        workers: Mapping[AgentName, Worker],
        emergency: EmergencyRule,
        on_emergency: AlarmCallback,
        trace: TraceEmitter,
        alarm_trace: TraceEmitter | None = None,
    ) -> None:
        self._workers = dict(workers)
        self._emergency = emergency
        self._on_emergency = on_emergency
        self._trace = trace
        # Trace des urgences : à brancher sur le PROCHE SEUL (comme le superviseur de A). Une détresse est
        # silencieuse : ni le passager ni le chauffeur ne doivent la voir passer dans le panneau de trace.
        self._alarm_trace = alarm_trace or trace
        self._running: set[_Key] = set()
        self._pending: dict[_Key, Job] = {}
        self._tasks: set[asyncio.Task[None]] = set()

    # ------------------------------------------------------------------ #
    # Entrées
    # ------------------------------------------------------------------ #

    def attach(self, bus: Any, event_type: type) -> Callable[[], None]:
        """S'abonne à tous les événements du bus de A (`event_type` = sa classe de base `Event`)."""
        return bus.subscribe(event_type, self.handle_event)

    async def handle_event(self, event: Any) -> None:
        course_id, kind = event.ride_id, event.type
        signal = self._emergency.check_event(event)
        if signal is not None:
            self._raise_alarm(signal)
            return
        agent = EVENT_ROUTES.get(kind)
        if agent == "last_meter" and not _within_last_meter(event):
            agent = None
        if kind == "passenger_answered" and _is_concierge_question(getattr(event, "question_id", None)):
            agent = None  # le concierge la reçoit déjà par le message passenger_answer
        elif kind == "passenger_answered" and _is_last_meter_question(getattr(event, "question_id", None)):
            agent = "last_meter"
        if kind == "ride_state_changed" and str(getattr(event, "new", "")) not in GUARDIAN_RIDE_STATES:
            agent = None  # le gardien ne suit que la remise à zéro, l'affectation et la panne
        # Un changement d'état n'est jamais un doublon : une file PAR ÉTAT, pour qu'une remise à zéro et une
        # affectation en attente ne s'écrasent pas l'une l'autre.
        lane = f"{kind}:{getattr(event, 'new', '')}" if kind == "ride_state_changed" else None
        await self._dispatch(Job(course_id, kind, event), agent, keep_latest=lane is not None, lane=lane)

    async def handle_message(self, course_id: str, sender_role: str, message: Any) -> None:
        signal = self._emergency.check_message(course_id, sender_role, message)
        if signal is not None:
            self._raise_alarm(signal)
            return
        kind = getattr(message, "type", "unknown")
        agent = MESSAGE_ROUTES.get((kind, sender_role))
        if agent == "concierge" and kind == "user_request" and (
            _is_last_meter_question(getattr(message, "reply_to", None)) or self._claims("last_meter", course_id, message)
        ):
            agent = "last_meter"  # réponse parlée au dernier mètre, ou « je ne trouve pas la voiture » pendant le guidage
        elif agent == "concierge" and _answers_someone_else(kind, message):
            agent = "guardian" if kind == "user_request" else None
        await self._dispatch(Job(course_id, kind, message, sender_role), agent, keep_latest=True)

    def _claims(self, agent: AgentName, course_id: str, message: Any) -> bool:
        """L'agent revendique-t-il ce message ? (règle de l'agent, synchrone ; une erreur vaut « non »)"""
        claims = getattr(self._workers.get(agent), "claims", None)
        if not callable(claims):
            return False
        try:
            return bool(claims(course_id, message))
        except Exception:
            logger.exception("claims de %s en échec (course %s)", agent, course_id)
            return False

    async def drain(self) -> None:
        """Attend la fin de tous les agents lancés (tests, arrêt propre)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
            # Sans ce `sleep(0)`, le callback qui retire la tâche terminée de `_tasks` n'a jamais son tour et la boucle
            # tourne à vide pour toujours (Python 3.13). Même défaut déjà corrigé dans `EventBus.drain` (core/events.py).
            await asyncio.sleep(0)

    async def close(self, timeout_s: float = 5.0) -> None:
        """Arrêt de l'application : laisse `timeout_s` aux agents en cours, puis ANNULE ceux qui traînent.
        Un appel LLM suspendu ne doit jamais empêcher le serveur de s'arrêter."""
        try:
            await asyncio.wait_for(self.drain(), timeout_s)
        except asyncio.TimeoutError:
            stuck = list(self._tasks)
            logger.warning("arrêt : %d agent(s) encore en cours après %g s, annulés", len(stuck), timeout_s)
            for task in stuck:
                task.cancel()
            await asyncio.gather(*stuck, return_exceptions=True)

    # ------------------------------------------------------------------ #
    # Urgence
    # ------------------------------------------------------------------ #

    def _raise_alarm(self, signal: EmergencySignal) -> None:
        """Synchrone : la tâche d'alerte existe avant que l'appelant ne puisse être suspendu ou annulé."""
        self._spawn(self._alarm(signal))

    async def _alarm(self, signal: EmergencySignal) -> None:
        try:
            await self._on_emergency(signal)  # le superviseur d'abord, la trace ensuite
        except Exception:
            # Ne jamais avaler en silence : c'est l'alerte la plus importante du système.
            logger.critical(
                "ALERTE NON TRANSMISE au superviseur (course %s, %s)", signal.course_id, signal.kind, exc_info=True
            )
        finally:
            await self._alarm_trace.decision(
                signal.course_id, "emergency_rule", "emergency", f"{signal.kind} ({signal.source}) -> superviseur"
            )

    # ------------------------------------------------------------------ #
    # Routage et anti-doublon
    # ------------------------------------------------------------------ #

    async def _dispatch(
        self, job: Job, agent: AgentName | None, *, keep_latest: bool, lane: str | None = None
    ) -> None:
        if agent is None or agent not in self._workers:
            await self._trace.decision(job.course_id, "orchestrator", "ignored", f"{job.kind} : aucun agent")
            return
        key: _Key = (job.course_id, agent, lane or job.kind)
        if key in self._running:
            if keep_latest:
                self._pending[key] = job
                await self._trace.decision(job.course_id, "orchestrator", "queued", f"{job.kind} -> {agent} (en attente)")
            else:
                await self._trace.decision(job.course_id, "orchestrator", "ignored", f"{job.kind} -> {agent} déjà en cours")
            return
        # Aucun `await` entre le test, l'ajout et la création de la tâche : la clé ne peut pas rester
        # bloquée (le `finally` de _run_series la libère toujours), et deux entrées ne se croisent pas.
        self._running.add(key)
        task = self._spawn(self._run_series(key, self._workers[agent], job))
        # Filet : une tâche annulée AVANT son premier pas n'exécute jamais son `finally`.
        task.add_done_callback(lambda _: self._running.discard(key))

    def _spawn(self, coro: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)  # référence forte : sinon la tâche peut être ramassée avant la fin
        task.add_done_callback(self._tasks.discard)
        return task

    async def _run_series(self, key: _Key, worker: Worker, job: Job | None) -> None:
        try:
            if job is not None:
                await self._trace.decision(job.course_id, "orchestrator", "route", f"{job.kind} -> {worker.name}")
            while job is not None:
                try:
                    await worker.handle(job)
                except Exception:
                    logger.exception("agent %s en échec (course %s, %s)", worker.name, job.course_id, job.kind)
                job = self._pending.pop(key, None)
        finally:
            self._running.discard(key)


def _answers_someone_else(kind: str, message: Any) -> bool:
    """Réponse (touche ou parole) à une question qui n'est pas celle du concierge (ex. le gardien)."""
    if kind == "passenger_answer":
        question_id = getattr(message, "question_id", None)
    elif kind == "user_request":
        question_id = getattr(message, "reply_to", None)
        if question_id is None:
            return False  # demande ordinaire
    else:
        return False
    return not _is_concierge_question(question_id)


def _is_concierge_question(question_id: Any) -> bool:
    return str(question_id).startswith(CONCIERGE_QUESTION_PREFIX)


def _is_last_meter_question(question_id: Any) -> bool:
    return question_id is not None and str(question_id).startswith(LAST_METER_QUESTION_PREFIX)


def _within_last_meter(event: Any) -> bool:
    distance = getattr(event, "distance_m", None)
    return isinstance(distance, (int, float)) and distance <= LAST_METER_RADIUS_M
