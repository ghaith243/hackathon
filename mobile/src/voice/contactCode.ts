/**
 * Lier son proche de confiance (ajout A-14), pensé pour une personne qui ne voit pas :
 * - le code (6 chiffres) sert UNE SEULE FOIS, à lier le proche : ensuite il suit tous les trajets tout seul ;
 * - il est LU à voix haute, chiffre par chiffre, par groupes de trois, et peut être répété ;
 * - il peut être ENVOYÉ par le partage du système (SMS, WhatsApp…), accessible avec VoiceOver / TalkBack ;
 * - quand le proche est lié, le serveur le dit (`spoken` contact_paired, lu par src/voice/serverVoice.ts) ;
 * - retirer ses proches se fait en deux temps (demande puis confirmation, voix ou action du lecteur d'écran) : un
 *   mot mal compris ne doit pas couper silencieusement la surveillance.
 */

import { Share } from 'react-native';

import { say } from '@/voice/answers';
import { useRideStore } from '@/store/rideStore';
import { rideSocket } from '@/ws/client';

const DIGITS = ['zéro', 'un', 'deux', 'trois', 'quatre', 'cinq', 'six', 'sept', 'huit', 'neuf'];

/** « 482913 » → « quatre, huit, deux. Neuf, un, trois. » : les points font une vraie pause entre les groupes. */
export function codeToSpeech(code: string): string {
  const words = code.split('').map((d) => DIGITS[Number(d)] ?? d);
  return `${words.slice(0, 3).join(', ')}. ${words.slice(3).join(', ')}.`;
}

/** « 482913 » → « 482 913 » (affichage et SMS : deux groupes faciles à recopier). */
export function codeToDisplay(code: string): string {
  return `${code.slice(0, 3)} ${code.slice(3)}`;
}

function minutesLeft(expiresAt: number): number {
  return Math.max(1, Math.round((expiresAt - Date.now()) / 60_000));
}

/** Demande le code au serveur. `renew` : un nouveau code remplace l'ancien. Retourne false si hors connexion. */
export function requestContactCode(renew = false): boolean {
  const sent = rideSocket.send({ type: 'contact_code_request', renew });
  if (!sent) say('Pas de connexion au serveur : le code n’a pas pu être demandé. Réessayez dans un instant.');
  return sent;
}

/** Dit le code reçu (une seule fois par réception, appelée par ws/sync.ts). */
export function onContactCode(code: string, expiresInS: number): void {
  const minutes = Math.max(1, Math.round(expiresInS / 60));
  say(
    `Code pour votre proche : ${codeToSpeech(code)} Il est valable ${minutes} minutes. ` +
      'Il sert une seule fois, pour lier votre proche : ensuite il vous suivra tout seul. ' +
      'Dites-le-lui. Touchez une fois pour le réentendre, deux fois pour l’envoyer par message.',
    true,
    'normal',
    true, // sensible : jamais dit en public en mode discret
  );
}

/** Relit le code encore valable (bouton « Répéter »). */
export function repeatContactCode(): void {
  const current = useRideStore.getState().contactCode;
  if (!current || current.expiresAt <= Date.now()) {
    requestContactCode(false);
    return;
  }
  say(`${codeToSpeech(current.code)} Valable encore ${minutesLeft(current.expiresAt)} minutes.`, true, 'normal', true);
}

/** Ouvre le partage du système avec un message prêt. Retourne false si le téléphone ne peut pas partager. */
export async function shareContactCode(): Promise<boolean> {
  const current = useRideStore.getState().contactCode;
  if (!current || current.expiresAt <= Date.now()) {
    say('Le code a expiré. Je vous en donne un nouveau.');
    requestContactCode(true);
    return false;
  }
  try {
    await Share.share({
      message:
        `Rafik, suivi de mon trajet : mon code est ${codeToDisplay(current.code)}. ` +
        `Ouvrez Rafik, choisissez « Proche » et entrez ce code (valable ${minutesLeft(current.expiresAt)} minutes). ` +
        'Une seule fois : ensuite vous serez connecté automatiquement à mes trajets.',
    });
    return true;
  } catch {
    say('Le partage n’est pas disponible sur ce téléphone. Dites le code à votre proche.');
    return false;
  }
}

// --------------------------------------------------------------------------- retirer ses proches

const REVOKE_CONFIRM_MS = 20_000;
let revokeAskedAt = 0;

/** Une demande de retrait attend-elle encore sa confirmation ? */
export function revokePending(): boolean {
  return Date.now() - revokeAskedAt < REVOKE_CONFIRM_MS;
}

/** Premier temps : on demande confirmation (aucun retrait tant que la personne n'a pas dit oui). */
export function askRevokeContact(): string {
  revokeAskedAt = Date.now();
  return 'Voulez-vous retirer votre proche de confiance ? Il ne suivra plus vos trajets. Maintenez l’écran et dites oui, ou dites non.';
}

export function cancelRevokeContact(): string {
  revokeAskedAt = 0;
  return 'D’accord, je ne retire personne.';
}

/** Second temps : le retrait est envoyé ; la confirmation vocale vient du serveur (`spoken` contact_revoked). */
export function confirmRevokeContact(): string {
  revokeAskedAt = 0;
  const sent = rideSocket.send({ type: 'contact_revoke' });
  return sent ? '' : 'Pas de connexion au serveur : votre proche n’a pas été retiré. Réessayez dans un instant.';
}
