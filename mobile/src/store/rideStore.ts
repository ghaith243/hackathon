/**
 * État de la course partagé par tous les écrans (passager, chauffeur, proche, trace, démo).
 *
 * Copie locale de ce que le serveur a décidé : le mobile ne décide rien. Les actions `apply*` ne sont appelées
 * que par ws/sync.ts, à partir des messages reçus. Les écrans lisent avec un sélecteur :
 *   const rideState = useRideStore((s) => s.rideState);
 * pour n'être redessinés que si cette valeur change (pas à chaque position de la voiture).
 */

import { create } from 'zustand';

import type { LatLon } from '@/geo';
import type { LastMeter } from '@/pending-contract';
import type { ConnectionStatus } from '@/ws/client';
import type {
  AgentTrace,
  ContactCode,
  ErrorMessage,
  GuardianQuestion,
  Place,
  RideProposal,
  RideState,
  RideStateChanged,
  Role,
  TrustedAlert,
  VehiclePosition,
} from '@/protocol';

/** États où le passager attend sa voiture (le guidage du dernier mètre a un sens). */
export const WAITING_FOR_CAR: ReadonlySet<RideState> = new Set<RideState>([
  'driver_assigned',
  'driver_en_route',
  'driver_arrived',
]);

/** Course commencée dès que la passagère est à bord, jusqu'à l'arrivée finale. */
export const ON_TRIP: ReadonlySet<RideState> = new Set<RideState>([
  'picked_up',
  'in_progress',
]);

const MAX_ALERTS = 50;
const MAX_TRACES = 200;

export interface LastMeterGuide {
  phraseId: string;
  text: string;
  code: string | null;
  landmark: string | null;
  at: number;
}

/** Code à donner au proche (ajout A-14) : `expiresAt` en ms, horloge du téléphone. */
export interface ContactCodeState {
  code: string;
  expiresAt: number;
}

export interface Caption {
  text: string;
  at: number;
  fromServer: boolean;
}

/** Question du gardien avec l'instant (ms, horloge du téléphone) où l'attente T1 se termine. */
export type PendingGuardianQuestion = GuardianQuestion & { received_at: number; deadline_at: number };

export interface RideStore {
  // --- Session ---
  role: Role | null;
  userId: string | null;
  courseId: string | null;
  connection: ConnectionStatus;
  /** Problème de configuration (adresse du serveur) à annoncer, ou null. */
  configProblem: string | null;
  /** Dernière erreur renvoyée par le serveur. */
  lastError: ErrorMessage | null;

  // --- Course (décidée par le serveur) ---
  rideState: RideState | null;
  previousRideState: RideState | null;
  stateReason: string | null;
  /** Instant (ms) du dernier changement d'état reçu. */
  stateUpdatedAt: number | null;
  vehicle: VehiclePosition | null;
  proposal: RideProposal | null;
  /** Propositions auxquelles le passager a déjà répondu : un renvoi après reconnexion ne les rouvre pas. */
  answeredProposalIds: string[];
  guardianQuestion: PendingGuardianQuestion | null;
  /** Question du gardien entièrement lue : les touches « oui / non » comptent à partir de là. */
  guardianQuestionReadId: string | null;
  /** Dernier message du dernier mètre (contrat en attente, src/pending-contract.ts). */
  lastMeter: LastMeter | null;
  /** Point de prise en charge de la course acceptée (repli pour calculer la distance localement). */
  acceptedPickup: LatLon | null;
  /** Destination de la course acceptée (écran de trajet). */
  acceptedDropoff: Place | null;
  /** Guidage du dernier mètre envoyé par l'agent de B (`spoken` lm_passenger_…) : code et repère du serveur. */
  lastMeterGuide: LastMeterGuide | null;
  /** Dernière phrase dite par Rafik (sous-titres à l'écran, et fin de l'attente d'une réponse). */
  caption: Caption | null;
  alerts: TrustedAlert[];
  traces: AgentTrace[];
  /** Dernier code reçu pour le proche (passager seulement), ou null. */
  contactCode: ContactCodeState | null;

  // --- Actions ---
  beginSession: (role: Role, userId: string, courseId: string) => void;
  endSession: () => void;
  setConnection: (status: ConnectionStatus) => void;
  setConfigProblem: (problem: string | null) => void;
  setLastError: (error: ErrorMessage | null) => void;
  applyJoined: (state: RideState) => void;
  applyRideState: (message: RideStateChanged) => void;
  applyVehicle: (message: VehiclePosition) => void;
  applyProposal: (message: RideProposal) => void;
  applyGuardianQuestion: (message: GuardianQuestion) => void;
  /** Appelée quand le passager a répondu (ou que la question a expiré). */
  clearGuardianQuestion: (questionId: string) => void;
  markGuardianQuestionRead: (questionId: string) => void;
  setAcceptedDropoff: (place: Place | null) => void;
  clearProposal: (proposalId: string) => void;
  /** Le passager a dit oui ou non : la proposition est fermée et ne sera plus rouverte. */
  markProposalAnswered: (proposalId: string) => void;
  applyLastMeter: (message: LastMeter) => void;
  setAcceptedPickup: (pickup: LatLon) => void;
  applyLastMeterGuide: (guide: LastMeterGuide) => void;
  /** `fromServer` : phrase venue du serveur (met fin à l'attente d'une réponse), sinon phrase locale. */
  setCaption: (text: string, fromServer: boolean) => void;
  addAlert: (message: TrustedAlert) => void;
  addTrace: (message: AgentTrace) => void;
  setContactCode: (message: ContactCode) => void;
}

