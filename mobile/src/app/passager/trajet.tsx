/**
 * Trajet en cours. La passagère est assise à côté du chauffeur : la discrétion compte.
 *
 * Affiché : la destination et le temps restant (estimé), en très grand.
 * Quand le gardien pose une question (`guardian_question`) : une carte de vérification, lue à voix basse après
 * une vibration (src/voice/serverVoice.ts). Réponses :
 * - un toucher n'importe où = oui ; deux touchers = non (seulement une fois la question lue en entier) ;
 * - les deux gros boutons en bas ;
 * - la voix (maintenir l'écran) : `user_request` avec `reply_to`, déjà géré par src/voice/talk.ts.
 * Sans réponse : rien côté téléphone, le superviseur de sûreté escalade.
 *
 * Code de détresse : trois touchers rapides n'importe où, à tout moment, même pendant une question → `distress`.
 * Une seule vibration très brève ; rien d'autre ne change (ni son, ni écran, ni sous-titre).
 * La ligne d'aide visible ne dit PAS ce code : le chauffeur peut la lire.
 * Bouton d'urgence visible : appui long de 3 secondes, même message.
 *
 * Avec TalkBack / VoiceOver : les mêmes choix sont dans les actions du lecteur d'écran (« Oui », « Non »,
 * « Alerte silencieuse »).
 */

import { router, useIsFocused } from 'expo-router';
import { useEffect, useState } from 'react';
import { Pressable, StyleSheet, View } from 'react-native';
import Animated, { FadeInDown, FadeOut } from 'react-native-reanimated';

import { DISTRESS_TAPS } from '@/a11y/gestures';
import { useDemoRoute } from '@/chauffeur/route';
import { TripMap } from '@/chauffeur/TripMap';
import { AppText } from '@/components/ui/AppText';
import { EmergencyHold } from '@/components/EmergencyHold';
import { type SurfaceAction, VoiceSurface } from '@/components/VoiceSurface';
import { distanceM, type LatLon } from '@/geo';
import type { VehiclePosition } from '@/protocol';
import { ON_TRIP, type PendingGuardianQuestion, useRideStore } from '@/store/rideStore';
import { colors, displaySize, fonts, fontSize, MIN_TOUCH, radius, spacing } from '@/theme';
import { say } from '@/voice/answers';
import { sayText } from '@/voice/speaker';
import { answerGuardian, choiceFor, sendDistress, setTripScreenShown, tripAnswerHelp } from '@/voice/trip';

/** En dessous, la voiture est à l'arrêt ou presque : la vitesse ne dit rien du temps restant. */
const MIN_SPEED_MPS = 1.5;
/** Si le téléphone ne signale pas la fin de la lecture, les touches comptent au plus tard après cette estimation. */
const READ_CHARS_PER_S = 12;

type Remaining = { minutes: number | null; km: number } | null;

/**
 * Temps restant, ESTIMÉ : distance à vol d'oiseau jusqu'à l'arrivée, divisée par la vitesse actuelle de la voiture.
 * Le contrat ne donne pas d'heure d'arrivée pendant le trajet. Voiture arrêtée : on ne donne que la distance.
 */
function remainingOf(vehicle: VehiclePosition | null, dropoff: LatLon | null): Remaining {
  if (!vehicle || !dropoff) return null;
  const meters = distanceM(vehicle, dropoff);
  const speed = vehicle.speed_mps ?? 0;
  const minutes = speed >= MIN_SPEED_MPS ? Math.max(1, Math.round(meters / speed / 60)) : null;
  return { minutes, km: meters / 1000 };
}

function remainingSpeech(r: Remaining): string {
  if (!r) return 'Je n’ai pas encore la position de la voiture.';
  if (r.minutes !== null) return `Arrivée dans environ ${r.minutes} minute${r.minutes > 1 ? 's' : ''}.`;
  return `Encore environ ${r.km.toFixed(1).replace('.', ',')} kilomètres.`;
}

/** Secondes avant l'escalade (affichage seulement : c'est le serveur qui décide). */
function useSecondsLeft(q: PendingGuardianQuestion | null): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!q) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [q]);
  return q ? Math.max(0, Math.ceil((q.deadline_at - now) / 1000)) : 0;
}

