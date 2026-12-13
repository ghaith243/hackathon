/**
 * Réglages de la voix, demandés à la voix : RÈGLE locale, sans IA (comme le oui/non).
 *   « parle plus lentement », « bechwaya » → lent ; « plus vite », « fissa » → rapide ; « vitesse normale » ;
 *   « mode discret » / « désactive le mode discret » ; « écouter le message » (messages retenus).
 * La phrase entière doit être courte (≤ 8 mots) : « je veux aller vite à la gare » reste une demande de course.
 */

import { getVoiceSettings, updateVoiceSettings } from '@/voice/settings';
import { heldCount, playHeld } from '@/voice/speaker';

export type VoiceCommand = 'slower' | 'faster' | 'normal_speed' | 'discreet_on' | 'discreet_off' | 'play_held';

const RULES: [VoiceCommand, RegExp][] = [
  // L'ordre compte : « désactive le mode discret » avant « mode discret ».
  ['discreet_off', /\b(desactive|enleve|arrete|quitte|sans)\b.*\bdiscret\b|\bmode normal\b/],
  ['discreet_on', /\b(mode )?discret\b/],
  ['play_held', /\b(ecoute[rz]?|lis|lire|dis)\b.*\bmessages?\b|\bmessages? en attente\b/],
  ['normal_speed', /\bvitesse normale\b/],
  ['slower', /\b(plus|moins) (lentement|lent|vite)\b.*|\bdoucement\b|\bbe?chwa?ya\b|\bralenti[rs]?\b/],
  ['faster', /\bplus (vite|rapide(ment)?)\b|\bfissa\b|\bacceler/],
];

function normalize(text: string): string {
  return text
    .toLowerCase()
    .normalize('NFD')
    .replace(/[̀-ͯ]/g, '')
    .replace(/[^\p{L}\p{N}\s]/gu, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

export function classifyCommand(text: string): VoiceCommand | null {
  const t = normalize(text);
  if (!t || t.split(' ').length > 8) return null;
  for (const [command, rule] of RULES) {
    if (!rule.test(t)) continue;
    // « moins vite » ralentit, « plus lentement » aussi ; « plus vite » accélère (règle suivante).
    if (command === 'slower' && /\bplus vite\b/.test(t) && !/\bmoins vite\b/.test(t)) continue;
    return command;
  }
  return null;
}

/** Applique la commande et renvoie la phrase de confirmation à dire. */
export function applyCommand(command: VoiceCommand): string {
  const { speed } = getVoiceSettings();
  switch (command) {
    case 'slower':
      updateVoiceSettings({ speed: speed === 'fast' ? 'normal' : 'slow' });
      return 'D’accord, je parle plus lentement.';
    case 'faster':
      updateVoiceSettings({ speed: speed === 'slow' ? 'normal' : 'fast' });
      return 'D’accord, je parle plus vite.';
    case 'normal_speed':
      updateVoiceSettings({ speed: 'normal' });
      return 'D’accord, vitesse normale.';
    case 'discreet_on':
      updateVoiceSettings({ discreet: true });
      return 'Mode discret activé. Les messages sensibles attendront : une vibration vous préviendra. Touchez l’écran pour les écouter.';
    case 'discreet_off':
      updateVoiceSettings({ discreet: false });
      return 'Mode discret désactivé.';
    case 'play_held':
      return heldCount() > 0 && playHeld() ? '' : 'Aucun message en attente.';
  }
}
