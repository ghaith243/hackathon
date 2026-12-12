/**
 * Accueil passager : demande de course à la voix (D-02 + D-03). Utilisable sans regarder l'écran.
 *
 * Parler :
 * - sans lecteur d'écran : on MAINTIENT le gros bouton pendant qu'on parle, on relâche pour envoyer ;
 * - avec TalkBack / VoiceOver, « maintenir » est un geste difficile (double-tap prolongé) : un double-tap démarre,
 *   un second double-tap envoie ; arrêt automatique au bout de 15 s.
 * Le mode est choisi au moment de l'appui, selon que le lecteur d'écran est actif.
 *
 * Rien n'est commandé ici : la demande part au concierge, et sa proposition ouvre l'écran de confirmation,
 * où seul le « Oui, je commande » du passager envoie l'accord (ride_confirm).
 * Jamais de silence : chaque étape vibre ou parle ; l'attente a son son et un délai max (src/voice/request.ts).
 */

import { router } from 'expo-router';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Pressable, ScrollView, StyleSheet, Text, TextInput, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import { announce, isScreenReaderOn } from '@/a11y/announce';
import * as haptics from '@/a11y/haptics';
import { FAVORITES, type Favorite } from '@/favorites';
import { RIDE_STATE_LABELS } from '@/labels';
import { useRideStore } from '@/store/rideStore';
import { colors, fontSize, MIC_SIZE, MIN_TOUCH, spacing } from '@/theme';
import { type RecordingResult, useVoiceRecorder } from '@/voice/recorder';
import { useConciergeRequest } from '@/voice/request';

const WELCOME =
  'Bonjour. Espace passager. Le bouton pour parler est au centre de l’écran. ' +
  'Vos destinations favorites sont en dessous.';
/** Laisse TalkBack / VoiceOver lire le titre de l'écran avant l'accueil (valeur à ajuster sur téléphone). */
const WELCOME_DELAY_MS = 700;

type MicPhase = 'idle' | 'starting' | 'recording' | 'finishing';

const RESULT_MESSAGES: Record<Exclude<RecordingResult['kind'], 'ok'>, string> = {
  too_short: 'C’était trop court. Maintenez le bouton pendant que vous parlez, puis relâchez.',
  silent: 'Je n’ai rien entendu. Rapprochez le téléphone de votre bouche et recommencez.',
  error: 'L’enregistrement n’a pas marché. Recommencez, ou écrivez votre demande.',
};

