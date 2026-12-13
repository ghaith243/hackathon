/**
 * Relie le client WebSocket unique au store : le seul endroit où les messages du serveur deviennent de l'état.
 *
 * Les écrans appellent `startRideSession(role)` (écran de choix du rôle) et `stopRideSession()`.
 */

import { DEMO_COURSE_ID, resolveBackendUrl } from '@/config';
import { getDeviceId } from '@/identity';
import type { Role } from '@/protocol';
import { useRideStore } from '@/store/rideStore';
import { onContactCode } from '@/voice/contactCode';
import { startPassengerPosition, stopPassengerPosition } from '@/voice/position';
import { onDeviceCue, onProposal, onQuestion, onSpoken, onTrace } from '@/voice/serverVoice';
import { rideSocket } from '@/ws/client';

let bound = false;

/** Abonnements posés une seule fois pour toute la vie de l'app. */
function bindStoreOnce(): void {
  if (bound) return;
  bound = true;
  const store = useRideStore.getState;
  const passenger = () => store().role === 'passenger';

  rideSocket.onStatus((status) => store().setConnection(status));
  rideSocket.on('joined', (m) => {
    store().applyJoined(m.state);
    // Sans position du passager, le concierge ne peut rien proposer (INTEGRATION.md de B).
    if (store().role === 'passenger') startPassengerPosition();
  });
  rideSocket.on('ride_state', (m) => store().applyRideState(m));
  rideSocket.on('vehicle_position', (m) => store().applyVehicle(m));
  rideSocket.on('ride_proposal', (m) => {
    if (passenger()) onProposal(m); // avant applyProposal : la liste des propositions répondues est encore à jour
    store().applyProposal(m);
  });
  rideSocket.on('guardian_question', (m) => {
    store().applyGuardianQuestion(m);
    if (passenger()) onQuestion(m);
  });
  rideSocket.on('trusted_alert', (m) => store().addAlert(m));
  // Code à donner au proche (A-14) : envoyé au passager seul ; il est lu à voix haute, une fois par réception.
  rideSocket.on('contact_code', (m) => {
    store().setContactCode(m);
    if (passenger()) onContactCode(m.code, m.expires_in_s);
  });
  rideSocket.on('agent_trace', (m) => {
    store().addTrace(m);
    if (passenger()) onTrace(m);
  });
  // `spoken` et `device_cue` sont envoyés au seul rôle concerné ; on ne les traite que côté passager ici
  // (le chauffeur, écran de E, s'y abonne de son côté).
  rideSocket.on('spoken', (m) => {
    if (passenger()) onSpoken(m);
  });
  rideSocket.on('device_cue', (m) => {
    if (passenger()) onDeviceCue(m);
  });
  rideSocket.onPending((m) => {
    if (m.type === 'last_meter') store().applyLastMeter(m);
  });
  rideSocket.on('error', (m) => {
    console.warn(`[ws] erreur serveur ${m.code}: ${m.message}`);
    store().setLastError(m);
  });
}

export interface SessionOptions {
  /** Course à rejoindre (par défaut : la course de démo). Le proche reçoit la sienne en saisissant le code. */
  courseId?: string;
  /** Jeton d'appariement (A-14), exigé du proche quand le serveur l'active. */
  pairToken?: string;
}

/**
 * Rejoint une course avec ce rôle (par défaut la course de démo).
 * Retourne false si l'adresse du serveur est mal configurée (le problème est dans le store, à annoncer).
 */
export function startRideSession(role: Role, options: SessionOptions = {}): boolean {
  bindStoreOnce();
  const store = useRideStore.getState();
  const courseId = options.courseId ?? DEMO_COURSE_ID;
  if (
    store.role === role &&
    store.courseId === courseId &&
    !options.pairToken && // un nouveau jeton remplace toujours la session du proche
    rideSocket.status !== 'idle' &&
    rideSocket.status !== 'failed'
  ) {
    return true; // déjà dans la course avec ce rôle : on garde la connexion
  }

  // Identifiant FIXE du téléphone (src/identity.ts) : c'est lui qui relie un passager à son proche d'une course à l'autre.
  const userId = getDeviceId();
  store.beginSession(role, userId, courseId);

  const backend = resolveBackendUrl();
  if (!backend.ok) {
    rideSocket.stop();
    store.setConfigProblem(backend.problem);
    return false;
  }
  rideSocket.start(backend.url, {
    course_id: courseId,
    role,
    user_id: userId,
    ...(options.pairToken ? { pair_token: options.pairToken } : {}),
  });
  return true;
}

export function stopRideSession(): void {
  stopPassengerPosition();
  rideSocket.stop();
  useRideStore.getState().endSession();
}
