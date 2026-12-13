"""Contrat WebSocket Rafik, côté backend (Pydantic).

Source de vérité de la validation. Le contrat lisible est dans shared/protocol.md,
le miroir TypeScript dans mobile/src/protocol.ts. Les trois doivent rester synchronisés.
NE PAS MODIFIER sans le signaler à toute l'équipe.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any, Literal, Union

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    model_validator,
)

PROTOCOL_VERSION = 1
MAX_MESSAGE_BYTES = 2_500_000  # garde-fou avant même de parser le JSON
MAX_AUDIO_B64_CHARS = 2_000_000  # ≈ 1,5 Mo d'audio

# --------------------------------------------------------------------------- #
# Types communs
# --------------------------------------------------------------------------- #

Lat = Annotated[float, Field(ge=-90, le=90)]
Lon = Annotated[float, Field(ge=-180, le=180)]
Ident = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]


class Role(StrEnum):
    PASSENGER = "passenger"
    DRIVER = "driver"
    TRUSTED_CONTACT = "trusted_contact"


class RideState(StrEnum):
    REQUESTED = "requested"
    DRIVER_ASSIGNED = "driver_assigned"
    DRIVER_EN_ROUTE = "driver_en_route"
    DRIVER_ARRIVED = "driver_arrived"
    PICKED_UP = "picked_up"
    IN_PROGRESS = "in_progress"
    ARRIVED = "arrived"
    CANCELLED = "cancelled"
    REPLACEMENT_PENDING = "replacement_pending"


class _Strict(BaseModel):
    """Base : un champ inconnu est refusé (une faute de frappe ne passe pas en silence)."""

    model_config = ConfigDict(extra="forbid")


class Place(_Strict):
    lat: Lat
    lon: Lon
    label: Annotated[str, Field(max_length=120)] | None = None


class Choice(_Strict):
    id: Ident
    label: Annotated[str, Field(min_length=1, max_length=80)]


# --------------------------------------------------------------------------- #
# Mobile -> backend
# --------------------------------------------------------------------------- #


class _ClientMsg(_Strict):
    # Renseigné par LE SERVEUR au relais ; une valeur envoyée par le client est écrasée.
    sender_role: Role | None = None


class Join(_ClientMsg):
    type: Literal["join"] = "join"
    protocol_version: int
    course_id: Ident
    role: Role
    user_id: Ident
    display_name: Annotated[str, Field(max_length=80)] | None = None
    # Jeton remis par `POST /pairing` au proche qui a saisi le code du passager (ajout A-14). Exigé du rôle
    # `trusted_contact` quand l'appariement est actif (RAFIK_PAIRING=1) ; ignoré pour les autres rôles.
    pair_token: Annotated[str, Field(min_length=16, max_length=128)] | None = None


class Position(_ClientMsg):
    type: Literal["position"] = "position"
    lat: Lat
    lon: Lon
    accuracy_m: Annotated[float, Field(ge=0)] | None = None
    speed_mps: Annotated[float, Field(ge=0)] | None = None
    heading_deg: Annotated[float, Field(ge=0, lt=360)] | None = None
    ts: AwareDatetime


class UserRequest(_ClientMsg):
    type: Literal["user_request"] = "user_request"
    modality: Literal["voice", "text"]
    text: Annotated[str, Field(min_length=1, max_length=500)] | None = None
    audio_b64: Annotated[str, Field(min_length=1, max_length=MAX_AUDIO_B64_CHARS)] | None = None
    audio_format: Literal["m4a", "wav", "mp3", "webm"] | None = None
    lang_hint: Annotated[str, Field(max_length=10)] | None = None
    reply_to: Ident | None = None  # question_id d'un guardian_question (réponse parlée)

    @model_validator(mode="after")
    def _coherent_modality(self) -> UserRequest:
        if self.modality == "text" and self.text is None:
            raise ValueError("text est obligatoire quand modality = 'text'")
        if self.modality == "voice" and (self.audio_b64 is None or self.audio_format is None):
            raise ValueError("audio_b64 et audio_format sont obligatoires quand modality = 'voice'")
        return self


class RideConfirm(_ClientMsg):
    type: Literal["ride_confirm"] = "ride_confirm"
    proposal_id: Ident
    accepted: bool


class DriverDeclaration(_ClientMsg):
    type: Literal["driver_declaration"] = "driver_declaration"
    kind: Literal["traffic", "detour", "breakdown", "accident"]
    details: Annotated[str, Field(max_length=300)] | None = None


class ImpactHint(_ClientMsg):
    type: Literal["impact_hint"] = "impact_hint"
    magnitude_g: Annotated[float, Field(gt=0)]
    ts: AwareDatetime


class PassengerAnswer(_ClientMsg):
    type: Literal["passenger_answer"] = "passenger_answer"
    question_id: Ident
    choice_id: Ident | None = None
    text: Annotated[str, Field(min_length=1, max_length=300)] | None = None

    @model_validator(mode="after")
    def _has_answer(self) -> PassengerAnswer:
        if self.choice_id is None and self.text is None:
            raise ValueError("choice_id ou text est obligatoire")
        return self


class Distress(_ClientMsg):
    """Bouton d'urgence du passager. Alerte SILENCIEUSE : jamais relayée à la salle (le chauffeur ne doit pas
    l'apprendre). Sans position, le serveur utilise la dernière position connue du véhicule."""

    type: Literal["distress"] = "distress"
    lat: Lat | None = None
    lon: Lon | None = None

    @model_validator(mode="after")
    def _both_or_none(self) -> Distress:
        if (self.lat is None) != (self.lon is None):
            raise ValueError("lat et lon vont ensemble : les deux, ou aucun")
        return self


