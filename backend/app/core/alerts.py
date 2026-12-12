"""Matrice de décision des alertes (A-08).

Elle transforme des FAITS (déjà calculés ailleurs : écart, arrêt, choc, déclaration du chauffeur, réponse du
passager) en un niveau d'alerte, avec la raison en une phrase. Fonction pure et déterministe : mêmes faits,
même décision, aucune horloge, aucun réseau, AUCUN LLM. C'est ce qui permet de l'expliquer, de la rejouer
et de la tester règle par règle, et ce qui garantit que la sûreté ne dépend jamais de la disponibilité de l'IA.

    none < info < watch < alert < emergency

Principe : chaque situation a un niveau de base ; la réponse du passager l'ajuste ; on prend le maximum.
RÈGLE D'OR : une parole (passager « tout va bien », chauffeur « bouchon ») peut informer ou faire monter le niveau,
elle ne peut JAMAIS annuler une alerte fondée sur un fait objectif.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import IntEnum, StrEnum

# --------------------------------------------------------------------------- #
# Niveaux et faits
# --------------------------------------------------------------------------- #


class Level(IntEnum):
    NONE = 0
    INFO = 1  # on le note, personne n'est dérangé
    WATCH = 2  # le gardien surveille et interroge le passager ; pas encore d'escalade
    ALERT = 3  # la chaîne d'escalade démarre
    EMERGENCY = 4  # tout de suite, sans attendre personne

    @property
    def label(self) -> str:
        return self.name.lower()


LEVEL_FR = {
    Level.NONE: "Aucune alerte",
    Level.INFO: "Information",
    Level.WATCH: "Surveillance",
    Level.ALERT: "Alerte",
    Level.EMERGENCY: "Urgence",
}


class DestinationTrend(StrEnum):
    APPROACHING = "approaching"
    MOVING_AWAY = "moving_away"  # la distance à la destination augmente (destination_moving_away)
    UNKNOWN = "unknown"


class DriverDeclarationKind(StrEnum):  # miroir de DriverDeclaration.kind du contrat
    TRAFFIC = "traffic"
    DETOUR = "detour"
    BREAKDOWN = "breakdown"
    ACCIDENT = "accident"


class PassengerResponse(StrEnum):
    NOT_ASKED = "not_asked"
    OK = "ok"  # « tout va bien »
    NEEDS_HELP = "needs_help"  # « j'ai besoin d'aide »
    NO_RESPONSE = "no_response"  # interrogé, resté sans réponse dans le délai


@dataclass(frozen=True, kw_only=True)
class AlertFacts:
    """Ce que l'on sait de la course à un instant donné. Construit par l'appelant (le superviseur de sûreté)."""

    deviation: bool = False  # écart à l'itinéraire au-delà du seuil
    # Tendance de la distance à la destination. MOVING_AWAY vaut fait « destination qui s'éloigne » avec ou sans
    # écart ; APPROACHING ne sert qu'à qualifier un écart ; UNKNOWN = on ne sait pas.
    destination_trend: DestinationTrend = DestinationTrend.UNKNOWN
    prolonged_stop: bool = False
    vehicle_stopped: bool = False  # la voiture est à l'arrêt en ce moment
    shock: bool = False
    distress: bool = False  # message `distress` du passager (alerte silencieuse)
    driver_declaration: DriverDeclarationKind | None = None
    passenger: PassengerResponse = PassengerResponse.NOT_ASKED

    def __post_init__(self) -> None:
        # Accepte les chaînes du contrat ("breakdown") ; une valeur inconnue lève ValueError.
        object.__setattr__(self, "destination_trend", DestinationTrend(self.destination_trend))
        object.__setattr__(self, "passenger", PassengerResponse(self.passenger))
        if self.driver_declaration is not None:
            object.__setattr__(self, "driver_declaration", DriverDeclarationKind(self.driver_declaration))


# --------------------------------------------------------------------------- #
# Décision
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Decision:
    level: Level
    reason: str  # UNE phrase, pour la trace et le jury
    rules: tuple[str, ...]  # identifiants des règles appliquées, de la plus déterminante à la moins
    silent: bool  # alerte silencieuse : ne rien dire au passager ni au chauffeur
    replacement: bool  # il faut chercher un chauffeur de remplacement
    # Le passager a été interrogé et n'a pas répondu : son délai d'attente est déjà écoulé.
    passenger_unresponsive: bool
    # La situation ne peut être levée ni par la parole du passager ni par celle du chauffeur :
    # seuls le proche de confiance et l'opérateur peuvent clore l'alerte.
    locked: bool


@dataclass(frozen=True)
class Alert:
    """Une décision attachée à une course : ce que reçoit la chaîne d'escalade."""

    ride_id: str
    decision: Decision
    at: datetime

    @classmethod
    def of(cls, ride_id: str, decision: Decision, at: datetime | None = None) -> Alert:
        return cls(ride_id=ride_id, decision=decision, at=at or datetime.now(timezone.utc))

    @property
    def level(self) -> Level:
        return self.decision.level


# --------------------------------------------------------------------------- #
# Règles
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class _Situation:
    rule: str
    level: Level  # niveau de base, avant la réponse du passager
    why: str  # fragment de phrase pour la raison
    lowerable: bool = False  # « tout va bien » peut l'abaisser d'un cran (jamais sous info)
    locks: bool = False  # ni le passager ni le chauffeur ne peuvent la lever


# Ordre de départage à niveau égal : la plus grave d'abord.
_PRIORITY = (
    "distress", "shock", "accident", "moving_away", "passenger_help",
    "breakdown", "deviation", "prolonged_stop", "driver_signal",
)