/** La question est-elle lue en entier ? Fin de lecture signalée par le haut-parleur, ou estimation de secours. */
function useQuestionRead(q: PendingGuardianQuestion | null): boolean {
  const readId = useRideStore((s) => s.guardianQuestionReadId);
  const [fallbackId, setFallbackId] = useState<string | null>(null);
  useEffect(() => {
    if (!q) return;
    const chars = q.text.length + tripAnswerHelp(q).length;
    const timer = setTimeout(() => setFallbackId(q.question_id), (chars / READ_CHARS_PER_S) * 1000 + 1000);
    return () => clearTimeout(timer);
  }, [q]);
  return !!q && (readId === q.question_id || fallbackId === q.question_id);
}

export default function TripScreen() {
  const rideState = useRideStore((s) => s.rideState);
  const dropoff = useRideStore((s) => s.acceptedDropoff);
  const vehicle = useRideStore((s) => s.vehicle);
  const route = useDemoRoute();
  const question = useRideStore((s) => s.guardianQuestion);
  const secondsLeft = useSecondsLeft(question);
  const read = useQuestionRead(question);
  const open = !!question && secondsLeft > 0;

  const focused = useIsFocused();
  const remaining = remainingOf(vehicle, dropoff);

  // Les consignes « une touche = oui » ne valent que sur cet écran (src/voice/serverVoice.ts).
  useEffect(() => {
    setTripScreenShown(focused);
    return () => setTripScreenShown(false);
  }, [focused]);
  const destination = dropoff?.label ?? 'votre destination';

  // À l'ouverture : où l'on va, et le temps restant (remplace ce qui attend, comme l'accueil).
  useEffect(() => {
    const s = useRideStore.getState();
    const q = s.guardianQuestion;
    if (q && Date.now() < q.deadline_at) {
      // Une question est arrivée juste avant l'écran : on la redit, avec les consignes de cet écran.
      const markRead = () => useRideStore.getState().markGuardianQuestionRead(q.question_id);
      sayText(q.text, { priority: 'urgent', quiet: true });
      sayText(tripAnswerHelp(q), { quiet: true, onDone: markRead });
      return;
    }
    const where = s.acceptedDropoff?.label;
    const r = remainingOf(s.vehicle, s.acceptedDropoff);
    say(`Vous êtes en route${where ? ` vers ${where}` : ''}. ${r ? remainingSpeech(r) : ''} Touchez l’écran pour réentendre.`);
  }, []);

  // Arrivée (ou course annulée) : retour à l'accueil.
  useEffect(() => {
    if (rideState && !ON_TRIP.has(rideState) && focused && router.canGoBack()) router.back();
  }, [rideState, focused]);

  const repeat = () => {
    if (open && question) {
      sayText(question.text, { priority: 'urgent', quiet: true });
      sayText(tripAnswerHelp(question), { quiet: true });
      return;
    }
    say(`Vers ${destination}. ${remainingSpeech(remaining)}`, true, 'normal');
  };

  // Trois touches : détresse, toujours. Une ou deux : oui / non, seulement quand la question est lue.
  const onTaps = (count: number): boolean => {
    if (count === DISTRESS_TAPS) {
      sendDistress();
      return true;
    }
    if (open && (count === 1 || count === 2)) {
      if (read) answerGuardian(count === 1 ? 'yes' : 'no');
      return true; // question en cours de lecture : la touche ne fait rien (pas de « oui » par accident)
    }
    return false;
  };

  const yes = question ? choiceFor(question, 'yes') : undefined;
  const no = question ? choiceFor(question, 'no') : undefined;

  const actions: SurfaceAction[] = [
    ...(open
      ? [
          { name: 'answerYes', label: yes?.label ?? 'Oui', run: () => answerGuardian('yes') },
          { name: 'answerNo', label: no?.label ?? 'Non', run: () => answerGuardian('no') },
        ]
      : []),
    { name: 'distress', label: 'Alerte silencieuse', run: sendDistress },
  ];

  const overlay = (
    <View style={styles.bottom}>
      {open && (
        <Animated.View style={styles.answers} entering={FadeInDown.springify().damping(18).stiffness(180).delay(60)}>
          <Pressable
            accessibilityRole="button"
            accessibilityLabel={yes?.label ?? 'Oui'}
            onPress={() => answerGuardian('yes')}
            style={({ pressed }) => [styles.answer, styles.answerYes, pressed && styles.pressed]}>
            <AppText style={styles.answerYesText}>{yes?.label ?? 'Oui'}</AppText>
          </Pressable>
          <Pressable
            accessibilityRole="button"
            accessibilityLabel={no?.label ?? 'Non'}
            onPress={() => answerGuardian('no')}
            style={({ pressed }) => [styles.answer, styles.answerNo, pressed && styles.pressed]}>
            <AppText style={styles.answerNoText}>{no?.label ?? 'Non'}</AppText>
          </Pressable>
        </Animated.View>
      )}
      <EmergencyHold onFire={sendDistress} />
    </View>
  );

  const label = open
    ? `Question : ${question?.text} Réponse attendue dans ${secondsLeft} secondes.`
    : `Trajet vers ${destination}. ${remainingSpeech(remaining)}`;

  return (
    <VoiceSurface
      label={label}
      onRepeat={repeat}
      onTaps={onTaps}
      actions={actions}
      compact
      help={open ? 'Toucher : oui · Deux touchers : non' : 'Maintenir : parler · Toucher : répéter'}
      overlay={overlay}>
      <View
        style={styles.routeStatus}
        accessible
        accessibilityLiveRegion="assertive"
        accessibilityLabel="En route. Course en cours avec le chauffeur.">
        <AppText variant="caption" style={styles.kicker}>EN ROUTE · TRAJET EN COURS</AppText>
      </View>
      <AppText variant="title" accessibilityRole="header" numberOfLines={2} style={styles.destination}>
        {dropoff?.label ?? 'Votre destination'}
      </AppText>

      {open && question ? (
        <Animated.View
          style={styles.card}
          accessibilityLiveRegion="assertive"
          entering={FadeInDown.springify().damping(18).stiffness(180)}
          exiting={FadeOut.duration(180)}>
          <AppText style={styles.cardKicker}>VÉRIFICATION</AppText>
          <AppText style={styles.cardText}>{question.text}</AppText>
          <AppText style={styles.cardTimer}>Réponse attendue · {secondsLeft} s</AppText>
        </Animated.View>
      ) : (
        <View style={styles.eta}>
          <AppText style={styles.etaNumber}>
            {remaining?.minutes != null
              ? remaining.minutes
              : remaining
                ? remaining.km.toFixed(1).replace('.', ',')
                : '—'}
          </AppText>
          <AppText style={styles.etaUnit}>
            {remaining?.minutes != null ? 'min environ' : remaining ? 'km restants' : 'position en attente'}
          </AppText>
        </View>
      )}
      {route ? (
        <TripMap route={route} car={vehicle} label={`Carte du trajet vers ${dropoff?.label ?? 'votre destination'}`} />
      ) : null}
    </VoiceSurface>
  );
}

