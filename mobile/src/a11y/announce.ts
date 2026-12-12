/**
 * Faire dire un message à la passagère, par un seul canal :
 * - lecteur d'écran actif (TalkBack, VoiceOver) : AccessibilityInfo.announceForAccessibility ;
 * - sinon : synthèse vocale expo-speech, en français.
 * Jamais les deux : deux voix en même temps sont incompréhensibles.
 *
 * L'état du lecteur d'écran est lu au chargement du module puis suivi en continu (événement
 * `screenReaderChanged`) : on peut activer ou couper TalkBack pendant que l'app tourne.
 */

import * as Speech from 'expo-speech';
import { AccessibilityInfo, Platform } from 'react-native';

const SPEECH_LANGUAGE = 'fr-FR';

let screenReaderOn = false;

// Sur le web (démo sur ordinateur), react-native-web répond toujours « lecteur actif » et son
// announceForAccessibility ne fait rien : on y utilise donc toujours la synthèse vocale.
if (Platform.OS !== 'web') {
  AccessibilityInfo.isScreenReaderEnabled()
    .then((enabled) => {
      screenReaderOn = enabled;
    })
    .catch(() => {
      // Inconnu : on garde la synthèse vocale, qui parle dans tous les cas.
    });
  AccessibilityInfo.addEventListener('screenReaderChanged', (enabled: boolean) => {
    screenReaderOn = enabled;
  });
}

export interface AnnounceOptions {
  /** Coupe la phrase en cours (synthèse vocale) : la nouvelle information passe en premier. */
  interrupt?: boolean;
}

export function isScreenReaderOn(): boolean {
  return screenReaderOn;
}

export function announce(message: string, options: AnnounceOptions = {}): void {
  if (!message) return;
  if (screenReaderOn) {
    AccessibilityInfo.announceForAccessibility(message);
    return;
  }
  if (options.interrupt) Speech.stop().catch(() => {});
  Speech.speak(message, { language: SPEECH_LANGUAGE });
}

/** Coupe la synthèse vocale en cours (ex. quand la passagère commence à parler). */
export function stopSpeaking(): void {
  Speech.stop().catch(() => {});
}