const emptyRide = {
  rideState: null,
  previousRideState: null,
  stateReason: null,
  stateUpdatedAt: null,
  vehicle: null,
  proposal: null,
  answeredProposalIds: [] as string[],
  guardianQuestion: null,
  guardianQuestionReadId: null as string | null,
  lastMeter: null as LastMeter | null,
  acceptedPickup: null as LatLon | null,
  acceptedDropoff: null as Place | null,
  lastMeterGuide: null as LastMeterGuide | null,
  caption: null as Caption | null,
  alerts: [],
  traces: [],
  contactCode: null as ContactCodeState | null,
} satisfies Partial<RideStore>;

/** Garde les `max` derniers éléments (les plus récents à la fin). */
function appendCapped<T>(list: T[], item: T, max: number): T[] {
  const next = [...list, item];
  return next.length > max ? next.slice(next.length - max) : next;
}

export const useRideStore = create<RideStore>()((set) => ({
  role: null,
  userId: null,
  courseId: null,
  connection: 'idle',
  configProblem: null,
  lastError: null,
  ...emptyRide,

  beginSession: (role, userId, courseId) =>
    set({ role, userId, courseId, configProblem: null, lastError: null, ...emptyRide }),
  endSession: () => set({ role: null, userId: null, courseId: null, lastError: null, ...emptyRide }),
  setConnection: (connection) => set({ connection }),
  setConfigProblem: (configProblem) => set({ configProblem }),
  setLastError: (lastError) => set({ lastError }),

  applyJoined: (state) =>
    set((s) => ({
      rideState: state,
      // À la reconnexion, l'état a pu changer pendant la coupure : on garde l'ancien comme « précédent ».
      previousRideState: s.rideState !== state ? s.rideState : s.previousRideState,
      stateUpdatedAt: Date.now(),
    })),
  applyRideState: (message) =>
    set((s) => {
      const waitingNow = WAITING_FOR_CAR.has(message.state);
      const wasWaiting = s.rideState !== null && WAITING_FOR_CAR.has(s.rideState);
      // Nouvelle attente (nouveau chauffeur) : l'ancienne position et l'ancien dernier mètre sont périmés,
      // sinon une voiture restée au point de départ de la course précédente rouvrirait le guidage à « 2 m ».
      const freshWait = waitingNow && !wasWaiting;
      return {
        // Plus d'attente de voiture (à bord, annulée…) : le dernier mètre de cette approche est périmé.
        lastMeter: waitingNow && !freshWait ? s.lastMeter : null,
        lastMeterGuide: waitingNow && !freshWait ? s.lastMeterGuide : null,
        vehicle: freshWait ? null : s.vehicle,
        rideState: message.state,
        previousRideState: message.previous_state ?? s.rideState,
        stateReason: message.reason ?? null,
        stateUpdatedAt: Date.now(),
      };
    }),
  applyVehicle: (vehicle) => set({ vehicle }),
  applyProposal: (proposal) =>
    set((s) => (s.answeredProposalIds.includes(proposal.proposal_id) ? s : { proposal })),
  applyGuardianQuestion: (message) => {
    const now = Date.now();
    set({ guardianQuestion: { ...message, received_at: now, deadline_at: now + message.timeout_s * 1000 } });
  },
  clearGuardianQuestion: (questionId) =>
    set((s) => (s.guardianQuestion?.question_id === questionId ? { guardianQuestion: null } : s)),
  markGuardianQuestionRead: (questionId) => set({ guardianQuestionReadId: questionId }),
  setAcceptedDropoff: (acceptedDropoff) => set({ acceptedDropoff }),
  clearProposal: (proposalId) =>
    set((s) => (s.proposal?.proposal_id === proposalId ? { proposal: null } : s)),
  applyLastMeter: (lastMeter) => set({ lastMeter }),
  setAcceptedPickup: (acceptedPickup) => set({ acceptedPickup }),
  applyLastMeterGuide: (guide) =>
    set((s) => ({
      // Une phrase sans code (« Je fais sonner votre téléphone ») garde le code et le repère déjà connus.
      lastMeterGuide: {
        ...guide,
        code: guide.code ?? s.lastMeterGuide?.code ?? null,
        landmark: guide.landmark ?? s.lastMeterGuide?.landmark ?? null,
      },
    })),
  setCaption: (text, fromServer) => set({ caption: { text, at: Date.now(), fromServer } }),
  markProposalAnswered: (proposalId) =>
    set((s) => ({
      answeredProposalIds: appendCapped(s.answeredProposalIds, proposalId, 20),
      proposal: s.proposal?.proposal_id === proposalId ? null : s.proposal,
    })),
  setContactCode: (message) =>
    set({ contactCode: { code: message.code, expiresAt: Date.now() + message.expires_in_s * 1000 } }),
  addAlert: (message) => set((s) => ({ alerts: appendCapped(s.alerts, message, MAX_ALERTS) })),
  addTrace: (message) => set((s) => ({ traces: appendCapped(s.traces, message, MAX_TRACES) })),
}));