const styles = StyleSheet.create({
  kicker: { color: colors.accent, letterSpacing: 1.5 },
  routeStatus: {
    minHeight: 44,
    justifyContent: 'center',
    borderRadius: radius.pill,
    borderWidth: 1,
    borderColor: colors.success,
    paddingHorizontal: spacing.md,
  },
  destination: { color: colors.text },
  eta: { flexDirection: 'row', alignItems: 'baseline', gap: spacing.sm },
  etaNumber: { fontFamily: fonts.display, fontSize: displaySize.number, lineHeight: 104, color: colors.ice },
  etaUnit: { fontFamily: fonts.textBold, fontSize: fontSize.large, color: colors.textSecondary },
  card: {
    gap: spacing.sm,
    padding: spacing.md,
    borderRadius: radius.lg,
    backgroundColor: colors.ice,
  },
  cardKicker: { fontFamily: fonts.textBold, fontSize: fontSize.small, letterSpacing: 1.5, color: colors.ocean },
  cardText: { fontFamily: fonts.textBold, fontSize: fontSize.large, lineHeight: 34, color: colors.background },
  cardTimer: { fontFamily: fonts.text, fontSize: fontSize.body, color: colors.background },
  bottom: { gap: spacing.sm, paddingHorizontal: spacing.lg, paddingBottom: spacing.md },
  answers: { flexDirection: 'row', gap: spacing.sm },
  answer: {
    flex: 1,
    minHeight: MIN_TOUCH + 16,
    borderRadius: radius.md,
    alignItems: 'center',
    justifyContent: 'center',
    padding: spacing.sm,
  },
  answerYes: { backgroundColor: colors.accent },
  answerNo: { backgroundColor: colors.danger },
  answerYesText: { fontFamily: fonts.textBold, fontSize: fontSize.body, color: colors.onAccent, textAlign: 'center' },
  answerNoText: { fontFamily: fonts.textBold, fontSize: fontSize.body, color: colors.background, textAlign: 'center' },
  pressed: { opacity: 0.85 },
});
