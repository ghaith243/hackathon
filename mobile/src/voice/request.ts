/**
 * Envoi d'une demande au concierge (voix ou texte) et attente de sa réponse (D-03).
 *
 * Jamais de silence pendant l'attente : « Je réfléchis », puis un petit son en boucle jusqu'à la réponse.
 * L'attente se termine quand :
 * - une proposition arrive (l'écran de confirmation s'ouvre ailleurs) ;
 * - le serveur renvoie une erreur ;
 * - rien n'arrive en REPLY_TIMEOUT_MS : on l'annonce et on propose de réessayer ou d'écrire.
 *
 * Le contrat n'a pas encore de message pour les phrases parlées du concierge (« reformulez », « service
 * indisponible ») : en attendant, c'est le délai max qui évite le silence. À brancher dès que A l'ajoute.
 */

import { useCallback, useEffect, useRef, useState } from 'react';

import { announce } from '@/a11y/announce';
import * as haptics from '@/a11y/haptics';
import type { AudioFormat } from '@/protocol';
import { useRideStore } from '@/store/rideStore';
import { startThinkingSound, stopThinkingSound } from '@/voice/thinkingSound';
import { rideSocket } from '@/ws/client';

export const REPLY_TIMEOUT_MS = 20_000;
/** Le son démarre après « Je réfléchis » pour ne pas le couvrir. */
const SOUND_DELAY_MS = 1200;
const LANG_HINT = 'ar-TN'; // darija, comme l'exemple de shared/protocol.md

export function useConciergeRequest() {
  const [waiting, setWaiting] = useState(false);
  const timers = useRef<ReturnType<typeof setTimeout>[]>([]);
  const proposalId = useRideStore((s) => s.proposal?.proposal_id ?? null);
  const lastError = useRideStore((s) => s.lastError);
  const errorAtSend = useRef<unknown>(null);
  const proposalAtSend = useRef<string | null>(null);

  const stopWaiting = useCallback(() => {
    timers.current.forEach(clearTimeout);
    timers.current = [];
    stopThinkingSound();
    setWaiting(false);
  }, []);

  useEffect(() => stopWaiting, [stopWaiting]);

  // Une NOUVELLE proposition est arrivée : fin de l'attente.
  useEffect(() => {
    if (waiting && proposalId && proposalId !== proposalAtSend.current) stopWaiting();
  }, [waiting, proposalId, stopWaiting]);

  // Le serveur a refusé la demande (message invalide, trop gros…) : fin de l'attente, on le dit.
  useEffect(() => {
    if (!waiting || !lastError || lastError === errorAtSend.current) return;
    stopWaiting();
    haptics.attention();
    announce('Votre demande n’a pas pu être traitée. Réessayez, ou écrivez votre demande.', {
      interrupt: true,
    });
  }, [waiting, lastError, stopWaiting]);

  const begin = useCallback(
    (sent: boolean): boolean => {
      if (!sent) {
        haptics.attention();
        announce('Pas de connexion au serveur : votre demande n’est pas partie. Réessayez dans un instant.', {
          interrupt: true,
        });
        return false;
      }
      errorAtSend.current = useRideStore.getState().lastError;
      proposalAtSend.current = useRideStore.getState().proposal?.proposal_id ?? null;
      setWaiting(true);
      announce('Je réfléchis.', { interrupt: true });
      timers.current.push(
        setTimeout(startThinkingSound, SOUND_DELAY_MS),
        setTimeout(() => {
          stopWaiting();
          haptics.attention();
          announce('Je n’ai pas eu de réponse. Réessayez, ou écrivez votre demande.', { interrupt: true });
        }, REPLY_TIMEOUT_MS),
      );
      return true;
    },
    [stopWaiting],
  );

  const sendVoice = useCallback(
    (audio_b64: string, audio_format: AudioFormat) =>
      begin(
        rideSocket.send({
          type: 'user_request',
          modality: 'voice',
          audio_b64,
          audio_format,
          lang_hint: LANG_HINT,
        }),
      ),
    [begin],
  );

  const sendText = useCallback(
    (text: string) =>
      begin(rideSocket.send({ type: 'user_request', modality: 'text', text, lang_hint: LANG_HINT })),
    [begin],
  );

  return { waiting, sendVoice, sendText, stopWaiting };
}
