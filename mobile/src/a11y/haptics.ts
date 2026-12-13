/**
 * Vocabulaire de vibrations : un sens = un motif, toujours le même, dans toute l'app.
 *   tap          : « j'ai reçu ton appui »            (un impact léger)
 *   confirmation : « c'est fait »                     (notification de succès)
 *   attention    : « écoute, une question arrive »    (notification d'avertissement)
 *   alerte       : « urgence »                        (trois notifications d'erreur, à 400 ms d'écart)
 *   silencieux   : « alerte silencieuse partie »      (le plus bref tic du téléphone, rien d'autre)
 *   proximity    : « la voiture approche »            (impact répété, de plus en plus rapide et fort :
 *                                                       rythme décidé par src/a11y/proximity.ts)
 *
 * Une vibration qui échoue (téléphone sans vibreur, web) ne doit jamais bloquer l'app : erreurs ignorées.
 */

import * as Haptics from 'expo-haptics';

const ALERT_REPEAT = 3;
const ALERT_GAP_MS = 400;

function safe(promise: Promise<void>): void {
  promise.catch(() => {});
}

export function tap(): void {
  safe(Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Light));
}

/** Code de détresse envoyé : un tic, le plus court possible. Ni son, ni écran : le chauffeur ne doit rien remarquer. */
export function silencieux(): void {
  safe(Haptics.selectionAsync());
}

export function confirmation(): void {
  safe(Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success));
}

export function attention(): void {
  safe(Haptics.notificationAsync(Haptics.NotificationFeedbackType.Warning));
}

export function alerte(): void {
  for (let i = 0; i < ALERT_REPEAT; i += 1) {
    setTimeout(() => safe(Haptics.notificationAsync(Haptics.NotificationFeedbackType.Error)), i * ALERT_GAP_MS);
  }
}

const PROXIMITY_STYLE = {
  light: Haptics.ImpactFeedbackStyle.Light,
  medium: Haptics.ImpactFeedbackStyle.Medium,
  heavy: Haptics.ImpactFeedbackStyle.Heavy,
} as const;

export function proximity(level: keyof typeof PROXIMITY_STYLE): void {
  safe(Haptics.impactAsync(PROXIMITY_STYLE[level]));
}