class DemoTrigger(_ClientMsg):
    """Commande de démo : rejoue un scénario sur la course de la connexion. Jamais relayée à la salle."""

    type: Literal["demo_trigger"] = "demo_trigger"
    scenario: Literal["deviation", "breakdown", "shock", "approach", "start", "reset"]


class ShareSettings(_ClientMsg):
    """Réglage de partage du passager avec son proche de confiance (A-13). Appliqué par le serveur à CHAQUE
    message destiné au proche. Jamais relayé à la salle."""

    type: Literal["share_settings"] = "share_settings"
    mode: Literal["always", "alert_only", "never"]
    share_position: bool = True  # le proche voit-il la position du véhicule quand le partage est ouvert ?


class ContactCodeRequest(_ClientMsg):
    """Le passager demande le code à donner à son proche de confiance (ajout A-14). Réponse : `contact_code`, au
    passager seul. Sans `renew`, le code encore valable est répété ; avec `renew`, un nouveau code remplace l'ancien.
    Jamais relayé à la salle."""

    type: Literal["contact_code_request"] = "contact_code_request"
    renew: bool = False


class ContactRevoke(_ClientMsg):
    """Le passager retire ses proches de confiance liés (ajout A-14, lien permanent). Leurs jetons cessent de valoir
    et leurs connexions en cours sont fermées. Un nouveau code est nécessaire pour en lier un autre. Jamais relayé."""

    type: Literal["contact_revoke"] = "contact_revoke"


class EscalationAck(_ClientMsg):
    """Accusé du chauffeur (N2) ou du proche (N3) à une `escalation_update` : « j'ai vu, je prends en charge ».
    `false_alarm` : le proche signale une fausse alerte (information de trace, ne ferme rien de plus)."""

    type: Literal["escalation_ack"] = "escalation_ack"
    false_alarm: bool = False


AnyClientMessage = Union[
    Join,
    Position,
    UserRequest,
    RideConfirm,
    DriverDeclaration,
    ImpactHint,
    PassengerAnswer,
    Distress,
    DemoTrigger,
    ShareSettings,
    ContactCodeRequest,
    ContactRevoke,
    EscalationAck,
]
ClientMessage = Annotated[AnyClientMessage, Field(discriminator="type")]

# --------------------------------------------------------------------------- #
# Backend -> mobile
# --------------------------------------------------------------------------- #


class Joined(_Strict):
    type: Literal["joined"] = "joined"
    course_id: Ident
    role: Role
    state: RideState


