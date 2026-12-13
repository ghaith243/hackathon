/**
 * Contrat WebSocket Rafik, côté mobile.
 *
 * Miroir de backend/app/protocol.py (source de vérité de la validation) et de shared/protocol.md.
 * NE PAS MODIFIER sans le signaler à toute l'équipe : les trois fichiers doivent rester synchronisés.
 *
 * Conventions : champs en snake_case (identiques au JSON), horodatages ISO 8601 UTC,
 * prix en millimes (1 TND = 1000 millimes), champs optionnels absents quand vides.
 */

export const PROTOCOL_VERSION = 1;

// ---------------------------------------------------------------------------
// Types communs
// ---------------------------------------------------------------------------

export type Role = 'passenger' | 'driver' | 'trusted_contact';

export type RideState =
  | 'requested'
  | 'driver_assigned'
  | 'driver_en_route'
  | 'driver_arrived'
  | 'picked_up'
  | 'in_progress'
  | 'arrived'
  | 'cancelled'
  | 'replacement_pending';

/** Horodatage ISO 8601 UTC avec fuseau, ex. "2026-12-13T09:41:07Z" (Date.toISOString()). */
export type IsoDateTime = string;

export interface Place {
  lat: number;
  lon: number;
  label?: string;
}

export interface Choice {
  id: string;
  label: string;
}

// ---------------------------------------------------------------------------
// Mobile -> backend
// (`sender_role` est ajouté par le serveur au relais ; ne pas l'envoyer, il serait écrasé)
// ---------------------------------------------------------------------------

interface ClientBase {
  sender_role?: Role;
}

export interface Join extends ClientBase {
  type: 'join';
  protocol_version: number;
  course_id: string;
  role: Role;
  user_id: string;
  display_name?: string;
  /** Jeton remis par `POST /pairing` au proche qui a saisi le code du passager (ajout A-14). Exigé du rôle proche. */
  pair_token?: string;
}

export interface Position extends ClientBase {
  type: 'position';
  lat: number;
  lon: number;
  accuracy_m?: number;
  speed_mps?: number;
  heading_deg?: number;
  ts: IsoDateTime;
}

export type AudioFormat = 'm4a' | 'wav' | 'mp3' | 'webm';

/** modality "text" => `text` obligatoire ; modality "voice" => `audio_b64` + `audio_format` obligatoires. */
export interface UserRequest extends ClientBase {
  type: 'user_request';
  modality: 'voice' | 'text';
  text?: string;
  audio_b64?: string;
  audio_format?: AudioFormat;
  lang_hint?: string;
  /** question_id d'un guardian_question auquel cette demande répond (réponse parlée). */
  reply_to?: string;
}

export interface RideConfirm extends ClientBase {
  type: 'ride_confirm';
  proposal_id: string;
  accepted: boolean;
}

export type DriverDeclarationKind = 'traffic' | 'detour' | 'breakdown' | 'accident';

export interface DriverDeclaration extends ClientBase {
  type: 'driver_declaration';
  kind: DriverDeclarationKind;
  details?: string;
}

export interface ImpactHint extends ClientBase {
  type: 'impact_hint';
  magnitude_g: number;
  ts: IsoDateTime;
}

/** Au moins un de `choice_id` / `text` est obligatoire. */
export interface PassengerAnswer extends ClientBase {
  type: 'passenger_answer';
  question_id: string;
  choice_id?: string;
  text?: string;
}

/** Le passager demande le code à donner à son proche (ajout A-14). Réponse : `contact_code`, à lui seul. */
export interface ContactCodeRequest extends ClientBase {
  type: 'contact_code_request';
  /** false : répète le code encore valable ; true : un nouveau code remplace l'ancien. */
  renew?: boolean;
}

/** Le passager retire ses proches de confiance liés (ajout A-14). Réponse : `spoken` contact_revoked. */
export interface ContactRevoke extends ClientBase {
  type: 'contact_revoke';
}

export type DemoScenario = 'deviation' | 'breakdown' | 'shock' | 'approach' | 'start' | 'reset';

/** Commande de démo, appliquée à la course de la connexion. Jamais relayée aux autres clients. */
export interface DemoTrigger extends ClientBase {
  type: 'demo_trigger';
  scenario: DemoScenario;
}

export type ClientMessage =
  | Join
  | Position
  | UserRequest
  | RideConfirm
  | DriverDeclaration
  | ImpactHint
  | PassengerAnswer
  | ContactCodeRequest
  | ContactRevoke
  | DemoTrigger;

// ---------------------------------------------------------------------------
// Backend -> mobile
// ---------------------------------------------------------------------------

export interface Joined {
  type: 'joined';
  course_id: string;
  role: Role;
  state: RideState;
}

/** Code d'appariement du proche : 6 chiffres, envoyé au passager seul (ajout A-14). */
export interface ContactCode {
  type: 'contact_code';
  code: string;
  expires_in_s: number;
}

