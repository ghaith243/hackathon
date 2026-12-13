/**
 * Tout ce que le serveur dit au passager devient de la VOIX (et un sous-titre) : jamais de silence.
 *
 * Branché une seule fois (ws/sync.ts), indépendamment de l'écran ouvert :
 * - `ride_proposal`     → lue à voix haute, avec la question « oui ou non » ;
 * - `spoken`            → phrase de B (dernier mètre, panne…) lue telle quelle ; `lm_passenger_…` met aussi à jour
 *                         le guidage (code sonore et repère DU SERVEUR, le même que celui du chauffeur) ;
 * - `agent_trace` say   → phrase du concierge (« C'est confirmé… », « Pouvez-vous préciser ? ») ;
 * - `guardian_question` → question lue avec ses choix, et comment répondre ; au trajet : à voix basse, après une
 *                         vibration, avec le délai avant l'escalade ;
 * - `device_cue`        → sonnerie forte (`ring` : le chauffeur cherche le passager à l'oreille) ou vibrations.
 *
 * Toute la parole passe par src/voice/speaker.ts : enregistrement darija du `phrase_id` (morceaux fixes) et
 * synthèse des parties variables ; sinon `text` en français (contrat : « jamais de silence »).
 * Priorités : question de sûreté = urgente ; distance = info ; le reste attend son tour.
 * Sensible (retenu en mode discret) : tout ce qui contient le code sonore, et les questions de sûreté.
 */

import { type AudioPlayer, createAudioPlayer, setAudioModeAsync } from 'expo-audio';

import * as haptics from '@/a11y/haptics';
import type { AgentTrace, DeviceCue, GuardianQuestion, RideProposal, Spoken } from '@/protocol';
import { useRideStore } from '@/store/rideStore';
import { speakProposal } from '@/voice/answers';
import { matchPhrase } from '@/voice/phrases';
import { type SayOptions, say, sayText, silence } from '@/voice/speaker';
import { isTripScreenShown, tripAnswerHelp } from '@/voice/trip';

const RING_SOUND = require('../../assets/sounds/ring.wav');
const DEFAULT_RING_S = 10;

/** Le concierge envoie deux traces `say` : le texte seul (au passager), et « phrase_id : texte » (trace). */
const TRACE_WITH_ID = /^[A-Za-z0-9_-]{1,64} : /;

/** Réponses génériques du concierge à faire taire juste après une commande de réglage traitée localement. */
const GENERIC_REPLIES = new Set(['off_topic', 'reformulate']);
const SUPPRESS_MS = 6000;
let suppressUntil = 0;

/** « Parle plus lentement » est aussi parti au concierge (route de C) : sa réponse « hors sujet » est tue. */
export function suppressConciergeReply(): void {
  suppressUntil = Date.now() + SUPPRESS_MS;
}

/** Sous-titre (et fin de l'attente d'une réponse), puis parole. */
function speak(text: string, options: SayOptions, phraseId?: string, slots?: Record<string, string>): void {
  if (!text.trim()) return;
  useRideStore.getState().setCaption(text, true);
  if (phraseId && say(phraseId, slots ?? {}, options)) return;
  sayText(text, options);
}

export function onProposal(p: RideProposal): void {
  if (useRideStore.getState().answeredProposalIds.includes(p.proposal_id)) return; // renvoi après reconnexion
  haptics.attention();
  speakProposal(p);
}

export function onSpoken(m: Spoken): void {
  if (m.phrase_id.startsWith('lm_passenger_')) {
    useRideStore.getState().applyLastMeterGuide({
      phraseId: m.phrase_id,
      text: m.text,
      code: m.slots?.code ?? null,
      landmark: m.slots?.repere ?? null,
      at: Date.now(),
    });
  }
  speak(m.text, { sensitive: !!m.slots?.code }, m.phrase_id, m.slots);
}

export function onTrace(m: AgentTrace): void {
  if (m.agent !== 'concierge' || m.action !== 'say' || !m.result || TRACE_WITH_ID.test(m.result)) return;
  if (Date.now() < suppressUntil) {
    const generic = [...GENERIC_REPLIES].some((id) => sayTextIs(m.result ?? '', id));
    if (generic) return;
  }
  speak(m.result, {});
}

/**
 * La question puis les réponses possibles : « Répondez : « Oui, tout va bien » ou « Non, j'ai besoin d'aide ». »
 * Même forme que les modèles app_answer_2/3/4 du catalogue (backend/app/agents/phrases_app_data.py) : dit en darija.
 */
export function questionSpeech(q: GuardianQuestion): string {
  const choices = q.choices.map((c) => `« ${c.label} »`);
  if (choices.length === 0) return q.text;
  const listed = choices.length > 1 ? `${choices.slice(0, -1).join(', ')} ou ${choices[choices.length - 1]}` : choices[0];
  return `${q.text} Répondez : ${listed}.`;
}

export function onQuestion(q: GuardianQuestion): void {
  haptics.attention(); // la vibration PRÉCÈDE la lecture
  const store = useRideStore.getState();
  const safety = q.question_id.startsWith('q-');
  const markRead = () => useRideStore.getState().markGuardianQuestionRead(q.question_id);
  if (safety && isTripScreenShown()) {
    // Au trajet : à voix basse, jamais retenue (mode discret) — une question retenue laisserait l'escalade
    // partir sans que la passagère l'ait entendue. La question seule (enregistrement darija si F l'a faite),
    // puis les consignes ; les touches comptent une fois tout lu.
    store.setCaption(q.text, true);
    silence();
    sayText(q.text, { priority: 'urgent', quiet: true });
    sayText(tripAnswerHelp(q), { quiet: true, onDone: markRead });
    return;
  }
  speak(questionSpeech(q), safety ? { priority: 'urgent', sensitive: true, onDone: markRead } : { flush: true, onDone: markRead });
}

/** Le texte est-il la phrase `phraseId` du catalogue ? */
function sayTextIs(text: string, phraseId: string): boolean {
  return matchPhrase(text)?.phraseId === phraseId;
}

let ringPlayer: AudioPlayer | null = null;
let ringTimer: ReturnType<typeof setTimeout> | null = null;
let ringPulse: ReturnType<typeof setInterval> | null = null;

function stopRing(): void {
  if (ringTimer) clearTimeout(ringTimer);
  if (ringPulse) clearInterval(ringPulse);
  ringTimer = ringPulse = null;
  try {
    ringPlayer?.pause();
  } catch {
    // lecteur indisponible
  }
}

export function onDeviceCue(m: DeviceCue): void {
  if (m.pattern !== 'ring') {
    // Discret : la personne qui menace ne doit rien entendre (alerte partagée, aide en route).
    haptics.confirmation();
    setTimeout(haptics.confirmation, 600);
    return;
  }
  stopRing();
  const seconds = m.duration_s ?? DEFAULT_RING_S;
  void setAudioModeAsync({ playsInSilentMode: true }).catch(() => {});
  try {
    ringPlayer ??= createAudioPlayer(RING_SOUND);
    ringPlayer.loop = true;
    ringPlayer.volume = 1;
    void ringPlayer.seekTo(0);
    ringPlayer.play();
  } catch (e) {
    console.warn('[son] sonnerie impossible', e); // les vibrations ci-dessous restent
  }
  haptics.proximity('heavy');
  ringPulse = setInterval(() => haptics.proximity('heavy'), 1000);
  ringTimer = setTimeout(stopRing, seconds * 1000);
}