class ContactCode(_Strict):
    """Code d'appariement à transmettre au proche (ajout A-14), envoyé au PASSAGER seul. Six chiffres, valable
    `expires_in_s` secondes. Le mobile le lit à voix haute chiffre par chiffre et propose de le partager."""

    type: Literal["contact_code"] = "contact_code"
    code: Annotated[str, Field(pattern=r"^\d{6}$")]
    expires_in_s: Annotated[int, Field(ge=1)]


class RideProposal(_Strict):
    type: Literal["ride_proposal"] = "ride_proposal"
    proposal_id: Ident
    pickup: Place
    dropoff: Place
    price_millimes: Annotated[int, Field(ge=0)]  # 1 TND = 1000 millimes
    eta_min: Annotated[int, Field(ge=0)]
    expires_at: AwareDatetime
    spoken_text: str


class RideStateChanged(_Strict):
    type: Literal["ride_state"] = "ride_state"
    state: RideState
    previous_state: RideState | None = None
    reason: Annotated[str, Field(max_length=200)] | None = None
    ts: AwareDatetime


class VehiclePosition(_Strict):
    """Position du véhicule émise par le serveur (rejeu GPS de démo, plus tard GPS filtré)."""

    type: Literal["vehicle_position"] = "vehicle_position"
    lat: Lat
    lon: Lon
    speed_mps: Annotated[float, Field(ge=0)] | None = None
    heading_deg: Annotated[float, Field(ge=0, lt=360)] | None = None
    ts: AwareDatetime


class GuardianQuestion(_Strict):
    type: Literal["guardian_question"] = "guardian_question"
    question_id: Ident
    trigger: Literal["route_deviation", "unexpected_stop", "impact", "breakdown", "other"]
    text: str
    choices: Annotated[list[Choice], Field(min_length=1, max_length=4)]
    timeout_s: Annotated[int, Field(gt=0)]


class TrustedAlert(_Strict):
    type: Literal["trusted_alert"] = "trusted_alert"
    level: Literal["info", "warning", "critical"]
    text: str
    position: Place | None = None
    ts: AwareDatetime


class Spoken(_Strict):
    """Phrase à dire à voix haute à UN rôle (passager ou chauffeur). Envoyée à ce seul rôle, jamais relayée.

    `phrase_id` vient d'un catalogue fermé (enregistrement darija côté mobile) ; `text` est la version française
    complète, lue par la synthèse vocale s'il n'y a pas d'enregistrement."""

    type: Literal["spoken"] = "spoken"
    phrase_id: Ident
    text: Annotated[str, Field(min_length=1, max_length=400)]
    slots: dict[str, Annotated[str, Field(max_length=120)]] | None = None


class DeviceCue(_Strict):
    """Signal physique du téléphone du PASSAGER, sans texte : sonnerie (pour être repéré à l'oreille) ou vibration."""

    type: Literal["device_cue"] = "device_cue"
    pattern: Literal["ring", "alert_shared", "help_coming"]
    duration_s: Annotated[int, Field(ge=1, le=30)] | None = None


class AgentTrace(_Strict):
    type: Literal["agent_trace"] = "agent_trace"
    agent: Literal[
        "emergency_rule", "orchestrator", "concierge", "guardian", "last_meter", "trusted_copilot"
    ]
    action: Annotated[str, Field(max_length=100)]
    tool: Annotated[str, Field(max_length=100)] | None = None
    args: dict[str, Any] | None = None
    result: Annotated[str, Field(max_length=500)] | None = None
    # Champs du journal des décisions (A-01b), tous optionnels : règle appliquée, outils, modèle, confirmation.
    rule: Annotated[str, Field(max_length=100)] | None = None
    tools: list[Annotated[str, Field(max_length=100)]] | None = None
    model: Annotated[str, Field(max_length=100)] | None = None  # « aucun » pour une règle sans LLM
    confirmation: Literal["requested", "granted", "refused", "not_applicable"] | None = None
    ts: AwareDatetime


EscalationLevel = Literal["N1", "N2", "N3", "N4"]  # N1 passager, N2 chauffeur, N3 proche, N4 opérateur


class EscalationUpdate(_Strict):
    """État de l'escalade de sûreté, envoyé au maillon prévenu (passager N1, chauffeur N2, proche N3).
    `status` = `closed` : l'incident est clos (clôture par l'opérateur)."""

    type: Literal["escalation_update"] = "escalation_update"
    level: EscalationLevel
    status: Literal["open", "closed"] = "open"
    reason: Annotated[str, Field(max_length=300)]
    mode: Literal["normal", "degraded"]  # degraded : pas d'avis du gardien (LLM) à temps, minuteries seules
    ts: AwareDatetime


