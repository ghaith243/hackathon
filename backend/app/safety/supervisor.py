"""Superviseur de sûreté : relie les événements du bus à la matrice (A-08) et à l'escalade, sans LLM.

    événements du bus → faits de la course → decide() → question au passager / escalade → trusted_alert

Principes (CLAUDE.md) :
- RÈGLES D'ABORD : tout ce qui touche à la sûreté est du code déterministe. Le gardien (LLM, dossier B) est
  optionnel : il peut REFORMULER la question ou ACCÉLÉRER une escalade en cours, jamais l'annuler (`Advice` n'a
  aucun champ d'annulation et `EscalationRun` n'a aucune méthode d'annulation). Sans avis à temps, ou si le
  gardien plante : MODE DÉGRADÉ = phrase préenregistrée + escalade selon les minuteries. C'est le comportement
  par défaut tant que le gardien n'est pas branché.
- Le niveau ne redescend jamais : une fois monté, il reste. Seule la remise à zéro de la démo (`reset`) repart de
  zéro ; les notifications d'une escalade lancée avant le reset sont alors IGNORÉES (numéro de génération), sans
  annuler l'escalade elle-même. L'arrivée de la course n'arrête rien.
- Confidentialité : la question va au passager seul, l'alerte au proche seul (`trusted_alert`), la trace au proche
  seul. Une alerte silencieuse (détresse) ne dit rien au passager ni au chauffeur.
- Textes en français, PROVISOIRES : F doit fournir les phrases préenregistrées en darija.

Canaux (A-01b, A-13) :
- chauffeur (N2) et proche (N3) : message `escalation_update` ; le proche reçoit aussi le `trusted_alert` avec la position ;
- opérateur humain (N4) : file d'incidents `OperatorChannel` (API HTTP `/operator/…`), qui seule peut CLORE un incident ;
- accusés : `acknowledge` (message `escalation_ack` du chauffeur ou du proche) ;
- partage : le proche ne reçoit rien que le passager n'ait autorisé (`SharingPolicy`). Avec « jamais », le maillon proche
  est « non livrable » et la chaîne passe du chauffeur (N2) à l'opérateur (N4) ;
- mode « degraded » tant qu'aucun avis du gardien (LLM) n'est arrivé à temps : phrases préenregistrées et minuteries.
Un maillon sans canal ou injoignable est noté « non livrable » dans la trace, jamais « prévenu » à tort, et la chaîne
passe aussitôt au suivant.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Protocol

from ..core.alerts import Alert, AlertFacts, Decision, DestinationTrend, DriverDeclarationKind, Level, PassengerResponse, decide
from ..core.escalation import (
    EscalationChain,
    EscalationDelays,
    EscalationRun,
    Link,
    Waiter,
    wait_for_any,
)
from ..core.events import (
    DestinationMovingAwayEvent,
    DistressReceivedEvent,
    DriverDeclaredEvent,
    EventBus,
    PassengerAnsweredEvent,
    ProlongedStopEvent,
    RideStateChangedEvent,
    RouteDeviationEvent,
    ShockSuspectedEvent,
)
from ..core.ride import RideError, RideRegistry
from ..core.rooms import RoomManager
from ..core.sharing import SharingPolicy
from ..geo.monitor import MonitorConfig
from ..protocol import AgentTrace, Choice, EscalationUpdate, GuardianQuestion, Place, RideState, Role, TrustedAlert
from .operator import OperatorChannel

logger = logging.getLogger("rafik.safety")

Sleep = Callable[[float], Awaitable[None]]

# Identifiants des choix de la question du gardien (contrat : exemple `ok` / `help`).
CHOICE_OK = "ok"
CHOICE_HELP = "help"

# Phrases préenregistrées (français PROVISOIRE, à remplacer par les phrases en darija de F).
QUESTION_CHOICES = (
    Choice(id=CHOICE_OK, label="Oui, tout va bien"),
    Choice(id=CHOICE_HELP, label="Non, j'ai besoin d'aide"),
)
QUESTION_TEXT = {
    "route_deviation": "La voiture s'écarte de l'itinéraire prévu. Tout va bien ?",
    "unexpected_stop": "La voiture est arrêtée depuis un moment. Tout va bien ?",
    "impact": "Un choc a été détecté. Tout va bien ?",
    "breakdown": "Le chauffeur signale une panne. Tout va bien ?",
    "other": "Nous avons détecté quelque chose d'inhabituel. Tout va bien ?",
}
# Règle de la matrice → déclencheur de la question (contrat : `trigger`).
_TRIGGER_OF_RULE = {
    "deviation": "route_deviation",
    "moving_away": "route_deviation",
    "prolonged_stop": "unexpected_stop",
    "shock": "impact",
    "breakdown": "breakdown",
}
MAX_WORDING_CHARS = 300  # longueur maximale d'une reformulation du gardien acceptée
# Maillon de la chaîne → niveau annoncé dans `escalation_update` (contrat : N1 passager … N4 opérateur).
_LEVEL_OF_LINK = {Link.PASSENGER: "N1", Link.DRIVER: "N2", Link.TRUSTED_CONTACT: "N3", Link.OPERATOR: "N4"}
_ROLE_OF_LINK = {Link.PASSENGER: Role.PASSENGER, Link.DRIVER: Role.DRIVER, Link.TRUSTED_CONTACT: Role.TRUSTED_CONTACT}


class NotDeliverable(Exception):
    """Ce maillon de la chaîne n'a aucun canal dans le contrat v1 : il est noté en échec, pas « prévenu »."""


