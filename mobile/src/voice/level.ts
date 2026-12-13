/**
 * Ce que l'écran a besoin de savoir pour MONTRER la voix (components/VoiceWave.tsx) :
 * - `micLevel` : niveau du micro de la passagère, 0 (silence) à 1 (voix forte). Valeur partagée Reanimated :
 *   l'enregistreur l'écrit toutes les 100 ms, la vague la lit sur le fil graphique, sans redessiner React.
 * - « Rafik parle » : vrai pendant qu'un message est lu (src/voice/speaker.ts). La synthèse vocale ne donne pas de
 *   niveau sonore : la vague de Rafik est donc une amplitude simulée, affichée seulement pendant qu'il parle.
 */

import { makeMutable } from 'react-native-reanimated';

/** En dessous : silence. Au-dessus : voix forte. Décibels pleine échelle (dBFS), à régler sur téléphone. */
const FLOOR_DB = -55;
const LOUD_DB = -12;

export const micLevel = makeMutable(0);

/** Niveau mesuré par l'enregistreur (dBFS, -160 à 0) → 0..1. */
export function setMicLevelDb(db: number | undefined): void {
  const x = typeof db === 'number' ? (db - FLOOR_DB) / (LOUD_DB - FLOOR_DB) : 0;
  micLevel.set(Math.min(1, Math.max(0, x)));
}

export function resetMicLevel(): void {
  micLevel.set(0);
}

// --- Rafik parle ---

type Listener = (speaking: boolean) => void;
const listeners = new Set<Listener>();
let speaking = false;

export function setRafikSpeaking(on: boolean): void {
  if (on === speaking) return;
  speaking = on;
  for (const l of listeners) l(on);
}

export function isRafikSpeaking(): boolean {
  return speaking;
}

/** S'abonne aux débuts et fins de parole de Rafik. Retourne la fonction de désabonnement. */
export function onRafikSpeaking(listener: Listener): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