def _situations(f: AlertFacts) -> list[_Situation]:
    out: list[_Situation] = []
    if f.distress:
        out.append(_Situation("distress", Level.EMERGENCY, "un message de détresse silencieux a été reçu", locks=True))
    if f.shock:
        out.append(_Situation("shock", Level.EMERGENCY, "un choc a été détecté, sans attendre la réponse du passager", locks=True))
    if f.driver_declaration == DriverDeclarationKind.ACCIDENT:
        out.append(_Situation("accident", Level.EMERGENCY, "le chauffeur déclare un accident", locks=True))
    if f.destination_trend == DestinationTrend.MOVING_AWAY:
        if f.passenger == PassengerResponse.NEEDS_HELP:
            out.append(_Situation("moving_away", Level.EMERGENCY,
                                  "la voiture s'éloigne de la destination alors que le passager demande de l'aide", locks=True))
        else:
            out.append(_Situation("moving_away", Level.ALERT, "la voiture s'éloigne de la destination", locks=True))
    if f.passenger == PassengerResponse.NEEDS_HELP:
        out.append(_Situation("passenger_help", Level.ALERT, "le passager demande de l'aide", locks=True))
    if f.driver_declaration == DriverDeclarationKind.BREAKDOWN:
        why = (
            "le chauffeur déclare une panne et la voiture est à l'arrêt : un remplacement est nécessaire"
            if f.vehicle_stopped
            else "le chauffeur déclare une panne alors que la voiture roule : à vérifier"
        )
        out.append(_Situation("breakdown", Level.WATCH, why))  # pas abaissable : le remplacement reste nécessaire
    if f.deviation:
        if f.destination_trend == DestinationTrend.APPROACHING:
            out.append(_Situation("deviation", Level.INFO,
                                  "la voiture s'écarte de l'itinéraire mais se rapproche de la destination", lowerable=True))
        elif f.destination_trend == DestinationTrend.UNKNOWN:
            out.append(_Situation("deviation", Level.WATCH,
                                  "la voiture s'écarte de l'itinéraire sans qu'on sache si elle se rapproche de la destination",
                                  lowerable=True))
        else:  # elle s'éloigne : l'écart est déjà couvert par « moving_away », qui est plus grave
            out.append(_Situation("deviation", Level.WATCH, "la voiture s'écarte de l'itinéraire", lowerable=True))
    if f.prolonged_stop:
        out.append(_Situation("prolonged_stop", Level.WATCH, "la voiture est à l'arrêt depuis trop longtemps", lowerable=True))
    if f.driver_declaration == DriverDeclarationKind.TRAFFIC:
        out.append(_Situation("driver_signal", Level.INFO, "le chauffeur signale un bouchon", lowerable=True))
    if f.driver_declaration == DriverDeclarationKind.DETOUR:
        out.append(_Situation("driver_signal", Level.INFO, "le chauffeur signale un détour", lowerable=True))
    return out


def decide(facts: AlertFacts) -> Decision:
    """Niveau d'alerte, raison et conséquences pour ces faits. Pure : aucun état, aucun effet de bord."""
    resp = facts.passenger
    adjusted: list[tuple[_Situation, Level]] = []
    lowered = False
    for s in _situations(facts):
        level = s.level
        if resp == PassengerResponse.OK and s.lowerable:
            new = max(Level(level - 1), Level.INFO)  # « tout va bien » : un cran de moins, jamais sous info
            lowered = lowered or new < level
            level = new
        adjusted.append((s, level))
    adjusted.sort(key=lambda sl: (-sl[1], _PRIORITY.index(sl[0].rule)))

    base = adjusted[0][1] if adjusted else Level.NONE
    level = base
    bumped = False
    if resp == PassengerResponse.NO_RESPONSE and base > Level.NONE:  # le silence fait monter d'un cran
        level = Level(min(base + 1, Level.EMERGENCY))
        bumped = level > base

    rules = [s.rule for s, _ in adjusted]
    if lowered:
        rules.append("passenger_ok_lowered")
    if resp == PassengerResponse.OK and any(not s.lowerable for s, _ in adjusted):
        rules.append("passenger_ok_not_enough")
    if bumped:
        rules.append("passenger_no_response_bump")

    return Decision(
        level=level,
        reason=_reason(level, adjusted, resp, lowered, bumped),
        rules=tuple(rules),
        silent=facts.distress,
        replacement=any(s.rule == "breakdown" for s, _ in adjusted) and facts.vehicle_stopped,
        passenger_unresponsive=resp == PassengerResponse.NO_RESPONSE,
        locked=any(s.locks for s, _ in adjusted),
    )


def _reason(level: Level, adjusted: list[tuple[_Situation, Level]], resp: PassengerResponse, lowered: bool, bumped: bool) -> str:
    """Une phrase : niveau, fait déterminant, autres faits, effet de la réponse du passager."""
    if not adjusted:
        return f"{LEVEL_FR[Level.NONE]} : aucun fait anormal n'est signalé."
    main = adjusted[0][0]
    text = f"{LEVEL_FR[level]} : {main.why}"
    others = [s.why for s, _ in adjusted[1:3]]
    if others:
        text += ", ainsi que " + " et ".join(others)
    notes = []
    if resp == PassengerResponse.OK:
        if any(not s.lowerable for s, _ in adjusted):
            notes.append("la réponse « tout va bien » du passager ne suffit pas à lever cette situation")
        elif lowered:
            notes.append("la réponse « tout va bien » du passager abaisse le niveau d'un cran")
    if resp == PassengerResponse.NO_RESPONSE:
        notes.append("le passager n'a pas répondu, le niveau est relevé d'un cran" if bumped else "le passager n'a pas répondu")
    if notes:
        text += " ; " + " ; ".join(notes)
    return text + "."
