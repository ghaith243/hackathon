/**
 * Réglages de la voix, demandés à la voix : RÈGLE locale, sans IA (comme le oui/non).
 *   « parle plus lentement », « bechwaya » → lent ; « plus vite », « fissa » → rapide ; « vitesse normale » ;
 *   « mode discret » / « désactive le mode discret » ; « écouter le message » (messages retenus) ;
 *   « donne un code à mon proche » → ouvre l'écran qui donne le code d'appariement (A-14) ;
 *   « retire mon proche » → demande confirmation, puis (sur « oui ») coupe le lien avec ses proches.
 * La phrase entière doit être courte (≤ 8 mots) : « je veux aller vite à la gare » reste une demande de course.
 */

import { router } from 'expo-router';

import {
  askRevokeContact,
  cancelRevokeContact,
  confirmRevokeContact,
  repeatContactCode,
  requestContactCode,
  revokePending,
  shareContactCode,
} from '@/voice/contactCode';
import { useRideStore } from '@/store/rideStore';
import { getVoiceSettings, updateVoiceSettings } from '@/voice/settings';
import { heldCount, playHeld } from '@/voice/speaker';
import { classifyYesNo } from '@/voice/yesNo';

export type VoiceCommand =
  | 'slower'
  | 'faster'
  | 'normal_speed'
  | 'discreet_on'
  | 'discreet_off'
  | 'play_held'
  | 'contact_code'
  | 'code_repeat'
  | 'code_new'
  | 'code_send'
  | 'revoke_ask'
  | 'revoke_yes'
  | 'revoke_no';

const RULES: [VoiceCommand, RegExp][] = [
  // L'ordre compte : « désactive le mode discret » avant « mode discret ».
  ['discreet_off', /\b(desactive|enleve|arrete|quitte|sans)\b.*\bdiscret\b|\bmode normal\b/],
  ['discreet_on', /\b(mode )?discret\b/],
  // « retire mon proche » : verbe de retrait + proche. Ne confond pas avec « donne un code à mon proche ».
  ['revoke_ask', /\b(retire|retirer|enleve|enlever|supprime|supprimer|efface|effacer|deconnecte|deconnecter)\b.*\b(proche|proches|famille|9a?rib)\b/],
  // Sur l'écran du code : « répète le code », « nouveau code », « envoie le code » (avant la règle plus large ci-dessous).
  ['code_new', /\bnouveau code\b|\bun autre code\b|\bchange(r)? (le )?code\b/],
  ['code_repeat', /\b(repete|repeter|relis|relire|redis)\b.*\bcode\b|\bcode\b.*\b(encore|repete)\b/],
  ['code_send', /\b(envoie|envoi|envoyer|partage|partager)\b.*\bcode\b|\bcode\b.*\b(envoie|envoyer|partage|partager)\b/],
  // « mon proche » / « ma famille » (ou 9arib en arabizi) avec un verbe d'ajout ou de partage.
  ['contact_code', /\b(proche|famille|9a?rib)\b.*\b(code|invit\w*|ajout\w*|ajoute\w*|donn\w*|envo\w*|partag\w*)\b|\b(code|invit\w*|ajoute\w*|donn\w*|envo\w*|partag\w*)\b.*\b(proche|famille|9a?rib)\b/],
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
  // Un retrait attend sa confirmation : « oui » / « non » ne sont des commandes que dans cette fenêtre de 20 s.
  if (revokePending()) {
    const verdict = classifyYesNo(text);
    if (verdict === 'yes') return 'revoke_yes';
    if (verdict === 'no') return 'revoke_no';
  }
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
    case 'code_new':
      requestContactCode(true); // le nouveau code est lu à voix haute à sa réception
      return '';
    case 'code_repeat':
      if (!useRideStore.getState().contactCode) router.push('/passager/proche');
      else repeatContactCode();
      return '';
    case 'code_send':
      if (!useRideStore.getState().contactCode) router.push('/passager/proche'); // pas encore de code : on l'ouvre et on le lit
      else void shareContactCode();
      return '';
    case 'revoke_ask':
      return askRevokeContact();
    case 'revoke_yes':
      return confirmRevokeContact();
    case 'revoke_no':
      return cancelRevokeContact();
    case 'contact_code':
      router.push('/passager/proche'); // l'écran demande le code au serveur et le lit à voix haute
      return '';
  }
}
