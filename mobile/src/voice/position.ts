/**
 * Position du passager envoyée au serveur (message `position` du contrat).
 *
 * Sans elle, le concierge de B ne peut proposer aucune course : il ne sait pas d'où partir
 * (backend/app/agents/INTEGRATION.md, « Passager », point 1). On l'envoie donc :
 * - à chaque `joined` (première connexion et reconnexions) ;
 * - puis toutes les POSITION_EVERY_MS tant que la passagère est dans la course.
 *
 * GPS refusé ou indisponible (aperçu web, intérieur) : on envoie le point de départ de la démo de A et on le
 * journalise. On l'annonce une seule fois : la passagère doit savoir que Rafik ne connaît pas sa vraie position.
 */

import * as Location from 'expo-location';
import { Platform } from 'react-native';

import { announce } from '@/a11y/announce';
import { USE_DEMO_POSITION } from '@/config';
import { DEMO_PICKUP } from '@/pending-contract';
import { rideSocket } from '@/ws/client';

const POSITION_EVERY_MS = 30_000;

let timer: ReturnType<typeof setInterval> | null = null;
let permission: 'unknown' | 'granted' | 'denied' = 'unknown';
let fallbackAnnounced = false;

async function readPosition(): Promise<{ lat: number; lon: number; accuracy_m?: number } | null> {
  if (USE_DEMO_POSITION || Platform.OS === 'web') return null;
  try {
    if (permission === 'unknown') {
      const { status } = await Location.requestForegroundPermissionsAsync();
      permission = status === 'granted' ? 'granted' : 'denied';
    }
    if (permission !== 'granted') return null;
    const p = await Location.getCurrentPositionAsync({ accuracy: Location.Accuracy.Balanced });
    return {
      lat: p.coords.latitude,
      lon: p.coords.longitude,
      accuracy_m: p.coords.accuracy ?? undefined,
    };
  } catch (e) {
    console.warn('[position] GPS indisponible', e);
    return null;
  }
}

async function sendOnce(): Promise<void> {
  const real = await readPosition();
  const point = real ?? { lat: DEMO_PICKUP.lat, lon: DEMO_PICKUP.lon };
  if (!real) {
    console.info('[position] position de démo envoyée (GPS refusé, indisponible ou désactivé)');
    if (!fallbackAnnounced && !USE_DEMO_POSITION && Platform.OS !== 'web') {
      fallbackAnnounced = true;
      announce('Je ne connais pas votre position. J’utilise le point de départ de la démonstration.');
    }
  }
  rideSocket.send({
    type: 'position',
    ...point,
    ts: new Date().toISOString(),
  });
}

/** À appeler à chaque `joined` du passager. */
export function startPassengerPosition(): void {
  void sendOnce();
  if (timer) clearInterval(timer);
  timer = setInterval(() => void sendOnce(), POSITION_EVERY_MS);
}

export function stopPassengerPosition(): void {
  if (timer) clearInterval(timer);
  timer = null;
}
