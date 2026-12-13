/**
 * Voix darija du serveur : l'audio d'une phrase du catalogue fermé, prononcée par le serveur (GET /speech, B).
 *
 * L'appli ne fait qu'une demande « dis cette phrase » (identifiant + valeurs) : jamais de texte libre. Le serveur
 * garde chaque audio en mémoire, donc une phrase déjà dite repart tout de suite.
 * Pas d'audio à temps (serveur injoignable, voix darija désactivée) → `null` : le haut-parleur dit alors la
 * phrase en français avec la voix du téléphone. Jamais de silence.
 */

import { httpBaseFromWs, resolveBackendUrl } from '@/config';

/** Le serveur abandonne à 8 s ; un peu de marge pour le réseau. */
const FETCH_TIMEOUT_MS = 9500;

/** Adresse déjà vérifiée (le serveur a répondu 200) : rejouée sans redemander. */
const verified = new Set<string>();
const pending = new Map<string, Promise<string | null>>();

function speechUrl(phraseId: string, slots: Readonly<Record<string, string>>): string | null {
  const backend = resolveBackendUrl();
  if (!backend.ok) return null;
  const query = `phrase_id=${encodeURIComponent(phraseId)}`;
  const withSlots = Object.keys(slots).length > 0 ? `${query}&slots=${encodeURIComponent(JSON.stringify(slots))}` : query;
  return `${httpBaseFromWs(backend.url)}/speech?${withSlots}`;
}

/** Demande l'audio darija (dès que la phrase entre dans la file) ; l'adresse à jouer, ou `null`. */
export function prepareDarija(phraseId: string, slots: Readonly<Record<string, string>>): Promise<string | null> {
  const url = speechUrl(phraseId, slots);
  if (!url) return Promise.resolve(null);
  if (verified.has(url)) return Promise.resolve(url);
  const inFlight = pending.get(url);
  if (inFlight) return inFlight;
  const request = check(url).finally(() => pending.delete(url));
  pending.set(url, request);
  return request;
}

async function check(url: string): Promise<string | null> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), FETCH_TIMEOUT_MS);
  try {
    const response = await fetch(url, { signal: controller.signal });
    if (!response.ok) return null; // 503 : pas d'audio à temps ; 404/422 : phrase refusée
    verified.add(url);
    return url;
  } catch {
    return null; // hors connexion ou trop lent
  } finally {
    clearTimeout(timer);
  }
}
