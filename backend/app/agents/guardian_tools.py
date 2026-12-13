"""Outils du gardien de trajet.

Règle d'or : le LLM choisit QUOI vérifier, QUOI demander et COMMENT le dire ; le code décide de la gravité.
- `get_alert_level` ne prend AUCUN argument : les faits sont rassemblés par le code, le niveau vient de la
  matrice de A (app/core/alerts.py). Le LLM ne peut ni fournir un fait ni imposer un niveau.
- `ask_passenger` ne pose que 3 questions sensorielles écrites ici (le passager aveugle ne peut pas juger un
  trajet). Aucune de ses réponses ne vaut « tout va bien ».
- Le « ça va » du passager (bouton ou parole) est reconnu par RÈGLES (`interpret_reply`), jamais par le LLM. Il
  compte pour la matrice, qui ne l'autorise pas à lever une situation verrouillée (A-08) : il ne ferme rien.
- Pendant une alerte, rien n'est dit à voix haute au passager : il est informé par vibration. En détresse
  silencieuse, rien du tout ne lui parvient, et le chauffeur n'est jamais sollicité.
- `alert_relative` / `alert_operator` sont des outils sensibles : le code ne les autorise que si la matrice,
  recalculée au moment de l'appel, le justifie. Le niveau du message au proche est fixé par le code.

Le monde extérieur passe par trois interfaces (RideMonitor, PassengerLine, Responders) : les tests les
remplacent par des faux, la passerelle de A les branche sur le moniteur GPS et les WebSockets.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, Protocol

from pydantic import Field

from app.core.alerts import AlertFacts, Decision, Level, PassengerResponse, decide
from app.protocol import Place

from .emergency import EmergencyRule, normalize
from .journal import Authorization
from .tools import Tool, ToolArgs, ToolContext, ToolRegistry

Trend = Literal["approaching", "moving_away", "unknown"]
DeclarationKind = Literal["traffic", "detour", "breakdown", "accident"]
QuestionId = Literal["vehicle_stopped", "driver_explained", "felt_shock"]
# Motifs de vibration fixes (le téléphone les joue ; le passager les apprend à l'accueil). Aucun texte.
VibrationPattern = Literal["alert_shared", "help_coming"]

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
    passenger: PassengerResponse = PassengerResponse.NOT_ASKED  # ce que le superviseur sait déjà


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

    async def last_position(self, course_id: str) -> Place | None:
        """Dernière position connue du véhicule (donc du passager), pour l'opérateur. Jamais envoyée au LLM."""
        ...


class Escalation(Protocol):
    """L'escalade du superviseur de A. Le gardien peut seulement l'ACCÉLÉRER (jamais l'annuler)."""

    def accelerate(self, course_id: str) -> bool:
        """True si une escalade était en cours."""
        ...


class PassengerLine(Protocol):
    async def ask(self, course_id: str, question: SensoryQuestion, trigger: str) -> str | None:
        """Envoie guardian_question, renvoie le choice_id reçu, ou None sans réponse."""
        ...

    async def tell(self, course_id: str, text: str) -> None: ...

    async def vibrate(self, course_id: str, pattern: str) -> None:
        """Vibration discrète, sans son ni texte (message `haptic` : à ajouter au contrat avec A)."""
        ...


class Responders(Protocol):
    async def call_driver(self, course_id: str, text: str) -> None: ...

    async def alert_relative(self, course_id: str, level: Literal["warning", "critical"], text: str) -> None: ...

    async def alert_operator(self, course_id: str, reason: str, position: Place | None = None) -> None: ...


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
    reason: Annotated[str, Field(min_length=1, max_length=500)]


class VibrateArgs(ToolArgs):
    pattern: VibrationPattern


# --------------------------------------------------------------------------- #
# Dossier de la course (mémoire du gardien, côté code)
# --------------------------------------------------------------------------- #

_SILENT = "alerte silencieuse en cours : ne rien dire au passager ni au chauffeur"
_NOT_ALOUD = "alerte en cours : rien à voix haute, le passager est informé par vibration"

# Une réponse plus inquiétante n'est jamais effacée par une plus rassurante (« ça va » n'efface pas un silence).
_SEVERITY = {
    PassengerResponse.NOT_ASKED: 0,
    PassengerResponse.OK: 1,
    PassengerResponse.NO_RESPONSE: 2,
    PassengerResponse.NEEDS_HELP: 3,
}


def worst(a: PassengerResponse, b: PassengerResponse) -> PassengerResponse:
    return a if _SEVERITY[a] >= _SEVERITY[b] else b


