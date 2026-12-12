/**
 * Relie le client WebSocket unique au store : le seul endroit où les messages du serveur deviennent de l'état.
 *
 * Les écrans appellent `startRideSession(role)` (écran de choix du rôle) et `stopRideSession()`.
 */

import { DEMO_COURSE_ID, resolveBackendUrl } from '@/config';
import type { Role } from '@/protocol';
import { useRideStore } from '@/store/rideStore';
import { rideSocket } from '@/ws/client';

let bound = false;

/** Abonnements posés une seule fois pour toute la vie de l'app. */
function bindStoreOnce(): void {
  if (bound) return;
  bound = true;
  const store = useRideStore.getState;

  rideSocket.onStatus((status) => store().setConnection(status));
  rideSocket.on('joined', (m) => store().applyJoined(m.state));
  rideSocket.on('ride_state', (m) => store().applyRideState(m));
  rideSocket.on('vehicle_position', (m) => store().applyVehicle(m));
  rideSocket.on('ride_proposal', (m) => store().applyProposal(m));
  rideSocket.on('guardian_question', (m) => store().applyGuardianQuestion(m));
  rideSocket.on('trusted_alert', (m) => store().addAlert(m));
  rideSocket.on('agent_trace', (m) => store().addTrace(m));
  rideSocket.onPending((m) => {
    if (m.type === 'last_meter') store().applyLastMeter(m);
  });
  rideSocket.on('error', (m) => {
    console.warn(`[ws] erreur serveur ${m.code}: ${m.message}`);
    store().setLastError(m);
  });
}

/** Identifiant de l'appareil pour cette session ([A-Za-z0-9_-]{1,64}, comme l'exige le contrat). */
function makeUserId(role: Role): string {
  return `u-${role}-${Math.random().toString(36).slice(2, 10)}`;
}

/**
 * Rejoint la course de démo avec ce rôle.
 * Retourne false si l'adresse du serveur est mal configurée (le problème est dans le store, à annoncer).
 */
export function startRideSession(role: Role): boolean {
  bindStoreOnce();
  const store = useRideStore.getState();
  if (store.role === role && rideSocket.status !== 'idle' && rideSocket.status !== 'failed') {
    return true; // déjà dans la course avec ce rôle : on garde la connexion
  }

  const userId = makeUserId(role);
  store.beginSession(role, userId, DEMO_COURSE_ID);

  const backend = resolveBackendUrl();
  if (!backend.ok) {
    rideSocket.stop();
    store.setConfigProblem(backend.problem);
    return false;
  }
  rideSocket.start(backend.url, { course_id: DEMO_COURSE_ID, role, user_id: userId });
  return true;
}

export function stopRideSession(): void {
  rideSocket.stop();
  useRideStore.getState().endSession();
}
