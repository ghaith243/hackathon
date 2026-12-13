/**
 * Enregistrement de la demande vocale du passager (D-03), avec expo-audio (inclus dans Expo Go).
 *
 * Usage dans un écran :
 *   const voice = useVoiceRecorder({ onAutoStop: finish });
 *   if (await voice.ensurePermission()) await voice.start();
 *   const result = await voice.stop();   // { kind: 'ok', uri, audio_format } | too_short | silent | error
 *
 * Choix :
 * - m4a (AAC) mono 44,1 kHz 64 kb/s : ~8 Ko par seconde, donc 15 s ≈ 120 Ko. Le fichier est envoyé tel quel à la
 *   route de transcription de C (src/voice/upload.ts). Mono suffit pour la voix et divise la taille par deux.
 * - Durée max 15 s : au-delà, arrêt automatique (une demande de course tient en une phrase).
 * - Trop court (< 0,8 s) ou trop silencieux (niveau max < -45 dB) : on n'envoie rien, l'écran l'annonce.
 *   Le seuil de -45 dB est une valeur de départ, à ajuster sur téléphone ; si le téléphone ne fournit pas de niveau
 *   (metering absent, par ex. sur le web), seul le contrôle de durée s'applique.
 * - Après l'enregistrement, on remet le mode audio en lecture : sur iPhone, tant que l'enregistrement est autorisé,
 *   le son sort par l'écouteur et non par le haut-parleur (les annonces deviendraient presque inaudibles).
 */

import {
  getRecordingPermissionsAsync,
  type RecordingOptions,
  RecordingPresets,
  requestRecordingPermissionsAsync,
  setAudioModeAsync,
  useAudioRecorder,
} from 'expo-audio';
import { useCallback, useEffect, useMemo, useRef } from 'react';
import { Platform } from 'react-native';

import { announce, stopSpeaking } from '@/a11y/announce';
import type { AudioFormat } from '@/protocol';
import { resetMicLevel, setMicLevelDb } from '@/voice/level';

export const MAX_RECORDING_MS = 15_000;
export const MIN_RECORDING_MS = 800;
const SILENCE_DB = -45;
const POLL_MS = 100;
/** Laisse l'explication du micro se terminer avant la fenêtre système (valeur à ajuster sur téléphone). */
const PERMISSION_EXPLAIN_MS = 4500;

const VOICE_OPTIONS: RecordingOptions = {
  ...RecordingPresets.HIGH_QUALITY,
  numberOfChannels: 1,
  bitRate: 64_000,
  isMeteringEnabled: true,
};

export type RecordingResult =
  | { kind: 'ok'; uri: string; audio_format: AudioFormat; duration_ms: number }
  | { kind: 'too_short' }
  | { kind: 'silent' }
  | { kind: 'error'; message: string };

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

export function useVoiceRecorder(options: { onAutoStop?: () => void } = {}) {
  const recorder = useAudioRecorder(VOICE_OPTIONS);
  const poll = useRef<ReturnType<typeof setInterval> | null>(null);
  const startedAt = useRef(0);
  const peakDb = useRef<number | null>(null);
  const recording = useRef(false);
  const onAutoStop = useRef(options.onAutoStop);
  useEffect(() => {
    onAutoStop.current = options.onAutoStop;
  });

  const stopPolling = () => {
    if (poll.current) clearInterval(poll.current);
    poll.current = null;
    resetMicLevel();
  };

  useEffect(() => stopPolling, []);

  /** Vérifie la permission du micro ; la première fois, explique à voix haute avant la fenêtre du système. */
  const ensurePermission = useCallback(async (): Promise<boolean> => {
    const current = await getRecordingPermissionsAsync();
    if (current.granted) return true;
    if (!current.canAskAgain) {
      announce(
        'Le micro est refusé pour Rafik. Autorisez le micro dans les réglages du téléphone : ' +
          'Rafik se commande à la voix.',
        { interrupt: true },
      );
      return false;
    }
    announce(
      'Pour vous entendre, Rafik a besoin du micro. Une fenêtre va s’ouvrir : choisissez « Autoriser ».',
      { interrupt: true },
    );
    await sleep(PERMISSION_EXPLAIN_MS);
    const answer = await requestRecordingPermissionsAsync();
    if (answer.granted) {
      announce('Merci. Maintenez l’écran et parlez.', { interrupt: true });
      return false; // l'appui en cours a servi à donner la permission : le prochain enregistre
    }
    announce('Sans le micro, Rafik ne peut pas vous entendre. Autorisez-le dans les réglages du téléphone.', { interrupt: true });
    return false;
  }, []);

  /** Démarre l'enregistrement. La synthèse vocale est coupée pour ne pas s'enregistrer elle-même. */
  const start = useCallback(async (): Promise<boolean> => {
    if (recording.current) return true;
    try {
      stopSpeaking();
      await setAudioModeAsync({ allowsRecording: true, playsInSilentMode: true });
      await recorder.prepareToRecordAsync();
      recorder.record();
      recording.current = true;
      startedAt.current = Date.now();
      peakDb.current = null;
      poll.current = setInterval(() => {
        const status = recorder.getStatus();
        if (typeof status.metering === 'number') {
          peakDb.current = Math.max(peakDb.current ?? -160, status.metering);
        }
        setMicLevelDb(status.metering); // la vague de voix à l'écran
        if (Date.now() - startedAt.current >= MAX_RECORDING_MS) {
          stopPolling();
          onAutoStop.current?.();
        }
      }, POLL_MS);
      return true;
    } catch (e) {
      console.warn('[voice] démarrage impossible', e);
      recording.current = false;
      await setAudioModeAsync({ allowsRecording: false }).catch(() => {});
      return false;
    }
  }, [recorder]);

  /** Arrête et prépare l'envoi : trop court ou silencieux → rien n'est envoyé. */
  const stop = useCallback(async (): Promise<RecordingResult> => {
    stopPolling();
    if (!recording.current) return { kind: 'too_short' };
    recording.current = false;
    const duration = Date.now() - startedAt.current;
    try {
      await recorder.stop();
    } catch (e) {
      console.warn('[voice] arrêt impossible', e);
    }
    await setAudioModeAsync({ allowsRecording: false }).catch(() => {});

    if (duration < MIN_RECORDING_MS) return { kind: 'too_short' };
    if (peakDb.current !== null && peakDb.current < SILENCE_DB) return { kind: 'silent' };
    const uri = recorder.uri;
    if (!uri) return { kind: 'error', message: 'aucun fichier enregistré' };
    return {
      kind: 'ok',
      uri,
      // Sur le web, le navigateur enregistre en webm (prévu par le contrat).
      audio_format: Platform.OS === 'web' ? 'webm' : 'm4a',
      duration_ms: duration,
    };
  }, [recorder]);

  /** Abandonne un enregistrement sans rien envoyer (écran quitté, annulation). */
  const cancel = useCallback(async () => {
    stopPolling();
    if (!recording.current) return;
    recording.current = false;
    await recorder.stop().catch(() => {});
    await setAudioModeAsync({ allowsRecording: false }).catch(() => {});
  }, [recorder]);

  // Objet stable : un écran peut le mettre dans les dépendances d'un effet sans le relancer à chaque rendu.
  return useMemo(() => ({ ensurePermission, start, stop, cancel }), [ensurePermission, start, stop, cancel]);
}