@dataclass
class _CaseFile:
    # La réponse la plus inquiétante de la course est conservée : une réponse ultérieure ne l'efface pas.
    passenger: PassengerResponse = PassengerResponse.NOT_ASKED
    trigger: str = "other"
    relative_alerted_at: Level | None = None
    operator_alerted: bool = False
    operator_rules: set[str] = field(default_factory=set)  # messages à l'opérateur déjà envoyés, par règle
    silent: bool = False  # détresse reçue : plus rien vers le passager ni le chauffeur, jusqu'à la fin de la course
    vibrated: set[str] = field(default_factory=set)
    # Mesures du moniteur de A (pour les faits transmis à l'opérateur) et début de chaque anomalie (horloge locale).
    measures: dict[str, float] = field(default_factory=dict)
    since: dict[str, float] = field(default_factory=dict)


# --------------------------------------------------------------------------- #
# Réponse du passager : RÈGLES, sans LLM
# --------------------------------------------------------------------------- #

# Formes NORMALISÉES (cf. emergency.normalize). Darija À VALIDER par C (normalisation) et par des locuteurs.
# Reconnaissance PRUDENTE : la phrase entière doit être une formule rassurante, à des politesses près.
# « ça va mal », « ok mais il refuse de me déposer », « machi labes » ne sont donc PAS rassurants.
_REASSURING = frozenset(
    normalize(w)
    for w in (
        "ça va", "ça va bien", "cv", "tout va bien", "ok", "d'accord",
        "labes", "lebes", "labess", "la bes", "mriguel", "mrigel", "mrigl", "behi",
        "لاباس", "لا باس", "مريقل", "باهي",
    )
)
_POLITE = frozenset(
    normalize(w)
    for w in ("oui", "merci", "hamdoulah", "hamdoullah", "hamdullah", "el", "lhamdoulah", "choukran", "chokran",
              "yaatik", "saha", "aychek", "الحمد", "لله", "شكرا", "يعيشك")
)
_HELP_WORDS = EmergencyRule()
CHOICE_OK, CHOICE_HELP = "ok", "help"  # boutons de la question du superviseur de A


def interpret_reply(choice_id: str | None, text: str | None) -> PassengerResponse | None:
    """Bouton ou parole -> réponse pour la matrice. None = non reconnu : aucun effet.

    L'aide l'emporte toujours ; une phrase inconnue ne rassure jamais. Le texte n'est ni recopié ni envoyé au LLM.
    """
    if choice_id == CHOICE_HELP:
        return PassengerResponse.NEEDS_HELP
    if choice_id == CHOICE_OK:
        return PassengerResponse.OK
    if not text:
        return None
    if _HELP_WORDS.has_help_keyword(text):
        return PassengerResponse.NEEDS_HELP
    core = " ".join(w for w in normalize(text).split() if w not in _POLITE)
    return PassengerResponse.OK if core in _REASSURING else None


# --------------------------------------------------------------------------- #
# Faits transmis à l'opérateur (écrits par le code, jamais par le LLM)
# --------------------------------------------------------------------------- #


def _meters(value: float) -> str:
    return f"{value / 1000:.1f} km".replace(".", ",") if value >= 1000 else f"{round(value)} m"


def _duration(seconds: float) -> str:
    return "depuis moins d'une minute" if seconds < 60 else f"depuis {int(seconds // 60)} min"


