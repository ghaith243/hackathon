/**
 * Tout ce que le serveur dit au passager devient de la VOIX (et un sous-titre) : jamais de silence.
 *
 * Branché une seule fois (ws/sync.ts), indépendamment de l'écran ouvert :
 * - `ride_proposal`     → lue à voix haute, avec la question « oui ou non » ;
 * - `spoken`            → phrase de B (dernier mètre, panne…) lue telle quelle ; `lm_passenger_…` met aussi à jour
 *                         le guidage (code sonore et repère DU SERVEUR, le même que celui du chauffeur) ;
 * - `agent_trace` say   → phrase du concierge (« C'est confirmé… », « Pouvez-vous préciser ? ») ;
 * - `guardian_question` → question lue avec ses choix, et comment répondre à la voix ;
 * - `device_cue`        → sonnerie forte (`ring` : le chauffeur cherche le passager à l'oreille) ou vibrations.
 *
 * Les enregistrements darija par `phrase_id` ne sont pas encore livrés : on lit `text` par la synthèse vocale,
 * comme le prévoit le contrat.
 */

import { type AudioPlayer, createAudioPlayer, setAudioModeAsync } from 'expo-audio';

import { announce } from '@/a11y/announce';
import * as haptics from '@/a11y/haptics';
import type { AgentTrace, DeviceCue, GuardianQuestion, RideProposal, Spoken } from '@/protocol';
import { useRideStore } from '@/store/rideStore';
import { spokenProposal } from '@/voice/answers';

const RING_SOUND = require('../../assets/sounds/ring.wav');
const DEFAULT_RING_S = 10;

/** Le concierge envoie deux traces `say` : le texte seul (au passager), et « phrase_id : texte » (trace). */
const TRACE_WITH_ID = /^[A-Za-z0-9_-]{1,64} : /;

function speak(text: string, interrupt: boolean): void {
  if (!text.trim()) return;
  useRideStore.getState().setCaption(text, true);
  announce(text, { interrupt });
}

export function onProposal(p: RideProposal): void {
  if (useRideStore.getState().answeredProposalIds.includes(p.proposal_id)) return; // renvoi après reconnexion
  haptics.attention();
  speak(spokenProposal(p), true);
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
  speak(m.text, false);
}

export function onTrace(m: AgentTrace): void {
  if (m.agent !== 'concierge' || m.action !== 'say' || !m.result || TRACE_WITH_ID.test(m.result)) return;
  speak(m.result, false);
}

/** Les réponses possibles, dites à voix haute : « Répondez : Ça va, ou : J'ai besoin d'aide. » */
export function questionSpeech(q: GuardianQuestion): string {
  const choices = q.choices.map((c) => `« ${c.label} »`);
  const listed = choices.length > 1 ? `${choices.slice(0, -1).join(', ')} ou ${choices[choices.length - 1]}` : choices[0];
  return `${q.text} Maintenez l’écran et répondez : ${listed}.`;
}

export function onQuestion(q: GuardianQuestion): void {
  haptics.attention();
  speak(questionSpeech(q), true);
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