export interface RideProposal {
  type: 'ride_proposal';
  proposal_id: string;
  pickup: Place;
  dropoff: Place;
  /** Entier en millimes (14500 = 14,500 TND). */
  price_millimes: number;
  eta_min: number;
  expires_at: IsoDateTime;
  /** Phrase prête à être lue à voix haute. */
  spoken_text: string;
}

export interface RideStateChanged {
  type: 'ride_state';
  state: RideState;
  previous_state?: RideState;
  reason?: string;
  ts: IsoDateTime;
}

/** Position du véhicule émise par le serveur (rejeu GPS de démo). Distincte de `Position` (fait envoyé par un téléphone). */
export interface VehiclePosition {
  type: 'vehicle_position';
  lat: number;
  lon: number;
  /** Mètres par seconde. */
  speed_mps?: number;
  /** Cap en degrés [0, 360), 0 = nord. */
  heading_deg?: number;
  ts: IsoDateTime;
}

export type GuardianTrigger =
  | 'route_deviation'
  | 'unexpected_stop'
  | 'impact'
  | 'breakdown'
  | 'other';

export interface GuardianQuestion {
  type: 'guardian_question';
  question_id: string;
  trigger: GuardianTrigger;
  text: string;
  /** 1 à 4 choix. */
  choices: Choice[];
  timeout_s: number;
}

export type AlertLevel = 'info' | 'warning' | 'critical';

export interface TrustedAlert {
  type: 'trusted_alert';
  level: AlertLevel;
  text: string;
  position?: Place;
  ts: IsoDateTime;
}

/** Phrase à dire à voix haute à CE rôle (enregistrement darija de `phrase_id`, sinon synthèse de `text`). */
export interface Spoken {
  type: 'spoken';
  phrase_id: string;
  text: string;
  slots?: Record<string, string>;
}

/** Signal physique du téléphone du passager : sonner (être repéré à l'oreille) ou vibrer. Aucun texte. */
export interface DeviceCue {
  type: 'device_cue';
  pattern: 'ring' | 'alert_shared' | 'help_coming';
  duration_s?: number;
}

export type AgentName =
  | 'emergency_rule'
  | 'orchestrator'
  | 'concierge'
  | 'guardian'
  | 'last_meter'
  | 'trusted_copilot';

export interface AgentTrace {
  type: 'agent_trace';
  agent: AgentName;
  action: string;
  tool?: string;
  args?: Record<string, unknown>;
  result?: string;
  ts: IsoDateTime;
}

export type ErrorCode =
  | 'invalid_json'
  | 'invalid_message'
  | 'not_joined'
  | 'already_joined'
  | 'unsupported_version'
  | 'forbidden'
  | 'payload_too_large';

export interface ErrorMessage {
  type: 'error';
  code: ErrorCode;
  message: string;
  detail?: string;
}

export type ServerMessage =
  | Joined
  | ContactCode
  | RideProposal
  | RideStateChanged
  | VehiclePosition
  | GuardianQuestion
  | TrustedAlert
  | Spoken
  | DeviceCue
  | AgentTrace
  | ErrorMessage;

/**
 * Ce que le mobile peut recevoir : les messages du serveur ET les messages des autres
 * clients de la course, relayés tels quels (avec `sender_role` renseigné par le serveur).
 */
export type IncomingMessage = ServerMessage | ClientMessage;

// ---------------------------------------------------------------------------
// Aide à la (dé)sérialisation
// ---------------------------------------------------------------------------

const INCOMING_TYPES: ReadonlySet<string> = new Set<IncomingMessage['type']>([
  'join',
  'position',
  'user_request',
  'ride_confirm',
  'driver_declaration',
  'impact_hint',
  'passenger_answer',
  'joined',
  'contact_code',
  'ride_proposal',
  'ride_state',
  'vehicle_position',
  'guardian_question',
  'trusted_alert',
  'spoken',
  'device_cue',
  'agent_trace',
  'error',
]);

/**
 * Contrôle léger : JSON valide, objet, `type` connu. Retourne null sinon.
 * La validation stricte des champs est faite par le backend (Pydantic) : il est la source de vérité,
 * le mobile fait confiance à ce qu'il émet.
 */
export function parseIncomingMessage(raw: string): IncomingMessage | null {
  try {
    const data: unknown = JSON.parse(raw);
    if (
      typeof data === 'object' &&
      data !== null &&
      typeof (data as { type?: unknown }).type === 'string' &&
      INCOMING_TYPES.has((data as { type: string }).type)
    ) {
      return data as IncomingMessage;
    }
  } catch {
    // JSON invalide : ignoré, l'appelant décide quoi annoncer à l'utilisateur.
  }
  return null;
}

export function serializeClientMessage(message: ClientMessage): string {
  return JSON.stringify(message);
}