class GuardianToolbox:
    def __init__(
        self,
        *,
        monitor: RideMonitor,
        line: PassengerLine,
        responders: Responders,
        question_timeout_s: float = QUESTION_TIMEOUT_S,
        escalation: Escalation | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.monitor = monitor
        self.line = line
        self.responders = responders
        # Branché sur le superviseur de A : c'est LUI qui prévient le proche ; le gardien ne peut qu'accélérer.
        self.escalation = escalation
        self._question_timeout_s = question_timeout_s
        self._clock = clock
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

    def open_case(self, course_id: str, anomaly: str, payload: Any = None) -> None:
        case = self._case(course_id)
        case.trigger = TRIGGERS.get(anomaly, "other")
        case.since.setdefault(anomaly, self._clock())
        for name in ("distance_m", "distance_to_destination_m", "delta_m"):
            value = getattr(payload, name, None)
            if isinstance(value, (int, float)):
                case.measures[f"{anomaly}.{name}"] = float(value)

    def record_reply(self, course_id: str, response: PassengerResponse) -> PassengerResponse:
        """Retient la réponse si elle est plus inquiétante que la précédente. Renvoie celle qui est retenue."""
        case = self._case(course_id)
        case.passenger = worst(case.passenger, response)
        return case.passenger

    def passenger_response(self, course_id: str) -> PassengerResponse:
        return self._case(course_id).passenger

    def reset(self, course_id: str) -> None:
        """Course remise à zéro (démo) : le dossier repart de rien (silence, alertes, mesures)."""
        self._cases.pop(course_id, None)

    def operator_rule_sent(self, course_id: str, rule: str) -> bool:
        return rule in self._case(course_id).operator_rules

    def mark_operator_rule(self, course_id: str, rule: str) -> None:
        self._case(course_id).operator_rules.add(rule)

    def silence(self, course_id: str) -> None:
        """Détresse reçue : plus aucun outil ne parle au passager ni ne sollicite le chauffeur."""
        self._case(course_id).silent = True

    def is_silent(self, course_id: str) -> bool:
        return self._case(course_id).silent

    def accelerate(self, course_id: str) -> bool:
        return self.escalation.accelerate(course_id) if self.escalation is not None else False

    def mark_vibrated(self, course_id: str, pattern: str) -> bool:
        """True la première fois seulement : une vibration de règle n'est jamais répétée en rafale."""
        vibrated = self._case(course_id).vibrated
        if pattern in vibrated:
            return False
        vibrated.add(pattern)
        return True

    async def current_decision(self, course_id: str) -> Decision:
        """Faits rassemblés par le code -> matrice de A. Le LLM n'intervient à aucun moment."""
        status = await self.monitor.route_status(course_id)
        declaration = await self.monitor.driver_declaration(course_id)
        case = self._case(course_id)
        return decide(
            AlertFacts(
                deviation=status.off_route,
                destination_trend=status.destination_trend,
                prolonged_stop=status.prolonged_stop,
                vehicle_stopped=status.vehicle_stopped,
                shock=status.shock_detected,
                distress=status.distress_active or case.silent,
                driver_declaration=declaration.kind if declaration else None,
                passenger=worst(case.passenger, status.passenger),
            )
        )

    def unseen_fact(self, course_id: str, decision: Decision) -> str:
        """Ce que le passager aveugle ne peut pas percevoir, en une proposition (pour la trace)."""
        case = self._case(course_id)
        if "moving_away" in decision.rules:
            since = case.since.get("destination_moving_away")
            when = f" {_duration(self._clock() - since)}" if since is not None else ""
            return f"la voiture s'éloigne de la destination{when}"
        if "deviation" in decision.rules:
            return "la voiture a quitté l'itinéraire prévu"
        return "la situation détectée par les capteurs"

    def facts_report(self, course_id: str, decision: Decision, *, headline: str) -> str:
        """Faits chiffrés pour l'opérateur : écart, distance, durée. La position part à côté, en champ séparé."""
        case, m, now = self._case(course_id), self._case(course_id).measures, self._clock()
        facts: list[str] = []
        if "destination_moving_away.delta_m" in m or "destination_moving_away" in case.since:
            part = "la voiture s'éloigne de la destination"
            if "destination_moving_away.delta_m" in m:
                part += f" (+{_meters(m['destination_moving_away.delta_m'])}"
                if "destination_moving_away.distance_to_destination_m" in m:
                    part += f", encore {_meters(m['destination_moving_away.distance_to_destination_m'])}"
                part += ")"
            if "destination_moving_away" in case.since:
                part += f" {_duration(now - case.since['destination_moving_away'])}"
            facts.append(part)
        if "route_deviation.distance_m" in m:
            facts.append(f"écart à l'itinéraire de {_meters(m['route_deviation.distance_m'])}")
        text = headline
        if facts:
            text += " Faits : " + " ; ".join(facts) + "."
        return f"{text} Niveau {decision.level.label} ({', '.join(decision.rules) or 'aucune règle'})."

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
                 "Annonce au passager, à voix haute, un fait qu'il ne peut pas voir. Une ou deux phrases courtes, "
                 "calmes, factuelles. Refusé pendant une alerte (niveau alert ou plus) : utilise vibrate_passenger.",
                 TellPassengerArgs, self._tell_passenger, GUARDIAN),
            Tool("vibrate_passenger",
                 "Informe le passager discrètement, sans son ni texte : alert_shared (son proche et un opérateur "
                 "suivent son trajet), help_coming (de l'aide arrive). Refusé en alerte silencieuse.",
                 VibrateArgs, self._vibrate_passenger, GUARDIAN),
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
        if case.silent or (await self.current_decision(ctx.course_id)).silent:
            return {"question": "non posée", "raison": _SILENT}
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
        case.passenger = worst(case.passenger, counted)
        return {"question": question.text, "reponse": label, "compte_comme": meaning}

    async def _tell_passenger(self, ctx: ToolContext, args: TellPassengerArgs) -> Mapping[str, Any]:
        decision = await self.current_decision(ctx.course_id)
        if decision.silent:
            return {"annonce": "non faite", "raison": _SILENT}
        if decision.level >= Level.ALERT:  # le chauffeur entendrait aussi : on ne parle pas à voix haute
            return {"annonce": "non faite", "raison": _NOT_ALOUD}
        await self.line.tell(ctx.course_id, args.text)
        return {"annonce": "faite"}

    async def _vibrate_passenger(self, ctx: ToolContext, args: VibrateArgs) -> Mapping[str, Any]:
        if (await self.current_decision(ctx.course_id)).silent:
            return {"vibration": "non faite", "raison": _SILENT}
        await self.line.vibrate(ctx.course_id, args.pattern)
        return {"vibration": "faite", "motif": args.pattern}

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
        if self.escalation is not None:
            # Le superviseur de A prévient déjà le proche (un seul expéditeur, pas de double alerte) : on accélère.
            case.relative_alerted_at = decision.level
            accelerated = self.escalation.accelerate(ctx.course_id)
            return {"proche": "prévenu par le superviseur de sûreté", "escalade_acceleree": accelerated}
        previous, case.relative_alerted_at = case.relative_alerted_at, decision.level  # réservé avant l'envoi
        try:
            await self.responders.alert_relative(ctx.course_id, level, args.text)
        except Exception:
            case.relative_alerted_at = previous  # échec certain : une nouvelle tentative reste possible
            raise
        return {"proche": "alerté", "niveau_message": level}

    async def _alert_operator(self, ctx: ToolContext, args: AlertOperatorArgs) -> Mapping[str, Any]:
        try:
            position = await self.monitor.last_position(ctx.course_id)
        except Exception:  # noqa: BLE001 — l'opérateur est prévenu même sans position
            position = None
        await self.responders.alert_operator(ctx.course_id, args.reason, position)
        self._case(ctx.course_id).operator_alerted = True
        return {"operateur": "alerté", "position_jointe": position is not None}

    def _case(self, course_id: str) -> _CaseFile:
        return self._cases.setdefault(course_id, _CaseFile())


