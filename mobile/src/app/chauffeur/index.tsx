/**
 * Chauffeur (E-01) : demande de course assistée, avec des données EN DUR (src/chauffeur/demo.ts).
 *
 * Le chauffeur conduit : tout ce qui compte est dit à voix haute dès l'arrivée de la demande (passagère, distance,
 * destination, gain, puis les 3 consignes à l'arrivée). L'écran ne sert qu'à vérifier d'un coup d'œil et à décider
 * avec deux très gros boutons, Refuser et Accepter.
 *
 * La voix passe par le haut-parleur unique de l'app (announce → expo-speech, ou le lecteur d'écran s'il est actif) :
 * jamais deux voix en même temps.
 * Pas de serveur à cette étape : Accepter ouvre la prise en charge, Refuser met en attente (bouton de démo pour
 * faire revenir une demande). Le branchement au serveur viendra en E-03.
 */

import { router } from 'expo-router';
import { useEffect, useState } from 'react';
import { ScrollView, StyleSheet, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { announce, stopSpeaking } from '@/a11y/announce';
import * as haptics from '@/a11y/haptics';
import { arrivalSteps, DEMO_REQUEST, formatDistance, formatDt, speakDt } from '@/chauffeur/demo';
import { DRIVER_BUTTON_HEIGHT, driverColors, driverFont, fonts, radius, spacing } from '@/chauffeur/theme';
import { PressableScale } from '@/components/ui/PressableScale';
import { Reveal } from '@/components/ui/Reveal';

const request = DEMO_REQUEST;
const steps = arrivalSteps(request);
const total = request.fareDt + request.assistanceBonusDt;

/** Ce qui est dit à l'arrivée de la demande : tout le nécessaire, sans regarder l'écran. */
function requestSpeech(): string {
  return [
    `Nouvelle course assistée. ${request.passengerName}, passagère aveugle,`,
    `à ${request.pickupDistanceM} mètres, ${request.pickupEtaMin} minutes.`,
    `Destination : ${request.destination}.`,
    `Gain : ${speakDt(total)}, dont ${speakDt(request.assistanceBonusDt)} de prime d'assistance.`,
    `À l'arrivée : un, ${steps[0]} Deux, ${steps[1]} Trois, ${steps[2]}`,
    'Acceptez-vous ?',
  ].join(' ');
}

export default function DriverRequestScreen() {
  const insets = useSafeAreaInsets();
  /** Chaque nouvelle demande (démo) a son numéro : c'est lui qui déclenche la lecture à voix haute. */
  const [requestId, setRequestId] = useState(1);
  const [refused, setRefused] = useState(false);

  useEffect(() => {
    if (refused) return;
    haptics.attention();
    announce(requestSpeech(), { interrupt: true });
  }, [requestId, refused]);

  // En quittant l'espace chauffeur, la voix s'arrête : pas de consigne lue sur un autre écran.
  useEffect(() => () => stopSpeaking(), []);

  const accept = () => {
    haptics.confirmation();
    stopSpeaking();
    announce(`Course acceptée. Rendez-vous ${request.pickupLandmark}.`, { interrupt: true });
    router.push('/chauffeur/prise-en-charge');
  };

  const refuse = () => {
    haptics.tap();
    stopSpeaking();
    setRefused(true);
    announce("Course refusée. En attente d'une nouvelle demande.", { interrupt: true });
  };

  const newDemoRequest = () => {
    haptics.tap();
    setRefused(false);
    setRequestId((id) => id + 1);
  };

  if (refused) {
    return (
      <View style={[styles.screen, styles.waiting, { paddingBottom: insets.bottom + spacing.lg }]}>
        <Reveal index={0}>
          <Text style={styles.waitingTitle} accessibilityRole="header">
            En attente d’une demande
          </Text>
          <Text style={styles.waitingText}>Vous serez prévenu à voix haute.</Text>
        </Reveal>
        <Reveal index={1} style={styles.fullWidth}>
          <PressableScale
            onPress={newDemoRequest}
            accessibilityRole="button"
            accessibilityLabel="Simuler une nouvelle demande de course (démo)"
            style={[styles.button, styles.accept]}>
            <Text style={[styles.buttonText, styles.acceptText]}>Simuler une demande</Text>
          </PressableScale>
        </Reveal>
      </View>
    );
  }

  return (
    <View style={styles.screen}>
      <ScrollView contentContainerStyle={styles.content} key={requestId}>
        <Reveal index={0}>
          <View style={styles.badge} accessible accessibilityLabel="Course assistée">
            <View style={styles.badgeDot} />
            <Text style={styles.badgeText}>COURSE ASSISTÉE</Text>
          </View>
          <Text style={styles.title} accessibilityRole="header">
            {request.passengerName}
            <Text style={styles.titleSoft}> · passagère aveugle</Text>
          </Text>
        </Reveal>

        <Reveal index={1} style={styles.row}>
          <View
            style={[styles.card, styles.half]}
            accessible
            accessibilityLabel={`Prise en charge à ${formatDistance(request.pickupDistanceM)}, ${request.pickupEtaMin} minutes`}>
            <Text style={styles.cardLabel}>Prise en charge</Text>
            <Text style={styles.big}>{formatDistance(request.pickupDistanceM)}</Text>
            <Text style={styles.cardSub}>{request.pickupEtaMin} min</Text>
          </View>
          <View
            style={[styles.card, styles.half]}
            accessible
            accessibilityLabel={`Destination : ${request.destination}`}>
            <Text style={styles.cardLabel}>Destination</Text>
            <Text style={styles.destination}>{request.destination}</Text>
          </View>
        </Reveal>

        <Reveal index={2}>
          <View
            style={styles.card}
            accessible
            accessibilityLabel={`Gain : ${formatDt(total)}. Course ${formatDt(request.fareDt)}, plus prime d'assistance ${formatDt(request.assistanceBonusDt)}.`}>
            <Text style={styles.cardLabel}>Votre gain</Text>
            <Text style={styles.gain}>{formatDt(total)}</Text>
            <View style={styles.gainLine}>
              <Text style={styles.cardSub}>Course</Text>
              <Text style={styles.cardSub}>{formatDt(request.fareDt)}</Text>
            </View>
            <View style={styles.gainLine}>
              <Text style={[styles.cardSub, styles.bonus]}>+ Prime d’assistance</Text>
              <Text style={[styles.cardSub, styles.bonus]}>{formatDt(request.assistanceBonusDt)}</Text>
            </View>
          </View>
        </Reveal>

        <Reveal index={3}>
          <View style={styles.card}>
            <Text style={styles.cardLabel} accessibilityRole="header">
              À l’arrivée
            </Text>
            {steps.map((step, i) => (
              <View
                key={step}
                style={styles.step}
                accessible
                accessibilityLabel={`Consigne ${i + 1} : ${step}`}>
                <View style={styles.stepNumber}>
                  <Text style={styles.stepNumberText}>{i + 1}</Text>
                </View>
                <Text style={styles.stepText}>{step}</Text>
              </View>
            ))}
          </View>
        </Reveal>
      </ScrollView>

      <Reveal index={4} style={[styles.actions, { paddingBottom: insets.bottom + spacing.md }]}>
        <PressableScale
          onPress={refuse}
          accessibilityRole="button"
          accessibilityLabel="Refuser la course"
          style={[styles.button, styles.refuse, styles.half]}>
          <Text style={[styles.buttonText, styles.refuseText]}>Refuser</Text>
        </PressableScale>
        <PressableScale
          onPress={accept}
          accessibilityRole="button"
          accessibilityLabel="Accepter la course"
          style={[styles.button, styles.accept, styles.half]}>
          <Text style={[styles.buttonText, styles.acceptText]}>Accepter</Text>
        </PressableScale>
      </Reveal>
    </View>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: driverColors.background },
  content: { padding: spacing.md, gap: spacing.md, paddingBottom: spacing.lg },
  fullWidth: { alignSelf: 'stretch' },
  row: { flexDirection: 'row', gap: spacing.md },
  half: { flex: 1 },

  badge: {
    flexDirection: 'row',
    alignItems: 'center',
    alignSelf: 'flex-start',
    gap: spacing.sm,
    paddingVertical: spacing.xs,
    paddingHorizontal: spacing.md,
    borderRadius: radius.pill,
    backgroundColor: driverColors.surfaceRaised,
    borderWidth: 1,
    borderColor: driverColors.accent,
  },
  badgeDot: { width: 10, height: 10, borderRadius: 5, backgroundColor: driverColors.accent },
  badgeText: { color: driverColors.accent, fontSize: driverFont.label, fontFamily: fonts.textBold, letterSpacing: 1 },
  title: {
    marginTop: spacing.md,
    color: driverColors.text,
    fontSize: driverFont.title,
    fontFamily: fonts.display,
    letterSpacing: -0.5,
  },
  titleSoft: { color: driverColors.textSecondary, fontFamily: fonts.displayMedium },

  card: {
    padding: spacing.md,
    borderRadius: radius.lg,
    backgroundColor: driverColors.surface,
    gap: spacing.xs,
  },
  cardLabel: { color: driverColors.textSecondary, fontSize: driverFont.label, fontFamily: fonts.textBold },
  cardSub: { color: driverColors.textSecondary, fontSize: driverFont.body, fontFamily: fonts.text },
  big: { color: driverColors.text, fontSize: driverFont.title, fontFamily: fonts.display },
  destination: { color: driverColors.text, fontSize: driverFont.large, fontFamily: fonts.display },
  gain: { color: driverColors.accent, fontSize: driverFont.hero, fontFamily: fonts.display, letterSpacing: -1 },
  gainLine: { flexDirection: 'row', justifyContent: 'space-between' },
  bonus: { color: driverColors.accent },

  step: { flexDirection: 'row', alignItems: 'center', gap: spacing.md, minHeight: 64 },
  stepNumber: {
    width: 44,
    height: 44,
    borderRadius: 22,
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: driverColors.accent,
  },
  stepNumberText: { color: driverColors.onAccent, fontSize: driverFont.body, fontFamily: fonts.display },
  stepText: { flex: 1, color: driverColors.text, fontSize: driverFont.body, fontFamily: fonts.text },

  actions: {
    flexDirection: 'row',
    gap: spacing.md,
    paddingHorizontal: spacing.md,
    paddingTop: spacing.md,
    borderTopWidth: 1,
    borderTopColor: driverColors.surfaceRaised,
    backgroundColor: driverColors.background,
  },
  button: {
    minHeight: DRIVER_BUTTON_HEIGHT,
    borderRadius: radius.lg,
    alignItems: 'center',
    justifyContent: 'center',
    paddingHorizontal: spacing.md,
  },
  refuse: { borderWidth: 2, borderColor: driverColors.textSecondary, backgroundColor: 'transparent' },
  accept: { backgroundColor: driverColors.accent },
  buttonText: { fontSize: driverFont.large, fontFamily: fonts.display },
  refuseText: { color: driverColors.text },
  acceptText: { color: driverColors.onAccent },

  waiting: { alignItems: 'center', justifyContent: 'space-between', padding: spacing.lg, paddingTop: spacing.xl * 2 },
  waitingTitle: {
    color: driverColors.text,
    fontSize: driverFont.title,
    fontFamily: fonts.display,
    textAlign: 'center',
  },
  waitingText: {
    marginTop: spacing.sm,
    color: driverColors.textSecondary,
    fontSize: driverFont.body,
    fontFamily: fonts.text,
    textAlign: 'center',
  },
});