export default function PassengerHomeScreen() {
  const rideState = useRideStore((s) => s.rideState);
  const configProblem = useRideStore((s) => s.configProblem);
  const proposal = useRideStore((s) => s.proposal);
  const lastAnnouncedState = useRef<string | null>(null);
  const openedProposal = useRef<string | null>(null);

  const [phase, setPhase] = useState<MicPhase>('idle');
  const phaseRef = useRef<MicPhase>('idle');
  const releaseRequested = useRef(false);
  const toggleMode = useRef(false);
  const setMicPhase = (next: MicPhase) => {
    phaseRef.current = next;
    setPhase(next);
  };

  const [writing, setWriting] = useState(false);
  const [draft, setDraft] = useState('');

  const request = useConciergeRequest();
  const finishRef = useRef<() => void>(() => {});
  const voice = useVoiceRecorder({
    onAutoStop: () => {
      announce('Durée maximale atteinte.');
      finishRef.current();
    },
  });

  const finishRecording = useCallback(async () => {
    if (phaseRef.current !== 'recording') return;
    setMicPhase('finishing');
    const result = await voice.stop();
    setMicPhase('idle');
    if (result.kind === 'ok') {
      haptics.confirmation();
      request.sendVoice(result.audio_b64, result.audio_format);
    } else {
      haptics.attention();
      announce(
        result.kind === 'too_short' && toggleMode.current
          ? 'C’était trop court. Touchez deux fois pour parler, puis encore deux fois pour envoyer.'
          : RESULT_MESSAGES[result.kind],
        { interrupt: true },
      );
    }
  }, [voice, request]);
  useEffect(() => {
    finishRef.current = () => void finishRecording();
  }, [finishRecording]);

  // Message d'accueil à l'ouverture.
  useEffect(() => {
    const timer = setTimeout(() => announce(WELCOME), WELCOME_DELAY_MS);
    return () => clearTimeout(timer);
  }, []);

  // Écran quitté pendant un enregistrement : on abandonne sans rien envoyer.
  useEffect(() => () => void voice.cancel(), [voice]);

  // Chaque changement d'état de la course est annoncé (sauf le premier, pour ne pas couvrir l'accueil).
  useEffect(() => {
    if (!rideState) return;
    if (lastAnnouncedState.current !== null && lastAnnouncedState.current !== rideState) {
      haptics.attention();
      announce(`Course : ${RIDE_STATE_LABELS[rideState]}.`, { interrupt: true });
    }
    lastAnnouncedState.current = rideState;
  }, [rideState]);

  // Une proposition arrive : on ouvre la confirmation, une seule fois par proposition.
  useEffect(() => {
    if (!proposal || openedProposal.current === proposal.proposal_id) return;
    openedProposal.current = proposal.proposal_id;
    router.push('/passager/confirmation');
  }, [proposal]);

  const beginRecording = async () => {
    if (phaseRef.current !== 'idle') return;
    setMicPhase('starting');
    releaseRequested.current = false;
    request.stopWaiting(); // une nouvelle demande remplace la précédente
    if (!(await voice.ensurePermission())) {
      setMicPhase('idle');
      return;
    }
    haptics.tap();
    if (!(await voice.start())) {
      setMicPhase('idle');
      haptics.attention();
      announce(RESULT_MESSAGES.error, { interrupt: true });
      return;
    }
    setMicPhase('recording');
    if (releaseRequested.current) void finishRecording(); // relâché pendant le démarrage
  };

  // Sans lecteur d'écran : maintenir pour parler.
  const onPressIn = () => {
    toggleMode.current = isScreenReaderOn();
    if (!toggleMode.current) void beginRecording();
  };
  const onPressOut = () => {
    if (toggleMode.current) return;
    if (phaseRef.current === 'starting') releaseRequested.current = true;
    else void finishRecording();
  };
  // Avec lecteur d'écran : double-tap pour démarrer, double-tap pour envoyer.
  const onPress = () => {
    if (!toggleMode.current) return;
    if (phaseRef.current === 'idle') void beginRecording();
    else if (phaseRef.current === 'recording') void finishRecording();
  };

  const onFavorite = (favorite: Favorite) => {
    haptics.tap();
    request.sendText(`Je veux aller à ${favorite.name}, ${favorite.detail}`);
  };

  const onToggleWriting = () => {
    haptics.tap();
    const next = !writing;
    setWriting(next);
    announce(next ? 'Zone de saisie ouverte, sous ce bouton.' : 'Zone de saisie fermée.', { interrupt: true });
  };

  const onSendText = () => {
    const text = draft.trim();
    if (!text) {
      haptics.attention();
      announce('Écrivez d’abord votre demande.', { interrupt: true });
      return;
    }
    haptics.tap();
    if (request.sendText(text)) {
      setDraft('');
      setWriting(false);
    }
  };

  const stateLabel = rideState ? RIDE_STATE_LABELS[rideState] : 'En attente du serveur';
  const recording = phase === 'recording';
  const busy = phase === 'starting' || phase === 'finishing';
  const micText = recording ? 'Je vous\nécoute' : request.waiting ? 'Je\nréfléchis' : 'Appuyez\net parlez';
  const micLabel = recording ? 'Arrêter et envoyer' : 'Appuyez et parlez';
  const micHint = recording
    ? 'Relâchez, ou touchez deux fois avec le lecteur d’écran, pour envoyer votre demande.'
    : 'Maintenez appuyé pendant que vous parlez, puis relâchez. Avec le lecteur d’écran : ' +
      'touchez deux fois pour parler, puis encore deux fois pour envoyer.';

  return (
    <SafeAreaView edges={['bottom', 'left', 'right']} style={styles.screen}>
      <ScrollView contentContainerStyle={styles.content} keyboardShouldPersistTaps="handled">
        <View>
          <Text accessibilityRole="header" style={styles.title}>
            Où allez-vous ?
          </Text>
          <Text accessibilityLabel={`État de la course : ${stateLabel}`} style={styles.status}>
            {stateLabel}
          </Text>
          {configProblem && (
            <Text accessibilityRole="alert" style={styles.problem}>
              {configProblem}
            </Text>
          )}
        </View>

        <View style={styles.micZone}>
          <Pressable
            accessibilityRole="button"
            accessibilityLabel={micLabel}
            accessibilityHint={micHint}
            accessibilityState={{ busy: busy || request.waiting }}
            onPressIn={onPressIn}
            onPressOut={onPressOut}
            onPress={onPress}
            style={({ pressed }) => [
              styles.mic,
              (pressed || recording) && styles.micPressed,
              recording && styles.micRecording,
            ]}>
            <Text style={styles.micText}>{micText}</Text>
          </Pressable>
        </View>

        <View style={styles.block}>
          <Pressable
            accessibilityRole="button"
            accessibilityLabel={writing ? 'Fermer la saisie' : 'Écrire ma demande'}
            accessibilityHint="Pour taper votre destination si la voix ne fonctionne pas."
            accessibilityState={{ expanded: writing }}
            onPress={onToggleWriting}
            style={({ pressed }) => [styles.secondary, pressed && styles.secondaryPressed]}>
            <Text style={styles.secondaryText}>{writing ? 'Fermer la saisie' : 'Écrire ma demande'}</Text>
          </Pressable>
          {writing && (
            <>
              <TextInput
                accessibilityLabel="Votre demande"
                accessibilityHint="Par exemple : je veux aller à la gare de Tunis."
                autoFocus
                value={draft}
                onChangeText={setDraft}
                onSubmitEditing={onSendText}
                returnKeyType="send"
                placeholder="Ex. : je veux aller à la gare"
                placeholderTextColor={colors.textSecondary}
                style={styles.input}
              />
              <Pressable
                accessibilityRole="button"
                accessibilityLabel="Envoyer ma demande"
                onPress={onSendText}
                style={({ pressed }) => [styles.primary, pressed && styles.primaryPressed]}>
                <Text style={styles.primaryText}>Envoyer</Text>
              </Pressable>
            </>
          )}
        </View>

        <View style={styles.block}>
          <Text accessibilityRole="header" style={styles.sectionTitle}>
            Destinations favorites
          </Text>
          {FAVORITES.map((favorite) => (
            <Pressable
              key={favorite.id}
              accessibilityRole="button"
              accessibilityLabel={`${favorite.name}, ${favorite.detail}`}
              accessibilityHint={`Demande une course vers ${favorite.name}. Vous confirmerez avant toute commande.`}
              onPress={() => onFavorite(favorite)}
              style={({ pressed }) => [styles.favorite, pressed && styles.secondaryPressed]}>
              <Text style={styles.favoriteName}>{favorite.name}</Text>
              <Text style={styles.favoriteDetail}>{favorite.detail}</Text>
            </Pressable>
          ))}
        </View>

        <Text style={styles.footer}>Dites « annuler » à tout moment</Text>
      </ScrollView>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.background },
  content: { flexGrow: 1, padding: spacing.lg, gap: spacing.lg },
  title: { fontSize: fontSize.title, fontWeight: '800', color: colors.text },
  status: { fontSize: fontSize.small, color: colors.textSecondary, marginTop: spacing.xs },
  problem: { fontSize: fontSize.small, fontWeight: '700', color: colors.danger, marginTop: spacing.sm },

  micZone: { flexGrow: 1, alignItems: 'center', justifyContent: 'center', paddingVertical: spacing.md },
  mic: {
    width: MIC_SIZE,
    height: MIC_SIZE,
    borderRadius: MIC_SIZE / 2,
    backgroundColor: colors.accent,
    alignItems: 'center',
    justifyContent: 'center',
    borderWidth: 6,
    borderColor: colors.text,
  },
  micPressed: { backgroundColor: colors.accentPressed, transform: [{ scale: 0.97 }] },
  micRecording: { borderColor: colors.danger, borderWidth: 10 },
  micText: { fontSize: fontSize.large, fontWeight: '800', color: colors.onAccent, textAlign: 'center' },

  block: { gap: spacing.md },
  sectionTitle: { fontSize: fontSize.body, fontWeight: '700', color: colors.text },
  secondary: {
    minHeight: MIN_TOUCH,
    borderRadius: 16,
    borderWidth: 2,
    borderColor: colors.accent,
    backgroundColor: colors.surface,
    paddingHorizontal: spacing.lg,
    justifyContent: 'center',
  },
  secondaryPressed: { backgroundColor: colors.surfacePressed },
  secondaryText: { fontSize: fontSize.body, fontWeight: '700', color: colors.accent, textAlign: 'center' },
  input: {
    minHeight: MIN_TOUCH,
    borderRadius: 16,
    borderWidth: 2,
    borderColor: colors.border,
    backgroundColor: colors.surface,
    color: colors.text,
    fontSize: fontSize.body,
    paddingHorizontal: spacing.lg,
  },
  primary: {
    minHeight: MIN_TOUCH,
    borderRadius: 16,
    backgroundColor: colors.accent,
    justifyContent: 'center',
  },
  primaryPressed: { backgroundColor: colors.accentPressed },
  primaryText: { fontSize: fontSize.large, fontWeight: '800', color: colors.onAccent, textAlign: 'center' },

  favorite: {
    minHeight: MIN_TOUCH + 8,
    borderRadius: 16,
    borderWidth: 2,
    borderColor: colors.accent,
    backgroundColor: colors.surface,
    paddingHorizontal: spacing.lg,
    paddingVertical: spacing.md,
    justifyContent: 'center',
  },
  favoriteName: { fontSize: fontSize.large, fontWeight: '800', color: colors.accent },
  favoriteDetail: { fontSize: fontSize.small, color: colors.text },

  footer: { fontSize: fontSize.body, color: colors.textSecondary, textAlign: 'center', paddingVertical: spacing.sm },
});