# --------------------------------------------------------------------------- #
# Gardien (optionnel) et configuration
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Advice:
    """Avis du gardien de trajet. Il peut reformuler et accélérer ; il ne peut PAS annuler ni abaisser un niveau."""

    wording: str | None = None  # nouvelle formulation de la question au passager
    accelerate: bool = False  # passer au maillon suivant sans attendre les délais


class GuardianAdvisor(Protocol):
    async def advise(self, ride_id: str, decision: Decision, facts: AlertFacts) -> Advice | None: ...


@dataclass(frozen=True, kw_only=True)
class SupervisorConfig:
    delays: EscalationDelays = field(default_factory=EscalationDelays)  # T1/T2/T3 : PROVISOIRES (cf. escalation.py)
    # Temps laissé au gardien pour donner son avis avant le mode dégradé (CLAUDE.md : « avis en ≤ 8 s »).
    advice_timeout_s: float = 8.0
    # Après une déclaration de panne, délai avant de vérifier que la voiture est bien à l'arrêt. PROVISOIRE :
    # un peu plus que l'intervalle d'émission des positions de démo.
    stop_check_s: float = 2.0

    def __post_init__(self) -> None:
        if not self.advice_timeout_s > 0:
            raise ValueError("advice_timeout_s doit être > 0")
        if not self.stop_check_s >= 0:
            raise ValueError("stop_check_s doit être >= 0")


# --------------------------------------------------------------------------- #
# État par course
# --------------------------------------------------------------------------- #


@dataclass
class _RideSafety:
    generation: int
    facts: AlertFacts = field(default_factory=AlertFacts)
    level: Level = Level.NONE  # niveau le plus haut atteint : il ne redescend jamais
    position: Place | None = None
    question_id: str | None = None  # question posée et pas encore répondue (par bouton)
    question_count: int = 0
    timer: asyncio.Task[None] | None = None
    tasks: set[asyncio.Task[None]] = field(default_factory=set)
    runs: list[EscalationRun] = field(default_factory=list)
    notified: set[tuple[Link, Level]] = field(default_factory=set)
    replacement_requested: bool = False
    advice_received: bool = False  # un avis du gardien est arrivé à temps : mode « normal » ; sinon « degraded »

    @property
    def mode(self) -> str:
        return "normal" if self.advice_received else "degraded"

    def cancel_tasks(self) -> None:
        """Annule les minuteries du superviseur lui-même (jamais une escalade)."""
        for task in [self.timer, *self.tasks]:
            if task is not None and not task.done():
                task.cancel()
        self.timer = None
        self.tasks.clear()


