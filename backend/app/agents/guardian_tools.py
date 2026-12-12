"""Outils du gardien de trajet.

Règle d'or : le LLM choisit QUOI vérifier, QUOI demander et COMMENT le dire ; le code décide de la gravité.
- `get_alert_level` ne prend AUCUN argument : les faits sont rassemblés par le code, le niveau vient de la
  matrice de A (app/core/alerts.py). Le LLM ne peut ni fournir un fait ni imposer un niveau.
- `ask_passenger` ne pose que 3 questions sensorielles écrites ici (le passager aveugle ne peut pas juger un
  trajet). Aucune réponse ne vaut « tout va bien » : une parole ne peut jamais faire baisser une alerte.
- `alert_relative` / `alert_operator` sont des outils sensibles : le code ne les autorise que si la matrice,
  recalculée au moment de l'appel, le justifie. Le niveau du message au proche est fixé par le code.

Le monde extérieur passe par trois interfaces (RideMonitor, PassengerLine, Responders) : les tests les
remplacent par des faux, la passerelle de A les branche sur le moniteur GPS et les WebSockets.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated, Any, Literal, Protocol

from pydantic import Field

from app.core.alerts import AlertFacts, Decision, Level, PassengerResponse, decide

from .journal import Authorization
from .tools import Tool, ToolArgs, ToolContext, ToolRegistry

Trend = Literal["approaching", "moving_away", "unknown"]
DeclarationKind = Literal["traffic", "detour", "breakdown", "accident"]
QuestionId = Literal["vehicle_stopped", "driver_explained", "felt_shock"]

QUESTION_TIMEOUT_S = 20.0  # sans réponse dans ce délai : « pas de réponse » (fait relever le niveau)
TOOL_TIMEOUT_MARGIN_S = 2.0
GUARDIAN = frozenset({"guardian"})

# Niveau de la matrice -> niveau du message `trusted_alert` (contrat). En dessous d'ALERT : pas d'alerte.
RELATIVE_LEVELS: Mapping[Level, Literal["warning", "critical"]] = {Level.ALERT: "warning", Level.EMERGENCY: "critical"}

# Anomalie -> `trigger` du message guardian_question (contrat).
TRIGGERS: Mapping[str, str] = {
    "route_deviation": "route_deviation",
    "destination_moving_away": "route_deviation",
    "prolonged_stop": "unexpected_stop",
    "shock_suspected": "impact",
}


# --------------------------------------------------------------------------- #
# Faits et interfaces avec le monde extérieur
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class RouteStatus:
    """Faits calculés par le moniteur de A (jamais par le LLM)."""

    off_route: bool
    deviation_m: float | None
    destination_trend: Trend
    distance_to_destination_m: float | None
    vehicle_stopped: bool
    stopped_for_s: float
    prolonged_stop: bool
    shock_detected: bool
    distress_active: bool = False  # alerte silencieuse en cours : ne rien dire au passager ni au chauffeur


@dataclass(frozen=True)
class DriverStatement:
    kind: DeclarationKind
    details: str | None = None


@dataclass(frozen=True)
class SensoryQuestion:
    id: QuestionId
    text: str  # lu à voix haute : court et calme
    choices: tuple[tuple[str, str], ...]  # (id, libellé) ; « help » toujours présent
    help_choices: frozenset[str]  # choix qui valent « le passager demande de l'aide »

    def label(self, choice_id: str) -> str | None:
        return dict(self.choices).get(choice_id)


_HELP = ("help", "J'ai besoin d'aide")

QUESTIONS: Mapping[str, SensoryQuestion] = {
    "vehicle_stopped": SensoryQuestion(
        "vehicle_stopped",
        "La voiture est-elle à l'arrêt ?",
        (("yes", "Oui, elle est arrêtée"), ("no", "Non, elle roule"), _HELP),
        frozenset({"help"}),
    ),
    "driver_explained": SensoryQuestion(
        "driver_explained",
        "Le chauffeur vous a-t-il expliqué ce qui se passe ?",
        (("yes", "Oui, il m'a expliqué"), ("no", "Non, il n'a rien dit"), _HELP),
        frozenset({"help"}),
    ),
    "felt_shock": SensoryQuestion(
        "felt_shock",
        "Avez-vous ressenti un choc ?",
        (("no", "Non"), ("yes", "Oui, un choc"), _HELP),
        frozenset({"yes", "help"}),  # un choc ressenti compte comme une demande d'aide
    ),
}


class RideMonitor(Protocol):
    async def route_status(self, course_id: str) -> RouteStatus: ...

    async def driver_declaration(self, course_id: str) -> DriverStatement | None: ...


class PassengerLine(Protocol):
    async def ask(self, course_id: str, question: SensoryQuestion, trigger: str) -> str | None:
        """Envoie guardian_question, renvoie le choice_id reçu, ou None sans réponse."""
        ...

    async def tell(self, course_id: str, text: str) -> None: ...


class Responders(Protocol):
    async def call_driver(self, course_id: str, text: str) -> None: ...

    async def alert_relative(self, course_id: str, level: Literal["warning", "critical"], text: str) -> None: ...

    async def alert_operator(self, course_id: str, reason: str) -> None: ...


# --------------------------------------------------------------------------- #
# Arguments (ce que le LLM a le droit de fournir, et rien d'autre)
# --------------------------------------------------------------------------- #


class NoArgs(ToolArgs):
    pass


class AskPassengerArgs(ToolArgs):
    question: QuestionId


class TellPassengerArgs(ToolArgs):
    text: Annotated[str, Field(min_length=1, max_length=200)]


class CallDriverArgs(ToolArgs):
    text: Annotated[str, Field(min_length=1, max_length=200)]


class AlertRelativeArgs(ToolArgs):
    text: Annotated[str, Field(min_length=1, max_length=300)]  # le niveau, lui, est fixé par le code


class AlertOperatorArgs(ToolArgs):
    reason: Annotated[str, Field(min_length=1, max_length=300)]


# --------------------------------------------------------------------------- #
# Dossier de la course (mémoire du gardien, côté code)
# --------------------------------------------------------------------------- #

_SILENT = "alerte silencieuse en cours : ne rien dire au passager ni au chauffeur"

_SEVERITY = {PassengerResponse.NOT_ASKED: 0, PassengerResponse.NO_RESPONSE: 1, PassengerResponse.NEEDS_HELP: 2}


@dataclass
class _CaseFile:
    # La réponse la plus inquiétante de la course est conservée : une réponse ultérieure ne l'efface pas.
    passenger: PassengerResponse = PassengerResponse.NOT_ASKED
    trigger: str = "other"
    relative_alerted_at: Level | None = None
    operator_alerted: bool = False


class GuardianToolbox:
    def __init__(
        self,
        *,
        monitor: RideMonitor,
        line: PassengerLine,
        responders: Responders,
        question_timeout_s: float = QUESTION_TIMEOUT_S,
    ) -> None:
        self.monitor = monitor
        self.line = line
        self.responders = responders
        self._question_timeout_s = question_timeout_s
        self._cases: dict[str, _CaseFile] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    # ------------------------------------------------------------------ #
    # Utilisé par la boucle du gardien
    # ------------------------------------------------------------------ #

    def sensitive_lock(self, course_id: str) -> asyncio.Lock:
        """Un seul outil sensible à la fois par course : « vérifier puis alerter » ne se croise jamais."""
        return self._locks.setdefault(course_id, asyncio.Lock())

    def operator_alerted(self, course_id: str) -> bool:
        return self._case(course_id).operator_alerted

    def open_case(self, course_id: str, anomaly: str) -> None:
        self._case(course_id).trigger = TRIGGERS.get(anomaly, "other")

    async def current_decision(self, course_id: str) -> Decision:
        """Faits rassemblés par le code -> matrice de A. Le LLM n'intervient à aucun moment."""
        status = await self.monitor.route_status(course_id)
        declaration = await self.monitor.driver_declaration(course_id)
        return decide(
            AlertFacts(
                deviation=status.off_route,
                destination_trend=status.destination_trend,
                prolonged_stop=status.prolonged_stop,
                vehicle_stopped=status.vehicle_stopped,
                shock=status.shock_detected,
                distress=status.distress_active,
                driver_declaration=declaration.kind if declaration else None,
                passenger=self._case(course_id).passenger,
            )
        )

    async def authorization_for(self, course_id: str, tool: str) -> Authorization | None:
        """Autorisation fabriquée par le code pour les outils sensibles, d'après la matrice."""
        if tool not in ("alert_relative", "alert_operator"):
            return None
        decision = await self.current_decision(course_id)
        case = self._case(course_id)
        if tool == "alert_relative":
            already = case.relative_alerted_at
            if decision.level >= Level.ALERT and (already is None or decision.level > already):
                return Authorization.rule(course_id=course_id, tool=tool, name=f"matrice_{decision.level.label}")
        elif decision.level >= Level.EMERGENCY and not case.operator_alerted:
            return Authorization.rule(course_id=course_id, tool=tool, name="matrice_emergency")
        return None

    def register(self, registry: ToolRegistry) -> None:
        question_timeout = self._question_timeout_s + TOOL_TIMEOUT_MARGIN_S
        for tool in (
            Tool("get_route_status",
                 "Faits du trajet : hors itinéraire ou non, écart en mètres, tendance de la distance à la "
                 "destination (approaching = se rapproche, moving_away = s'éloigne), distance restante, arrêt et "
                 "sa durée, choc détecté par le capteur.", NoArgs, self._get_route_status, GUARDIAN),
            Tool("get_driver_declaration",
                 "Dernière déclaration du chauffeur (traffic, detour, breakdown, accident) ou « aucune ».",
                 NoArgs, self._get_driver_declaration, GUARDIAN),
            Tool("get_alert_level",
                 "Niveau d'alerte officiel (none, info, watch, alert, emergency) calculé par la matrice de règles "
                 "à partir des faits. Seule source du niveau : à appeler avant toute alerte. Aucun argument.",
                 NoArgs, self._get_alert_level, GUARDIAN),
            Tool("ask_passenger",
                 "Pose au passager UNE question sur ce qu'il perçoit, et attend sa réponse : vehicle_stopped "
                 "(la voiture est-elle à l'arrêt ?), driver_explained (le chauffeur a-t-il expliqué ?), felt_shock "
                 "(a-t-il ressenti un choc ?). Le passager ne voit pas : ne lui demande jamais de juger le trajet.",
                 AskPassengerArgs, self._ask_passenger, GUARDIAN, timeout_s=question_timeout),
            Tool("tell_passenger",
                 "Annonce au passager un fait qu'il ne peut pas voir. Une ou deux phrases courtes, calmes, factuelles.",
                 TellPassengerArgs, self._tell_passenger, GUARDIAN),
            Tool("call_driver",
                 "Demande poliment au chauffeur d'expliquer la situation. Question neutre, sans accusation.",
                 CallDriverArgs, self._call_driver, GUARDIAN),
            Tool("alert_relative",
                 "Prévient le proche de confiance. Refusé si le niveau officiel est inférieur à alert. Texte "
                 "factuel, sans dramatiser ; le niveau du message est fixé automatiquement.",
                 AlertRelativeArgs, self._alert_relative, GUARDIAN, sensitive=True),
            Tool("alert_operator",
                 "Passe la main à un opérateur humain. Refusé si le niveau officiel n'est pas emergency.",
                 AlertOperatorArgs, self._alert_operator, GUARDIAN, sensitive=True),
        ):
            registry.register(tool)

    # ------------------------------------------------------------------ #
    # Fonctions des outils (clés sans mot masqué par la trace : lisibles par le jury)
    # ------------------------------------------------------------------ #

    async def _get_route_status(self, ctx: ToolContext, args: NoArgs) -> Mapping[str, Any]:
        s = await self.monitor.route_status(ctx.course_id)
        return {
            "hors_itineraire": s.off_route,
            "ecart_itineraire_m": s.deviation_m,
            "tendance": s.destination_trend,
            "distance_restante_m": s.distance_to_destination_m,
            "a_l_arret": s.vehicle_stopped,
            "arret_depuis_s": s.stopped_for_s,
            "arret_prolonge": s.prolonged_stop,
            "choc_detecte": s.shock_detected,
        }

    async def _get_driver_declaration(self, ctx: ToolContext, args: NoArgs) -> Mapping[str, Any]:
        d = await self.monitor.driver_declaration(ctx.course_id)
        return {"declaration": d.kind, "details": d.details} if d else {"declaration": "aucune"}

    async def _get_alert_level(self, ctx: ToolContext, args: NoArgs) -> Mapping[str, Any]:
        d = await self.current_decision(ctx.course_id)
        return {"niveau": d.level.label, "raison": d.reason, "regles": list(d.rules), "verrouillee": d.locked}

    async def _ask_passenger(self, ctx: ToolContext, args: AskPassengerArgs) -> Mapping[str, Any]:
        question = QUESTIONS[args.question]
        case = self._case(ctx.course_id)
        try:
            choice = await asyncio.wait_for(
                self.line.ask(ctx.course_id, question, case.trigger), timeout=self._question_timeout_s
            )
        except asyncio.TimeoutError:
            choice = None

        label = question.label(choice) if choice is not None else None
        if choice is None:
            counted, label, meaning = PassengerResponse.NO_RESPONSE, "pas de réponse", "pas de réponse"
        elif label is None:
            # Valeur hors des choix prévus : jamais recopiée (elle irait au LLM et à la trace) ;
            # elle compte comme une absence de réponse, ce qui fait monter le niveau, jamais baisser.
            counted, label, meaning = PassengerResponse.NO_RESPONSE, "réponse non reconnue", "pas de réponse"
        elif choice in question.help_choices:
            counted, meaning = PassengerResponse.NEEDS_HELP, "demande d'aide"
        else:  # réponse factuelle : elle informe, elle ne rassure pas la matrice
            counted, meaning = PassengerResponse.NOT_ASKED, "information"
        if _SEVERITY[counted] > _SEVERITY[case.passenger]:
            case.passenger = counted
        return {"question": question.text, "reponse": label, "compte_comme": meaning}

    async def _tell_passenger(self, ctx: ToolContext, args: TellPassengerArgs) -> Mapping[str, Any]:
        if (await self.current_decision(ctx.course_id)).silent:
            return {"annonce": "non faite", "raison": _SILENT}
        await self.line.tell(ctx.course_id, args.text)
        return {"annonce": "faite"}

    async def _call_driver(self, ctx: ToolContext, args: CallDriverArgs) -> Mapping[str, Any]:
        if (await self.current_decision(ctx.course_id)).silent:
            return {"chauffeur": "non sollicité", "raison": _SILENT}
        await self.responders.call_driver(ctx.course_id, args.text)
        return {"chauffeur": "sollicité"}

    async def _alert_relative(self, ctx: ToolContext, args: AlertRelativeArgs) -> Mapping[str, Any]:
        decision = await self.current_decision(ctx.course_id)
        level = RELATIVE_LEVELS.get(decision.level)
        if level is None:  # filet : l'autorisation l'a déjà vérifié
            raise RuntimeError(f"niveau {decision.level.label} insuffisant pour alerter le proche")
        case = self._case(ctx.course_id)
        previous, case.relative_alerted_at = case.relative_alerted_at, decision.level  # réservé avant l'envoi
        try:
            await self.responders.alert_relative(ctx.course_id, level, args.text)
        except Exception:
            case.relative_alerted_at = previous  # échec certain : une nouvelle tentative reste possible
            raise
        return {"proche": "alerté", "niveau_message": level}

    async def _alert_operator(self, ctx: ToolContext, args: AlertOperatorArgs) -> Mapping[str, Any]:
        await self.responders.alert_operator(ctx.course_id, args.reason)
        self._case(ctx.course_id).operator_alerted = True
        return {"operateur": "alerté"}

    def _case(self, course_id: str) -> _CaseFile:
        return self._cases.setdefault(course_id, _CaseFile())
