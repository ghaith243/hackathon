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

import { router, useIsFocused } from 'expo-router';
import { useCallback, useEffect, useRef, useState } from 'react';
import { ScrollView, StyleSheet, TextInput, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import { announce, isScreenReaderOn } from '@/a11y/announce';
import * as haptics from '@/a11y/haptics';
import { PROXIMITY_START_M } from '@/a11y/proximity';
import { MicButton, type MicMode } from '@/components/MicButton';
import { AppText } from '@/components/ui/AppText';
import { BigButton } from '@/components/ui/BigButton';
import { Reveal } from '@/components/ui/Reveal';
import { FAVORITES, type Favorite } from '@/favorites';
import { RIDE_STATE_LABELS } from '@/labels';
import { distanceM } from '@/geo';
import { DEMO_PICKUP } from '@/pending-contract';
import { type RideStore, useRideStore, WAITING_FOR_CAR } from '@/store/rideStore';
import { colors, fonts, fontSize, MIN_TOUCH, radius, spacing } from '@/theme';
import { type RecordingResult, useVoiceRecorder } from '@/voice/recorder';
import { useConciergeRequest } from '@/voice/request';

const WELCOME =
  'Bonjour. Espace passager. Le bouton pour parler est au centre de l’écran. ' +
  'Vos destinations favorites sont en dessous.';
/** Laisse TalkBack / VoiceOver lire le titre de l'écran avant l'accueil (valeur à ajuster sur téléphone). */
const WELCOME_DELAY_MS = 700;

/**
 * Faut-il ouvrir le dernier mètre ? Oui si le chauffeur est arrivé, si le serveur a envoyé `last_meter`, ou si la
 * voiture est à moins de 50 m du point de prise en charge. Renvoie un booléen : l'accueil n'est redessiné que
 * quand la réponse change, pas à chaque position GPS.
 */
function lastMeterDue(s: RideStore): boolean {
  if (!s.rideState || !WAITING_FOR_CAR.has(s.rideState)) return false;
  if (s.rideState === 'driver_arrived' || s.lastMeter) return true;
  return !!s.vehicle && distanceM(s.vehicle, s.acceptedPickup ?? DEMO_PICKUP) <= PROXIMITY_START_M;
}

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
  const showLastMeter = useRideStore(lastMeterDue);
  // Un écran ouvert par-dessus (confirmation, dernier mètre) parle à sa place : pas de doublon d'annonce.
  const focused = useIsFocused();
  const lastMeterOpened = useRef(false);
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
    if (focused && lastAnnouncedState.current !== null && lastAnnouncedState.current !== rideState) {
      haptics.attention();
      announce(`Course : ${RIDE_STATE_LABELS[rideState]}.`, { interrupt: true });
    }
    lastAnnouncedState.current = rideState;
    // eslint-disable-next-line react-hooks/exhaustive-deps -- on réagit au changement d'état, pas au focus
  }, [rideState]);

  // Une proposition arrive : on ouvre la confirmation, une seule fois par proposition.
  useEffect(() => {
    if (!proposal || openedProposal.current === proposal.proposal_id) return;
    openedProposal.current = proposal.proposal_id;
    router.push('/passager/confirmation');
  }, [proposal]);

  // Dernier mètre : ouvert une fois par approche ; ré-armé quand la passagère n'attend plus sa voiture.
  useEffect(() => {
    if (!rideState || !WAITING_FOR_CAR.has(rideState)) lastMeterOpened.current = false;
    if (!showLastMeter || lastMeterOpened.current) return;
    lastMeterOpened.current = true;
    router.push('/passager/dernier-metre');
  }, [showLastMeter, rideState]);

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
    request.sendText(`Je veux aller à ${favorite.name}, ${favorite.detail}`);
  };

  const onToggleWriting = () => {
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
  const micMode: MicMode = recording ? 'listening' : request.waiting ? 'thinking' : 'idle';
  const micText = recording ? 'Je vous\nécoute' : request.waiting ? 'Je\nréfléchis' : 'Appuyez\net parlez';
  const micLabel = recording ? 'Arrêter et envoyer' : 'Appuyez et parlez';
  const micHint = recording
    ? 'Relâchez, ou touchez deux fois avec le lecteur d’écran, pour envoyer votre demande.'
    : 'Maintenez appuyé pendant que vous parlez, puis relâchez. Avec le lecteur d’écran : ' +
      'touchez deux fois pour parler, puis encore deux fois pour envoyer.';

  return (
    <SafeAreaView edges={['bottom', 'left', 'right']} style={styles.screen}>
      <ScrollView contentContainerStyle={styles.content} keyboardShouldPersistTaps="handled">
        <Reveal index={0}>
          <AppText variant="hero" accessibilityRole="header">
            Où allez-vous ?
          </AppText>
          <View style={styles.statusRow} accessible accessibilityLabel={`État de la course : ${stateLabel}`}>
            <View style={styles.statusDot} />
            <AppText variant="caption">{stateLabel}</AppText>
          </View>
          {configProblem && (
            <AppText accessibilityRole="alert" style={styles.problem}>
              {configProblem}
            </AppText>
          )}
        </Reveal>

        <Reveal index={1} style={styles.micZone}>
          <MicButton
            mode={micMode}
            text={micText}
            accessibilityLabel={micLabel}
            accessibilityHint={micHint}
            accessibilityState={{ busy: busy || request.waiting }}
            onPressIn={onPressIn}
            onPressOut={onPressOut}
            onPress={onPress}
          />
        </Reveal>

        <Reveal index={2} style={styles.block}>
          <BigButton
            label={writing ? 'Fermer la saisie' : 'Écrire ma demande'}
            accessibilityHint="Pour taper votre destination si la voix ne fonctionne pas."
            variant="quiet"
            onPress={onToggleWriting}
          />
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
              <BigButton label="Envoyer" accessibilityLabel="Envoyer ma demande" variant="primary" silentHaptic onPress={onSendText} />
            </>
          )}
        </Reveal>

        <Reveal index={3} style={styles.block}>
          <AppText variant="caption" accessibilityRole="header" style={styles.kicker}>
            DESTINATIONS FAVORITES
          </AppText>
          {FAVORITES.map((favorite) => (
            <BigButton
              key={favorite.id}
              label={favorite.name}
              detail={favorite.detail}
              accessibilityLabel={`${favorite.name}, ${favorite.detail}`}
              accessibilityHint={`Demande une course vers ${favorite.name}. Vous confirmerez avant toute commande.`}
              onPress={() => onFavorite(favorite)}
            />
          ))}
        </Reveal>

        <AppText variant="caption" style={styles.footer}>
          Dites « annuler » à tout moment
        </AppText>
      </ScrollView>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.background },
  content: { flexGrow: 1, padding: spacing.lg, gap: spacing.lg },
  statusRow: { flexDirection: 'row', alignItems: 'center', gap: spacing.sm, marginTop: spacing.sm },
  statusDot: { width: 10, height: 10, borderRadius: 5, backgroundColor: colors.accent },
  problem: { fontFamily: fonts.textBold, fontSize: fontSize.small, color: colors.danger, marginTop: spacing.sm },
  micZone: { flexGrow: 1, alignItems: 'center', justifyContent: 'center' },
  block: { gap: spacing.md },
  kicker: { fontFamily: fonts.textBold, letterSpacing: 1.5, color: colors.accent },
  input: {
    minHeight: MIN_TOUCH,
    borderRadius: radius.md,
    borderWidth: 2,
    borderColor: colors.accent,
    backgroundColor: colors.surface,
    color: colors.text,
    fontFamily: fonts.text,
    fontSize: fontSize.body,
    paddingHorizontal: spacing.lg,
  },
  footer: { textAlign: 'center', paddingVertical: spacing.sm, fontSize: fontSize.body },
});
