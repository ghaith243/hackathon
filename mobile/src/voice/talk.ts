/**
 * Moteur de parole du passager : enregistrer, envoyer, attendre la réponse de Rafik. Commun à tous les écrans.
 *
 * Où va ce que dit le passager (décidé au moment de l'envoi, d'après l'état reçu du serveur) :
 * 1. Une proposition attend son « oui » → transcription avec `reply_to` = id de la proposition (le concierge ne
 *    l'efface donc pas), puis RÈGLE locale oui/non (src/voice/yesNo.ts) → `ride_confirm`. Dans le doute, on
 *    repose la question : rien n'est commandé.
 * 2. Une question est ouverte (sûreté `q-`, choix du lieu `cq-`, dernier mètre `lm-`) → `reply_to` = son id :
 *    le serveur comprend la réponse et répond lui-même.
 * 3. Sinon → nouvelle demande au concierge.
 * Dans tous les cas, la garde d'urgence de A lit le texte transcrit : « aide », dit à tout moment, déclenche
 * l'alerte silencieuse.
 *
 * Jamais de silence : « Je réfléchis », un son d'attente, puis un délai max annoncé.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import { announce } from '@/a11y/announce';
import * as haptics from '@/a11y/haptics';
import type { AudioFormat } from '@/protocol';
import { useRideStore } from '@/store/rideStore';
import { answerProposal, PROPOSAL_QUESTION, say } from '@/voice/answers';
import { type RecordingResult, useVoiceRecorder } from '@/voice/recorder';
import { startThinkingSound, stopThinkingSound } from '@/voice/thinkingSound';
import { suppressConciergeReply } from '@/voice/serverVoice';
import { pauseSpeaking, resumeSpeaking } from '@/voice/speaker';
import { uploadVoice } from '@/voice/upload';
import { applyCommand, classifyCommand } from '@/voice/voiceCommands';
import { classifyYesNo } from '@/voice/yesNo';
import { rideSocket } from '@/ws/client';

export const REPLY_TIMEOUT_MS = 25_000;
const SOUND_DELAY_MS = 1200;
const LANG_HINT = 'ar-TN';

export type TalkPhase = 'idle' | 'starting' | 'recording' | 'sending';

const RESULT_MESSAGES: Record<Exclude<RecordingResult['kind'], 'ok'>, string> = {
  too_short: 'C’était trop court. Maintenez l’écran pendant que vous parlez, puis relâchez.',
  silent: 'Je n’ai rien entendu. Rapprochez le téléphone de votre bouche et recommencez.',
  error: 'L’enregistrement n’a pas marché. Recommencez.',
};

/** À qui s'adresse la phrase, figé au moment où le passager commence à parler. */
type Target = { kind: 'proposal'; id: string } | { kind: 'question'; id: string } | { kind: 'request' };

function currentTarget(): Target {
  const s = useRideStore.getState();
  if (s.proposal && !s.answeredProposalIds.includes(s.proposal.proposal_id)) {
    return { kind: 'proposal', id: s.proposal.proposal_id };
  }
  const q = s.guardianQuestion;
  if (q && Date.now() < q.deadline_at) return { kind: 'question', id: q.question_id };
  return { kind: 'request' };
}

