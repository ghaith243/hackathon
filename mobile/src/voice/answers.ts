/**
 * Réponses du passager, communes à la voix et aux gestes de secours.
 *
 * `answerProposal` est la SEULE fonction qui envoie `ride_confirm` : un oui parlé (règle de src/voice/yesNo.ts),
 * le geste de secours ou l'action du lecteur d'écran passent tous par elle. Le serveur (concierge de B) ne crée
 * la course qu'après ce message, s'il correspond à la proposition en attente et non expirée.
 */

import { announce } from '@/a11y/announce';
import * as haptics from '@/a11y/haptics';
import { minutesSpoken, priceSpoken } from '@/format';
import type { RideProposal } from '@/protocol';
import { useRideStore } from '@/store/rideStore';
import { matchPhrase } from '@/voice/phrases';
import { type Priority, sayText } from '@/voice/speaker';
import { rideSocket } from '@/ws/client';

export const ASSISTANCE_LABEL = 'Assistance activée';
export const PROPOSAL_QUESTION = 'Dites « oui » pour commander, ou « non ».';

let answering: string | null = null;

export function destinationOf(p: RideProposal): string {
  return p.dropoff.label?.trim() || 'la destination choisie';
}

/** Phrase lue à l'arrivée d'une proposition : celle du serveur (catalogue de B), sinon une phrase composée ici. */
export function spokenProposal(p: RideProposal): string {
  const server = p.spoken_text?.trim();
  const main =
    server ||
    `Course vers ${destinationOf(p)}, ${priceSpoken(p.price_millimes)}. ` +
      `Un chauffeur arrive dans ${minutesSpoken(p.eta_min)}.`;
  // « Assistance activée » doit précéder la question finale du serveur (« Confirmez-vous ? »), pas la suivre.
  const body = main.replace(/\s*Confirmez-vous\s*\?\s*$/i, '').replace(/[.\s]*$/, '');
  return `${body}. ${ASSISTANCE_LABEL}. Confirmez-vous ? ${PROPOSAL_QUESTION}`;
}

/**
 * Lit une proposition. La phrase du serveur part SEULE au haut-parleur, pour qu'il retrouve son modèle et joue
 * l'enregistrement darija ; l'ajout local (« Assistance activée », comment répondre) suit, en français.
 * Le sous-titre garde le texte complet.
 */
export function speakProposal(p: RideProposal, flush = true): void {
  useRideStore.getState().setCaption(spokenProposal(p), true);
  const server = p.spoken_text?.trim();
  if (server && matchPhrase(server)) {
    sayText(server, { flush });
    sayText(`${ASSISTANCE_LABEL}. ${PROPOSAL_QUESTION}`);
  } else {
    sayText(spokenProposal(p), { flush });
  }
}

/** Envoie le oui ou le non. Retourne false si la réponse n'est pas partie (déjà répondue, hors connexion). */
export function answerProposal(accepted: boolean): boolean {
  const store = useRideStore.getState();
  const proposal = store.proposal;
  if (!proposal || answering === proposal.proposal_id) return false; // un double oui n'envoie qu'une réponse
  answering = proposal.proposal_id;
  const sent = rideSocket.send({ type: 'ride_confirm', proposal_id: proposal.proposal_id, accepted });
  if (!sent) {
    answering = null;
    haptics.attention();
    announce('Pas de connexion au serveur : votre réponse n’est pas partie. Réessayez dans un instant.', {
      interrupt: true,
    });
    return false;
  }
  if (accepted) {
    store.setAcceptedPickup(proposal.pickup);
    store.setAcceptedDropoff(proposal.dropoff);
    haptics.confirmation();
    say('C’est noté, je commande.'); // court : l'état de la course suit vite
  } else {
    haptics.tap();
    say('D’accord, rien n’est commandé. Dites votre nouvelle destination.');
  }
  store.markProposalAnswered(proposal.proposal_id);
  return true;
}

/**
 * Dit une phrase locale et l'affiche en sous-titre.
 * Par défaut elle remplace ce qui attend (réponse à un geste) ; `priority: 'info'` pour une distance ;
 * `sensitive` (code sonore) : retenue en mode discret.
 */
export function say(text: string, interrupt = true, priority: Priority = 'normal', sensitive = false): void {
  useRideStore.getState().setCaption(text, false);
  sayText(text, { flush: interrupt, priority, sensitive });
}
