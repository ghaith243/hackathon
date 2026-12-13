/**
 * Réglages de la voix, gardés d'une ouverture de l'app à l'autre.
 *
 * Stockage : un petit fichier JSON dans le dossier de documents de l'app (expo-file-system, déjà installé, inclus
 * dans Expo Go) ; sur le web (démo), localStorage. Un stockage en panne ne bloque jamais la voix : on garde les
 * valeurs en mémoire.
 *
 * - speed : vitesse de parole, pour la synthèse vocale ET les enregistrements (lecture accélérée avec correction
 *   de hauteur : la voix ne devient pas aiguë).
 * - discreet : mode discret, choisi par la passagère. Expo Go ne sait pas détecter des écouteurs branchés : les
 *   messages sensibles (code sonore, questions de sûreté, alertes) ne sont alors pas dits à voix haute ; une
 *   vibration annonce qu'un message attend, et elle l'écoute quand elle le décide.
 */

import { File, Paths } from 'expo-file-system';
import { Platform } from 'react-native';

export type Speed = 'slow' | 'normal' | 'fast';

export interface VoiceSettings {
  speed: Speed;
  discreet: boolean;
}

/** Vitesse → multiplicateur (1 = vitesse normale du moteur de synthèse et de l'enregistrement). */
export const SPEED_RATE: Record<Speed, number> = { slow: 0.8, normal: 1, fast: 1.25 };

const DEFAULTS: VoiceSettings = { speed: 'normal', discreet: false };
const FILE_NAME = 'rafik-voix.json';

let current: VoiceSettings = load();
const listeners = new Set<(s: VoiceSettings) => void>();

function parse(raw: string | null): VoiceSettings {
  try {
    const data = raw ? (JSON.parse(raw) as Partial<VoiceSettings>) : {};
    return {
      speed: data.speed === 'slow' || data.speed === 'fast' ? data.speed : 'normal',
      discreet: data.discreet === true,
    };
  } catch {
    return DEFAULTS;
  }
}

function load(): VoiceSettings {
  try {
    if (Platform.OS === 'web') return parse(globalThis.localStorage?.getItem(FILE_NAME) ?? null);
    const file = new File(Paths.document, FILE_NAME);
    return file.exists ? parse(file.textSync()) : DEFAULTS;
  } catch (e) {
    console.warn('[réglages] lecture impossible, valeurs par défaut', e);
    return DEFAULTS;
  }
}

function save(settings: VoiceSettings): void {
  const json = JSON.stringify(settings);
  try {
    if (Platform.OS === 'web') {
      globalThis.localStorage?.setItem(FILE_NAME, json);
      return;
    }
    const file = new File(Paths.document, FILE_NAME);
    if (!file.exists) file.create();
    file.write(json).catch((e: unknown) => console.warn('[réglages] écriture impossible', e));
  } catch (e) {
    console.warn('[réglages] écriture impossible', e);
  }
}

export function getVoiceSettings(): VoiceSettings {
  return current;
}

export function updateVoiceSettings(patch: Partial<VoiceSettings>): VoiceSettings {
  current = { ...current, ...patch };
  save(current);
  listeners.forEach((l) => l(current));
  return current;
}

export function onVoiceSettings(listener: (s: VoiceSettings) => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
