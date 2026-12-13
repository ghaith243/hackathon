/**
 * Lien permanent avec le passager (ajout A-14), côté PROCHE.
 *
 * 1. UNE seule fois, le proche saisit le code que le passager lui a donné : `POST /pairing`
 *    {code, contact_id, name?} → {token, link_id}. Le jeton est gardé sur le téléphone (src/identity.ts).
 * 2. Ensuite, l'application demande régulièrement `GET /links/active` (en-tête X-Contact-Token) : les courses en cours
 *    de SON passager. Elle les rejoint toute seule (`join` avec `pair_token`). Rien à saisir.
 * 3. Le proche peut quitter le lien (`DELETE /links`) ; le passager peut le retirer (`contact_revoke`, le serveur répond 401).
 *
 * Si le serveur a désactivé l'appariement (RAFIK_PAIRING=0), le proche rejoint comme avant la course de démo.
 */

import { httpBaseFromWs, resolveBackendUrl } from '@/config';
import { getContactToken, getDeviceId, setContactToken } from '@/identity';
import { startRideSession, stopRideSession } from '@/ws/sync';

const TIMEOUT_MS = 10_000;
const TOKEN_HEADER = 'X-Contact-Token';

export type PairResult =
  | { ok: true }
  | { ok: false; message: string };

/** Garde seulement les chiffres : « 482 913 » (dicté par groupes de trois) devient « 482913 ». */
export function cleanCode(input: string): string {
  return input.replace(/\D/g, '');
}

async function call(path: string, init: RequestInit): Promise<Response | null> {
  const backend = resolveBackendUrl();
  if (!backend.ok) return null;
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), TIMEOUT_MS);
  try {
    return await fetch(`${httpBaseFromWs(backend.url)}${path}`, { ...init, signal: abort.signal });
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

export async function pairWithCode(input: string, name?: string): Promise<PairResult> {
  const code = cleanCode(input);
  if (code.length !== 6) return { ok: false, message: 'Le code a six chiffres. Vérifiez-le et recommencez.' };

  const backend = resolveBackendUrl();
  if (!backend.ok) return { ok: false, message: backend.problem };

  const response = await call('/pairing', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ code, contact_id: getDeviceId(), ...(name ? { name } : {}) }),
  });
  if (!response) return { ok: false, message: 'Pas de connexion au serveur. Vérifiez le wifi et réessayez.' };

  const body = (await response.json().catch(() => null)) as { token?: string; detail?: string } | null;
  if (response.ok && body?.token) {
    setContactToken(body.token); // lien établi une fois pour toutes ; la connexion aux courses se fait ensuite toute seule
    return { ok: true };
  }
  if (response.status === 404 && /désactiv/i.test(body?.detail ?? '')) {
    startRideSession('trusted_contact'); // serveur sans appariement : course de démo, comme avant
    return { ok: true };
  }
  if (response.status === 429) return { ok: false, message: 'Trop d’essais. Réessayez dans quelques minutes.' };
  if (response.status === 404) return { ok: false, message: 'Code incorrect, expiré ou déjà utilisé. Demandez un nouveau code au passager.' };
  return { ok: false, message: 'Le serveur a refusé le code. Réessayez.' };
}

export type ActiveRides =
  | { status: 'ok'; rides: string[] }
  | { status: 'revoked' } // le passager (ou le serveur) a coupé le lien : le jeton ne vaut plus rien
  | { status: 'error' }; // pas de réseau ou serveur en panne : on réessaiera, le lien n'est PAS perdu

/** Les courses en cours du passager lié à ce téléphone. */
export async function fetchActiveRides(): Promise<ActiveRides> {
  const token = getContactToken();
  if (!token) return { status: 'revoked' };
  const response = await call('/links/active', { headers: { [TOKEN_HEADER]: token } });
  if (!response) return { status: 'error' };
  if (response.status === 401) return { status: 'revoked' };
  if (!response.ok) return { status: 'error' };
  const body = (await response.json().catch(() => null)) as { rides?: { course_id?: string }[] } | null;
  const rides = (body?.rides ?? []).map((r) => r.course_id).filter((id): id is string => typeof id === 'string');
  return { status: 'ok', rides };
}

/** Rejoint une course du passager avec le jeton gardé. Retourne false s'il n'y a plus de jeton. */
export function joinLinkedRide(courseId: string): boolean {
  const token = getContactToken();
  if (!token) return false;
  return startRideSession('trusted_contact', { courseId, pairToken: token });
}

/** Le proche quitte le lien. Le jeton local est effacé même si le serveur ne répond pas. */
export async function leaveLink(): Promise<void> {
  const token = getContactToken();
  stopRideSession();
  setContactToken(null);
  if (token) await call('/links', { method: 'DELETE', headers: { [TOKEN_HEADER]: token } });
}

/** Le serveur a dit 401 : on oublie le jeton et on quitte la course en cours. */
export function dropRevokedLink(): void {
  stopRideSession();
  setContactToken(null);
}