class SafetySupervisor:
    def __init__(
        self,
        bus: EventBus,
        rooms: RoomManager,
        rides: RideRegistry,
        *,
        config: SupervisorConfig | None = None,
        advisor: GuardianAdvisor | None = None,
        sleep: Sleep = asyncio.sleep,
        waiter: Waiter = wait_for_any,
        stop_speed_mps: float | None = None,
        sharing: SharingPolicy | None = None,
        operator: OperatorChannel | None = None,
    ) -> None:
        self._sharing = sharing
        self._operator = operator
        self._bus = bus
        self._rooms = rooms
        self._rides = rides
        self.config = config or SupervisorConfig()
        self._advisor = advisor
        self._sleep = sleep
        self._waiter = waiter
        self._stop_speed = MonitorConfig().stop_speed_mps if stop_speed_mps is None else stop_speed_mps
        self._states: dict[str, _RideSafety] = {}
        self._generations: dict[str, int] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._unsubscribe: list[Callable[[], None]] = []

    # ------------------------------------------------------------------ cycle de vie

    def start(self) -> None:
        """S'abonne au bus. Sans effet si déjà démarré."""
        if self._unsubscribe:
            return
        sub = self._bus.subscribe
        self._unsubscribe = [
            sub(RouteDeviationEvent, self._on_deviation),
            sub(DestinationMovingAwayEvent, self._on_moving_away),
            sub(ProlongedStopEvent, self._on_prolonged_stop),
            sub(ShockSuspectedEvent, self._on_shock),
            sub(DriverDeclaredEvent, self._on_driver_declared),
            sub(PassengerAnsweredEvent, self._on_passenger_answered),
            sub(DistressReceivedEvent, self._on_distress),
            sub(RideStateChangedEvent, self._on_ride_state),
        ]

    async def shutdown(self) -> None:
        """Arrêt de l'application : se désabonne et annule les minuteries du superviseur."""
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe = []
        for state in self._states.values():
            state.cancel_tasks()

    def set_advisor(self, advisor: GuardianAdvisor | None) -> None:
        """Branche le gardien APRÈS la construction : il lit les faits du superviseur, qui doit donc exister d'abord."""
        self._advisor = advisor

    def mode(self, ride_id: str) -> str:
        """« normal » si un avis du gardien est arrivé à temps pour cette course, sinon « degraded »."""
        state = self._states.get(ride_id)
        return "degraded" if state is None else state.mode

    def level(self, ride_id: str) -> Level:
        state = self._states.get(ride_id)
        return Level.NONE if state is None else state.level

    def facts(self, ride_id: str) -> AlertFacts:
        state = self._states.get(ride_id)
        return AlertFacts() if state is None else state.facts

    def runs(self, ride_id: str) -> list[EscalationRun]:
        state = self._states.get(ride_id)
        return [] if state is None else list(state.runs)

    # ------------------------------------------------------------------ événements → faits

    def _lock(self, ride_id: str) -> asyncio.Lock:
        return self._locks.setdefault(ride_id, asyncio.Lock())

    def _state(self, ride_id: str) -> _RideSafety:
        if ride_id not in self._states:
            self._states[ride_id] = _RideSafety(generation=self._generations.get(ride_id, 0))
        return self._states[ride_id]

    async def _apply(self, ride_id: str, **changes: object) -> None:
        async with self._lock(ride_id):
            state = self._state(ride_id)
            state.facts = dataclasses.replace(state.facts, **changes)
            await self._reevaluate(ride_id, state)

    @staticmethod
    def _remember_position(state: _RideSafety, lat: float | None, lon: float | None) -> None:
        if lat is not None and lon is not None:
            state.position = Place(lat=lat, lon=lon)

    async def _on_deviation(self, event: RouteDeviationEvent) -> None:
        self._remember_position(self._state(event.ride_id), event.lat, event.lon)
        await self._apply(event.ride_id, deviation=True)

    async def _on_moving_away(self, event: DestinationMovingAwayEvent) -> None:
        self._remember_position(self._state(event.ride_id), event.lat, event.lon)
        await self._apply(event.ride_id, destination_trend=DestinationTrend.MOVING_AWAY)

    async def _on_prolonged_stop(self, event: ProlongedStopEvent) -> None:
        self._remember_position(self._state(event.ride_id), event.lat, event.lon)
        await self._apply(event.ride_id, prolonged_stop=True, vehicle_stopped=True)

    async def _on_shock(self, event: ShockSuspectedEvent) -> None:
        self._remember_position(self._state(event.ride_id), event.lat, event.lon)
        await self._apply(event.ride_id, shock=True)

    async def _on_distress(self, event: DistressReceivedEvent) -> None:
        self._remember_position(self._state(event.ride_id), event.lat, event.lon)
        await self._apply(event.ride_id, distress=True)

    async def _on_driver_declared(self, event: DriverDeclaredEvent) -> None:
        kind = DriverDeclarationKind(event.kind)
        await self._apply(event.ride_id, driver_declaration=kind, vehicle_stopped=self._facts_stopped(event.ride_id))
        if kind == DriverDeclarationKind.BREAKDOWN:
            # La voiture peut mettre un instant à s'arrêter : on revérifie sur la dernière position reçue.
            self._spawn(event.ride_id, self._recheck_stop(event.ride_id, self._state(event.ride_id).generation))

    def _facts_stopped(self, ride_id: str) -> bool:
        state = self._state(ride_id)
        return state.facts.vehicle_stopped or self._vehicle_is_stopped(ride_id)

    def _vehicle_is_stopped(self, ride_id: str) -> bool:
        position = self._rooms.last_position(ride_id)
        return position is not None and position.speed_mps is not None and position.speed_mps < self._stop_speed

    async def _recheck_stop(self, ride_id: str, generation: int) -> None:
        await self._sleep(self.config.stop_check_s)
        async with self._lock(ride_id):
            state = self._states.get(ride_id)
            if state is None or state.generation != generation or state.facts.vehicle_stopped:
                return
            if self._vehicle_is_stopped(ride_id):
                state.facts = dataclasses.replace(state.facts, vehicle_stopped=True)
                await self._reevaluate(ride_id, state)

    async def _on_passenger_answered(self, event: PassengerAnsweredEvent) -> None:
        async with self._lock(event.ride_id):
            state = self._states.get(event.ride_id)
            if state is None or state.question_id is None or event.question_id != state.question_id:
                return  # réponse à une ancienne question, ou aucune question posée : ignorée
            # Seuls les boutons sont interprétés. Une réponse libre ne change NI le niveau NI les minuteries :
            # sans le gardien on ne sait pas la comprendre, et une parole ne doit jamais lever une alerte.
            if event.choice_id == CHOICE_OK:
                response = PassengerResponse.OK
            elif event.choice_id == CHOICE_HELP:
                response = PassengerResponse.NEEDS_HELP
            else:
                logger.info("réponse libre ignorée par le superviseur (ride=%s)", event.ride_id)
                return
            state.question_id = None
            if state.timer is not None:
                state.timer.cancel()
                state.timer = None
            state.facts = dataclasses.replace(state.facts, passenger=response)
            if response == PassengerResponse.OK:
                for run in state.runs:  # « tout va bien » : acquittement, qui ne clôt que si la situation n'est pas verrouillée
                    run.acknowledge(Link.PASSENGER)
            await self._reevaluate(event.ride_id, state)

    async def _on_ride_state(self, event: RideStateChangedEvent) -> None:
        if event.new != RideState.REQUESTED:
            return  # seul `reset` ramène une course à `requested` ; ni l'arrivée ni l'annulation n'arrêtent la sûreté
        async with self._lock(event.ride_id):
            state = self._states.pop(event.ride_id, None)
            if state is not None:
                state.cancel_tasks()
            self._generations[event.ride_id] = self._generations.get(event.ride_id, 0) + 1
            if self._sharing is not None:
                self._sharing.close_incident(event.ride_id)
            if self._operator is not None:
                self._operator.close(event.ride_id, by="reset")

    def _spawn(self, ride_id: str, coro: Awaitable[None]) -> None:
        state = self._state(ride_id)
        task = asyncio.ensure_future(coro)
        state.tasks.add(task)
        task.add_done_callback(state.tasks.discard)

    # ------------------------------------------------------------------ décision et actions

    async def _reevaluate(self, ride_id: str, state: _RideSafety) -> None:
        """Appelé sous le verrou de la course : décide, puis agit si le niveau monte."""
        decision = decide(state.facts)
        rose = decision.level > state.level
        if rose:
            state.level = decision.level
            await self._trace(ride_id, "decision", args={"level": decision.level.label, "rules": list(decision.rules)}, result=decision.reason)
        if decision.replacement and not state.replacement_requested:
            state.replacement_requested = True
            await self._request_replacement(ride_id)
        if not rose:
            return
        if decision.silent:
            logger.warning("alerte silencieuse ride=%s niveau=%s", ride_id, decision.level.label)
        if decision.level == Level.WATCH:
            await self._ask_passenger(ride_id, state, decision)
        elif decision.level >= Level.ALERT:
            self._start_escalation(ride_id, state, decision)

    async def _request_replacement(self, ride_id: str) -> None:
        """Panne avec voiture à l'arrêt : la course passe en `replacement_pending` (si la machine à états l'autorise)."""
        try:
            await self._rides.transition(ride_id, RideState.REPLACEMENT_PENDING, reason="driver_breakdown")
        except RideError as exc:
            logger.info("remplacement non enregistré (%s) ride=%s", type(exc).__name__, ride_id)

    async def _ask_passenger(self, ride_id: str, state: _RideSafety, decision: Decision) -> None:
        """Pose la question préenregistrée au passager et arme le délai T1.

        Avec un gardien branché, son avis (≤ 8 s) est attendu HORS du verrou de la course : un choc qui survient
        pendant l'attente n'est jamais retardé. Sans gardien, ou s'il ne répond pas à temps : phrase préenregistrée.
        """
        if decision.silent or state.question_id is not None:
            return
        trigger = self._trigger(decision)
        if self._advisor is None:
            await self._send_question(ride_id, state, trigger, QUESTION_TEXT[trigger])
        else:
            self._spawn(ride_id, self._ask_after_advice(ride_id, state.generation, decision, state.facts, trigger))

    @staticmethod
    def _trigger(decision: Decision) -> str:
        return _TRIGGER_OF_RULE.get(decision.rules[0], "other") if decision.rules else "other"

    async def _ask_after_advice(self, ride_id: str, generation: int, decision: Decision, facts: AlertFacts, trigger: str) -> None:
        advice = await self._get_advice(ride_id, decision, facts)
        self._note_advice(ride_id, generation, advice)
        text = QUESTION_TEXT[trigger]
        if advice is not None and advice.wording and 0 < len(advice.wording) <= MAX_WORDING_CHARS:
            text = advice.wording
        async with self._lock(ride_id):
            state = self._states.get(ride_id)
            if state is None or state.generation != generation or state.question_id is not None:
                return  # remise à zéro, ou la chaîne d'escalade a déjà posé la question entre-temps
            await self._send_question(ride_id, state, trigger, text)

    async def _send_question(self, ride_id: str, state: _RideSafety, trigger: str, text: str) -> None:
        state.question_count += 1
        question_id = f"q-{state.generation}-{state.question_count}"
        timeout_s = max(1, math.ceil(self.config.delays.passenger_s))
        state.question_id = question_id
        question = GuardianQuestion(
            question_id=question_id, trigger=trigger, text=text, choices=list(QUESTION_CHOICES), timeout_s=timeout_s
        )
        await self._rooms.send_to_role(ride_id, Role.PASSENGER, question)
        await self._trace(ride_id, "ask_passenger", tool="ask_passenger", args={"question_id": question_id}, result="sent")
        state.timer = asyncio.ensure_future(self._question_timeout(ride_id, state.generation, question_id, timeout_s))

    async def _question_timeout(self, ride_id: str, generation: int, question_id: str, timeout_s: float) -> None:
        await self._sleep(timeout_s)
        async with self._lock(ride_id):
            state = self._states.get(ride_id)
            if state is None or state.generation != generation or state.question_id != question_id:
                return  # répondue, ou course remise à zéro
            state.timer = None
            state.facts = dataclasses.replace(state.facts, passenger=PassengerResponse.NO_RESPONSE)
            await self._reevaluate(ride_id, state)

    async def _get_advice(self, ride_id: str, decision: Decision, facts: AlertFacts) -> Advice | None:
        """Avis du gardien dans le délai imparti ; sinon (absent, lent, en panne) : None = mode dégradé."""
        if self._advisor is None:
            return None
        try:
            return await asyncio.wait_for(self._advisor.advise(ride_id, decision, facts), self.config.advice_timeout_s)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — la sûreté ne dépend jamais de la disponibilité du LLM
            logger.warning("avis du gardien indisponible (%s) : mode dégradé, ride=%s", type(exc).__name__, ride_id)
            return None

    def _start_escalation(self, ride_id: str, state: _RideSafety, decision: Decision) -> None:
        alert = Alert.of(ride_id, decision, datetime.now(timezone.utc))
        chain = EscalationChain(self._make_notifier(ride_id, state.generation), self.config.delays, waiter=self._waiter)
        run = chain.start(alert)
        state.runs.append(run)
        if self._sharing is not None:
            self._sharing.open_incident(ride_id)  # « seulement en cas d'alerte » : le proche peut maintenant tout recevoir
        if self._advisor is not None:
            self._spawn(ride_id, self._advise_run(ride_id, state.generation, run, decision, state.facts))

    def _note_advice(self, ride_id: str, generation: int, advice: Advice | None) -> None:
        """Un avis reçu à temps fait passer la course en mode « normal » ; son absence laisse « degraded »."""
        state = self._states.get(ride_id)
        if advice is not None and state is not None and state.generation == generation:
            state.advice_received = True

    async def _advise_run(
        self, ride_id: str, generation: int, run: EscalationRun, decision: Decision, facts: AlertFacts
    ) -> None:
        """Le gardien peut seulement ACCÉLÉRER une escalade déjà lancée (sans l'attendre)."""
        advice = await self._get_advice(ride_id, decision, facts)
        self._note_advice(ride_id, generation, advice)
        if advice is not None and advice.accelerate:
            run.accelerate()
            await self._trace(ride_id, "accelerate", result="demandé par le gardien")

    # ------------------------------------------------------------------ notifications

    def _make_notifier(self, ride_id: str, generation: int) -> Callable[[Link, Alert], Awaitable[None]]:
        async def notify(link: Link, alert: Alert) -> None:
            state = self._states.get(ride_id)
            if state is None or state.generation != generation:
                return  # escalade d'avant un reset : notification ignorée (l'escalade n'est pas annulée)
            key = (link, alert.level)
            if key in state.notified:
                return  # déjà prévenu à ce niveau
            state.notified.add(key)
            try:
                await self._deliver(ride_id, state, link, alert)
            except NotDeliverable as exc:
                await self._trace(ride_id, "notify", tool=link.value, result=f"non livrable : {exc}")
                raise
            await self._trace(ride_id, "notify", tool=link.value, result="envoyé")

        return notify

    def _position_of(self, ride_id: str, state: _RideSafety) -> Place | None:
        if state.position is not None:
            return state.position
        last = self._rooms.last_position(ride_id)
        return Place(lat=last.lat, lon=last.lon) if last is not None else None

    async def _send_update(
        self, ride_id: str, state: _RideSafety, link: Link, reason: str, *, status: str = "open"
    ) -> int:
        """`escalation_update` au rôle de ce maillon. Retourne le nombre de téléphones atteints."""
        message = EscalationUpdate(
            level=_LEVEL_OF_LINK[link],
            status=status,
            reason=reason[:300],
            mode=state.mode,
            ts=datetime.now(timezone.utc),
        )
        return await self._rooms.send_to_role(ride_id, _ROLE_OF_LINK[link], message)

    async def _deliver(self, ride_id: str, state: _RideSafety, link: Link, alert: Alert) -> None:
        reason = alert.decision.reason
        if link is Link.PASSENGER:
            async with self._lock(ride_id):
                if state.question_id is None and not alert.decision.silent:
                    trigger = self._trigger(alert.decision)
                    await self._send_question(ride_id, state, trigger, QUESTION_TEXT[trigger])
            if not alert.decision.silent:
                await self._send_update(ride_id, state, link, reason)
        elif link is Link.TRUSTED_CONTACT:
            if self._sharing is not None and not self._sharing.contact_can_receive_alerts(ride_id):
                raise NotDeliverable("le passager a choisi de ne pas partager avec son proche")
            position = self._position_of(ride_id, state)
            message = TrustedAlert(
                level="critical" if alert.level >= Level.EMERGENCY else "warning",
                text=alert.decision.reason + (" Dernière position connue ci-jointe." if position else ""),
                position=position,
                ts=alert.at,
            )
            await self._rooms.send_to_role(ride_id, Role.TRUSTED_CONTACT, message)
            await self._send_update(ride_id, state, link, reason)
        elif link is Link.DRIVER:
            if await self._send_update(ride_id, state, link, reason) == 0:
                raise NotDeliverable("aucun téléphone de chauffeur n'est connecté")
        else:
            if self._operator is None:
                raise NotDeliverable("aucun canal vers l'opérateur humain")
            self._operator.notify(
                ride_id,
                level=alert.level.label,
                reason=reason,
                silent=alert.decision.silent,
                mode=state.mode,
                position=self._position_of(ride_id, state),
                at=alert.at,
            )

    # ------------------------------------------------------------------ accusés et clôture

    async def acknowledge(self, ride_id: str, link: Link, *, false_alarm: bool = False) -> bool:
        """Accusé du chauffeur ou du proche (`escalation_ack`). Retourne True si l'escalade est close par cet accusé.

        Toujours enregistré ; ne clôt que si le maillon en a le droit (cf. `Step.can_close`)."""
        async with self._lock(ride_id):
            state = self._states.get(ride_id)
            if state is None or not state.runs:
                return False  # rien à acquitter
            closed = False
            for run in state.runs:
                closed = run.acknowledge(link) or closed
            outcome = "fausse alerte signalée" if false_alarm else ("prise en charge" if closed else "enregistré, ne clôt rien")
            await self._trace(ride_id, "acknowledge", tool=link.value, result=outcome)
            return closed

    async def close_incident(self, ride_id: str, *, by: str = "operator", note: str | None = None) -> bool:
        """Clôture par l'OPÉRATEUR (seule clôture permise avec le retour à la normale de la démo). Retourne False
        s'il n'y avait rien à clore. Les maillons déjà prévenus reçoivent `escalation_update` `closed`."""
        async with self._lock(ride_id):
            state = self._states.pop(ride_id, None)
            incident = self._operator.close(ride_id, by=by, note=note) if self._operator is not None else None
            if state is None and incident is None:
                return False
            self._generations[ride_id] = self._generations.get(ride_id, 0) + 1
            if self._sharing is not None:
                self._sharing.close_incident(ride_id)
            self._rooms.close_alerts(ride_id)
            if state is not None:
                state.cancel_tasks()
                links = {link for (link, _level) in state.notified if link in _ROLE_OF_LINK}
                for link in (Link.PASSENGER, Link.DRIVER, Link.TRUSTED_CONTACT):
                    if link in links:
                        await self._send_update(ride_id, state, link, "Incident clos par l'opérateur.", status="closed")
            return True

    async def _trace(
        self,
        ride_id: str,
        action: str,
        *,
        tool: str | None = None,
        args: dict | None = None,
        result: str | None = None,
    ) -> None:
        """Ligne de trace (panneau de démo). Au proche seul : le chauffeur ne doit pas suivre l'escalade."""
        message = AgentTrace(
            agent="emergency_rule",
            action=action[:100],
            tool=tool,
            args=args,
            result=None if result is None else result[:500],
            ts=datetime.now(timezone.utc),
        )
        await self._rooms.send_to_role(ride_id, Role.TRUSTED_CONTACT, message)