class LastMeterGuidance(_Strict):
    """Guidage du dernier mètre, au passager et au chauffeur (le contenu est calculé par du code ou par l'agent)."""

    type: Literal["last_meter_guidance"] = "last_meter_guidance"
    distance_m: Annotated[float, Field(ge=0)]
    direction: Literal["ahead", "behind", "left", "right"] | None = None
    landmark: Annotated[str, Field(max_length=120)] | None = None
    sound_code: Annotated[str, Field(max_length=40)] | None = None
    ts: AwareDatetime


class ActionConfirmationRequest(_Strict):
    """Demande de confirmation d'une action gardée (commander, annuler…). Le passager répond par `ride_confirm`
    dont `proposal_id` est ce `request_id`. Sans réponse avant `expires_at`, rien n'est exécuté."""

    type: Literal["action_confirmation_request"] = "action_confirmation_request"
    request_id: Ident
    action: Annotated[str, Field(min_length=1, max_length=60)]
    summary: Annotated[str, Field(min_length=1, max_length=300)]
    expires_at: AwareDatetime


ErrorCode = Literal[
    "invalid_json",
    "invalid_message",
    "not_joined",
    "already_joined",
    "unsupported_version",
    "forbidden",
    "payload_too_large",
]


class ErrorMessage(_Strict):
    type: Literal["error"] = "error"
    code: ErrorCode
    message: str
    detail: str | None = None


ServerMessage = Annotated[
    Union[
        Joined,
        ContactCode,
        RideProposal,
        RideStateChanged,
        VehiclePosition,
        GuardianQuestion,
        TrustedAlert,
        Spoken,
        DeviceCue,
        AgentTrace,
        EscalationUpdate,
        LastMeterGuidance,
        ActionConfirmationRequest,
        ErrorMessage,
    ],
    Field(discriminator="type"),
]

# --------------------------------------------------------------------------- #
# Permissions : qui a le droit d'envoyer quoi (vérifié par le serveur)
# --------------------------------------------------------------------------- #

_ALL = frozenset(Role)
ROLE_PERMISSIONS: dict[str, frozenset[Role]] = {
    "join": _ALL,
    "user_request": _ALL,
    "position": frozenset({Role.PASSENGER, Role.DRIVER}),
    "impact_hint": frozenset({Role.PASSENGER, Role.DRIVER}),
    "ride_confirm": frozenset({Role.PASSENGER}),
    "passenger_answer": frozenset({Role.PASSENGER}),
    "distress": frozenset({Role.PASSENGER}),
    "driver_declaration": frozenset({Role.DRIVER}),
    "share_settings": frozenset({Role.PASSENGER}),
    "contact_code_request": frozenset({Role.PASSENGER}),
    "contact_revoke": frozenset({Role.PASSENGER}),
    "escalation_ack": frozenset({Role.DRIVER, Role.TRUSTED_CONTACT}),
    "demo_trigger": _ALL,  # l'écran de démo peut être tenu par n'importe quel rôle
}

# --------------------------------------------------------------------------- #
# Entrées/sorties
# --------------------------------------------------------------------------- #

_client_adapter: TypeAdapter[ClientMessage] = TypeAdapter(ClientMessage)
_server_adapter: TypeAdapter[ServerMessage] = TypeAdapter(ServerMessage)


def parse_client_message(raw: str | bytes) -> AnyClientMessage:
    """Valide un message reçu d'un mobile. Lève pydantic.ValidationError si invalide
    (y compris JSON mal formé : type d'erreur 'json_invalid')."""
    return _client_adapter.validate_json(raw)


def parse_server_message(raw: str | bytes) -> Any:
    """Valide un message backend -> mobile (utile pour les tests)."""
    return _server_adapter.validate_json(raw)


def dump(msg: BaseModel) -> str:
    """Sérialise un message : champs vides omis (jamais de null), dates ISO 8601."""
    return msg.model_dump_json(exclude_none=True)