# --------------------------------------------------------------------------- #
# Branchement sur le superviseur de sûreté de A
# --------------------------------------------------------------------------- #


class _Accelerable(Protocol):
    def accelerate(self) -> None: ...


class _Positions(Protocol):
    def last_position(self, ride_id: str) -> Any: ...


class SupervisorMonitor:
    """Faits du gardien = faits du superviseur de A (une seule source de vérité), position = salle de A.

    Implémente `RideMonitor` et `Escalation`. On reçoit des fonctions, pas le superviseur : aucune dépendance
    à son code interne, et les tests peuvent tout remplacer.
    """

    def __init__(
        self,
        *,
        facts: Callable[[str], AlertFacts],
        rooms: _Positions,
        runs: Callable[[str], Iterable[_Accelerable]] | None = None,
    ) -> None:
        self._facts = facts
        self._rooms = rooms
        self._runs = runs

    async def route_status(self, course_id: str) -> RouteStatus:
        f = self._facts(course_id)
        return RouteStatus(
            off_route=f.deviation,
            deviation_m=None,
            destination_trend=f.destination_trend.value,
            distance_to_destination_m=None,
            vehicle_stopped=f.vehicle_stopped,
            stopped_for_s=0.0,
            prolonged_stop=f.prolonged_stop,
            shock_detected=f.shock,
            distress_active=f.distress,
            passenger=f.passenger,
        )

    async def driver_declaration(self, course_id: str) -> DriverStatement | None:
        kind = self._facts(course_id).driver_declaration
        return DriverStatement(kind.value) if kind is not None else None

    async def last_position(self, course_id: str) -> Place | None:
        last = self._rooms.last_position(course_id)
        return Place(lat=last.lat, lon=last.lon) if last is not None else None

    def accelerate(self, course_id: str) -> bool:
        runs = list(self._runs(course_id)) if self._runs is not None else []
        for run in runs:
            run.accelerate()
        return bool(runs)