export function usePassengerTalk() {
  const [phase, setPhaseState] = useState<TalkPhase>('idle');
  const phaseRef = useRef<TalkPhase>('idle');
  const setPhase = (next: TalkPhase) => {
    phaseRef.current = next;
    setPhaseState(next);
  };
  const [waiting, setWaiting] = useState(false);
  const timers = useRef<ReturnType<typeof setTimeout>[]>([]);
  const releaseRequested = useRef(false);
  const target = useRef<Target>({ kind: 'request' });
  /** Échecs de la voix d'affilée : au deuxième, on rappelle le geste de secours. */
  const voiceFailures = useRef(0);

  const waitingRef = useRef(false);

  const stopWaiting = useCallback(() => {
    timers.current.forEach(clearTimeout);
    timers.current = [];
    stopThinkingSound();
    waitingRef.current = false;
    setWaiting(false);
  }, []);
  useEffect(() => stopWaiting, [stopWaiting]);

  // Rafik a répondu (phrase du serveur, proposition, question) ou le serveur a refusé : fin de l'attente.
  // Abonnement direct au store : la réponse arrive d'un système extérieur (la WebSocket).
  useEffect(
    () =>
      useRideStore.subscribe((s, prev) => {
        if (!waitingRef.current) return;
        if (s.lastError && s.lastError !== prev.lastError) {
          stopWaiting();
          haptics.attention();
          say('Votre demande n’a pas pu être traitée. Recommencez.');
          return;
        }
        const spoke = s.caption !== prev.caption && !!s.caption?.fromServer;
        const proposed = !!s.proposal && s.proposal.proposal_id !== prev.proposal?.proposal_id;
        const asked = !!s.guardianQuestion && s.guardianQuestion.question_id !== prev.guardianQuestion?.question_id;
        if (spoke || proposed || asked) stopWaiting();
      }),
    [stopWaiting],
  );

  const beginWaiting = useCallback(() => {
    waitingRef.current = true;
    setWaiting(true);
    announce('Je réfléchis.', { interrupt: true });
    timers.current.push(
      setTimeout(startThinkingSound, SOUND_DELAY_MS),
      setTimeout(() => {
        stopWaiting();
        haptics.attention();
        say('Je n’ai pas eu de réponse. Recommencez dans un instant.');
      }, REPLY_TIMEOUT_MS),
    );
  }, [stopWaiting]);

  const voiceFailed = useCallback((message: string) => {
    voiceFailures.current += 1;
    haptics.attention();
    const t = target.current;
    const fallback =
      t.kind === 'proposal' && voiceFailures.current >= 2
        ? ' Pour commander sans la voix, touchez deux fois l’écran.'
        : '';
    say(message + fallback);
  }, []);

  /**
   * Réglage de la voix demandé à la voix (« parle plus lentement », « mode discret ») : appliqué ici, par règle.
   * Retourne true si c'en était un.
   */
  const handleCommand = useCallback(
    (text: string): boolean => {
      const command = classifyCommand(text);
      if (!command) return false;
      stopWaiting();
      const reply = applyCommand(command);
      if (reply) say(reply);
      return true;
    },
    [stopWaiting],
  );

  /** Le texte compris (voix transcrite ou saisie de secours) d'une réponse à une proposition. */
  const answerFromText = useCallback((text: string) => {
    const verdict = classifyYesNo(text);
    if (verdict === 'unclear') {
      haptics.attention();
      say(text ? `J’ai compris : « ${text} ». ${PROPOSAL_QUESTION}` : `Je n’ai pas compris. ${PROPOSAL_QUESTION}`);
      return;
    }
    answerProposal(verdict === 'yes');
  }, []);

  const sendRecording = useCallback(
    async (uri: string, format: AudioFormat) => {
      const t = target.current;
      setPhase('sending');
      if (t.kind !== 'proposal') beginWaiting();
      else announce('Un instant.', { interrupt: true });
      const result = await uploadVoice({
        uri,
        format,
        replyTo: t.kind === 'request' ? null : t.id,
        courseId: useRideStore.getState().courseId,
      });
      setPhase('idle');
      if (!result.ok) {
        stopWaiting();
        voiceFailed(
          result.status === 503
            ? 'La reconnaissance de la voix n’est pas disponible sur le serveur.'
            : result.status === 0
              ? 'Pas de connexion au serveur : votre phrase n’est pas partie.'
              : 'Je n’ai pas pu comprendre cet enregistrement. Recommencez.',
        );
        return;
      }
      voiceFailures.current = 0;
      // La route de C a déjà transmis le texte au concierge, qui répondra « je peux vous aider à commander une
      // course » : on fait taire cette réponse-là, la commande de réglage est traitée ici.
      if (handleCommand(result.text)) {
        suppressConciergeReply();
        return;
      }
      // Une question ne reçoit qu'une réponse : la phrase suivante redevient une demande ordinaire.
      if (t.kind === 'question') useRideStore.getState().clearGuardianQuestion(t.id);
      if (t.kind === 'proposal') {
        answerFromText(result.text);
      } else if (!result.text) {
        stopWaiting();
        voiceFailed('Je n’ai pas compris. Recommencez.');
      }
      // Sinon : la réponse de Rafik arrive sur la WebSocket et termine l'attente.
    },
    [answerFromText, beginWaiting, handleCommand, stopWaiting, voiceFailed],
  );

  const finishRef = useRef<() => void>(() => {});
  const recorder = useVoiceRecorder({
    onAutoStop: () => {
      announce('Durée maximale atteinte.');
      finishRef.current();
    },
  });

  const finish = useCallback(async () => {
    if (phaseRef.current === 'starting') {
      releaseRequested.current = true; // relâché pendant le démarrage : on enverra dès qu'il a démarré
      return;
    }
    if (phaseRef.current !== 'recording') return;
    setPhase('sending');
    const result = await recorder.stop();
    resumeSpeaking();
    if (result.kind !== 'ok') {
      setPhase('idle');
      haptics.attention();
      say(RESULT_MESSAGES[result.kind]);
      return;
    }
    haptics.tap();
    await sendRecording(result.uri, result.audio_format);
  }, [recorder, sendRecording]);
  useEffect(() => {
    finishRef.current = () => void finish();
  }, [finish]);

  const start = useCallback(async () => {
    if (phaseRef.current !== 'idle') return;
    setPhase('starting');
    releaseRequested.current = false;
    target.current = currentTarget();
    stopWaiting(); // une nouvelle phrase remplace l'attente précédente
    if (!(await recorder.ensurePermission())) {
      setPhase('idle');
      return;
    }
    pauseSpeaking(); // Rafik se tait : le micro ne doit pas l'enregistrer
    if (!(await recorder.start())) {
      resumeSpeaking();
      setPhase('idle');
      haptics.attention();
      say(RESULT_MESSAGES.error);
      return;
    }
    haptics.tap();
    setPhase('recording');
    if (releaseRequested.current) void finish();
  }, [recorder, stopWaiting, finish]);

  /** Saisie de secours (démo) : même aiguillage que la voix, sans transcription. */
  const sendText = useCallback(
    (text: string): boolean => {
      if (handleCommand(text)) return true;
      const t = currentTarget();
      target.current = t;
      if (t.kind === 'proposal') {
        answerFromText(text);
        return true;
      }
      const sent = rideSocket.send({
        type: 'user_request',
        modality: 'text',
        text,
        lang_hint: LANG_HINT,
        ...(t.kind === 'question' ? { reply_to: t.id } : {}),
      });
      if (!sent) {
        haptics.attention();
        say('Pas de connexion au serveur : votre demande n’est pas partie.');
        return false;
      }
      if (t.kind === 'question') useRideStore.getState().clearGuardianQuestion(t.id);
      beginWaiting();
      return true;
    },
    [answerFromText, beginWaiting, handleCommand],
  );

  // Écran quitté pendant un enregistrement : on abandonne sans rien envoyer.
  useEffect(
    () => () => {
      void recorder.cancel();
      resumeSpeaking();
    },
    [recorder],
  );

  return useMemo(
    () => ({ phase, waiting, start, finish, sendText, stopWaiting }),
    [phase, waiting, start, finish, sendText, stopWaiting],
  );
}
