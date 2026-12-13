/**
 * Pendant le trajet : répondre au gardien, et donner l'alerte en silence.
 *
 * Réponse au gardien (règle, aucun LLM) :
 * - toucher ou gros bouton → `passenger_answer` {question_id, choice_id} ;
 * - voix → déjà géré par src/voice/talk.ts (`user_request` avec `reply_to`).
 *   Le contrat ne porte pas le canal : le serveur distingue la voix (user_request) du reste (passenger_answer),
 *   pas le toucher du bouton. Choix de l'équipe : on ne touche pas au contrat.
 * Sans réponse : rien à faire ici, le superviseur de sûreté escalade au bout de `timeout_s`.
 *
 * Code de détresse : `distress`, jamais relayé par le serveur (ni au chauffeur, ni en écho). Côté téléphone :
 * une vibration très brève, et c'est tout. Pas de son, pas de sous-titre, pas de changement d'écran, et la
 * parole en cours n'est pas coupée.
 */

import * as haptics from '@/a11y/haptics';
import type { Choice, GuardianQuestion } from '@/protocol';
import { useRideStore } from '@/store/rideStore';
import { recentPassengerFix } from '@/voice/position';
import { sayText, silence } from '@/voice/speaker';
import { rideSocket } from '@/ws/client';

/**
 * L'écran de trajet est-il au premier plan ? Les consignes « une touche = oui » ne sont dites que là : sur un autre
 * écran, la touche ferait autre chose.
 */
let tripScreenShown = false;
export function setTripScreenShown(shown: boolean): void {
  tripScreenShown = shown;
}
export function isTripScreenShown(): boolean {
  return tripScreenShown;
}

/** Deux codes de détresse rapprochés n'en font qu'un (série de touches répétée par réflexe). */
const DISTRESS_DEBOUNCE_MS = 5000;
let lastDistressAt = 0;

export type YesNo = 'yes' | 'no';

/** Le choix « oui » / « non » d'une question : par identifiant (`ok`, `help`), sinon par position. */
export function choiceFor(q: GuardianQuestion, answer: YesNo): Choice | undefined {
  const wanted = answer === 'yes' ? 'ok' : 'help';
  return q.choices.find((c) => c.id === wanted) ?? q.choices[answer === 'yes' ? 0 : 1];
}

/** Envoie la réponse à la question ouverte. Retourne false si rien n'est parti. */
export function answerGuardian(answer: YesNo): boolean {
  const store = useRideStore.getState();
  const q = store.guardianQuestion;
  if (!q || Date.now() >= q.deadline_at) return false;
  const choice = choiceFor(q, answer);
  if (!choice) return false;
  const sent = rideSocket.send({ type: 'passenger_answer', question_id: q.question_id, choice_id: choice.id });
  if (!sent) {
    haptics.attention();
    sayText('Pas de connexion : votre réponse n’est pas partie. Répondez encore.', { priority: 'urgent', quiet: true });
    return false;
  }
  store.clearGuardianQuestion(q.question_id);
  haptics.confirmation();
  // Confirmation à voix basse, neutre : « non » ne crie pas « j'ai besoin d'aide » à côté du chauffeur.
  const done = answer === 'yes' ? 'Réponse envoyée : oui.' : 'Réponse envoyée : non.';
  store.setCaption(done, false);
  silence();
  sayText(done, { quiet: true });
  return true;
}

/** Code de détresse. Muet par construction : aucune parole, aucun sous-titre, une seule vibration brève. */
export function sendDistress(): void {
  const now = Date.now();
  if (now - lastDistressAt < DISTRESS_DEBOUNCE_MS) {
    haptics.silencieux();
    return;
  }
  const fix = recentPassengerFix();
  const sent = rideSocket.send({ type: 'distress', ...(fix ?? {}) });
  if (sent) lastDistressAt = now;
  // Même tic si l'envoi a échoué ? Non : sans connexion, deux tics, pour qu'elle sache recommencer.
  haptics.silencieux();
  if (!sent) setTimeout(haptics.silencieux, 250);
}

/** Consignes dites après la question, pendant le trajet (écran de trajet : un toucher = oui). */
export function tripAnswerHelp(q: GuardianQuestion): string {
  return (
    'Touchez une fois l’écran pour oui, deux fois pour non, ou répondez à voix haute. ' +
    `Sans réponse dans ${q.timeout_s} secondes, je préviens de l’aide.`
  );
}
