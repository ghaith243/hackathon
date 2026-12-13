/**
 * Faire dire un message à la passagère. Tout passe par le haut-parleur unique (src/voice/speaker.ts) : file
 * d'attente, darija enregistrée, vitesse, mode discret, et lecteur d'écran (une seule voix à la fois).
 *
 * Ce module garde aussi l'état du lecteur d'écran (TalkBack, VoiceOver), lu au chargement puis suivi en continu :
 * les écrans s'en servent pour choisir les gestes (maintenir, ou double-tap).
 */

import { AccessibilityInfo, Platform } from 'react-native';

import { sayText, silence } from '@/voice/speaker';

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

/**
 * Dit une phrase par le haut-parleur unique de l'app (src/voice/speaker.ts) : file d'attente, darija enregistrée
 * si la phrase vient du catalogue, vitesse réglée, lecteur d'écran respecté.
 * `interrupt` : la phrase remplace ce qui attend (réponse immédiate à un geste) ; l'urgent n'est jamais coupé.
 */
export function announce(message: string, options: AnnounceOptions = {}): void {
  if (!message) return;
  sayText(message, { flush: options.interrupt });
}

/** Coupe la parole en cours et vide la file (ex. quand la passagère commence à parler). */
export function stopSpeaking(): void {
  silence();
}
