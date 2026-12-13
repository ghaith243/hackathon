/**
 * Chauffeur (E-01) : demande de course assistée, avec des données EN DUR (src/chauffeur/demo.ts).
 *
 * Le chauffeur conduit : tout ce qui compte est dit à voix haute dès l'arrivée de la demande. L'écran suit la voix :
 * la vague « Rafik parle » ondule, et chaque consigne s'allume au moment où elle est lue. Il ne sert qu'à vérifier
 * d'un coup d'œil et à décider avec deux très gros boutons. Toucher une consigne la relit ; « Réécouter » relit tout.
 *
 * La voix passe par le haut-parleur unique de l'app (file d'attente, lecteur d'écran respecté) : jamais deux voix.
 * Pas de serveur à cette étape : Accepter ouvre la prise en charge, Refuser met en attente (bouton de démo pour
 * faire revenir une demande). Le branchement au serveur viendra en E-03.
 */

import { router } from 'expo-router';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';
import Animated, {
  cancelAnimation,
  Easing,
  useAnimatedStyle,
  useReducedMotion,
  useSharedValue,
  withRepeat,
  withSpring,
  withTiming,
} from 'react-native-reanimated';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { stopSpeaking } from '@/a11y/announce';
import * as haptics from '@/a11y/haptics';
import { arrivalSteps, DEMO_REQUEST, formatDistance, formatDt, speakDt } from '@/chauffeur/demo';
import { BreathingHalo, CountUp, RafikVoiceBar } from '@/chauffeur/motion';
import { DRIVER_BUTTON_HEIGHT, driverColors, driverFont, fonts, motion, radius, spacing } from '@/chauffeur/theme';
import { PressableScale } from '@/components/ui/PressableScale';
import { Reveal } from '@/components/ui/Reveal';
import { MIN_TOUCH } from '@/theme';
import { sayText } from '@/voice/speaker';

const request = DEMO_REQUEST;
const steps = arrivalSteps(request);
const total = request.fareDt + request.assistanceBonusDt;

const INTRO = [
  `Nouvelle course assistée. ${request.passengerName}, passagère aveugle,`,
  `à ${request.pickupDistanceM} mètres, ${request.pickupEtaMin} minutes.`,
  `Destination : ${request.destination}.`,
  `Gain : ${speakDt(total)}, dont ${speakDt(request.assistanceBonusDt)} de prime d'assistance.`,
  "À l'arrivée :",
].join(' ');
const ORDINALS = ['Un', 'Deux', 'Trois'];

export default function DriverRequestScreen() {
  const insets = useSafeAreaInsets();
  /** Chaque nouvelle demande (démo) a son numéro : c'est lui qui déclenche la lecture à voix haute. */
  const [requestId, setRequestId] = useState(1);
  const [refused, setRefused] = useState(false);
  /** Consigne en cours de lecture (-1 : aucune). */
  const [activeStep, setActiveStep] = useState(-1);
  /** Jeton de lecture : une lecture coupée (bouton, relecture) n'allume plus rien ensuite. */
  const readToken = useRef(0);

  /** Lit la demande puis les consignes une par une ; chaque fin de phrase allume la consigne suivante. */
  const readAll = useCallback(() => {
    const token = ++readToken.current;
    const mine = (fn: () => void) => () => {
      if (readToken.current === token) fn();
    };
    sayText(INTRO, { flush: true, onDone: mine(() => setActiveStep(0)) });
    steps.forEach((step, i) => {
      sayText(`${ORDINALS[i]} : ${step}`, {
        onDone: mine(() => setActiveStep(i + 1 < steps.length ? i + 1 : -1)),
      });
    });
    sayText('Acceptez-vous ?');
  }, []);

  const readStep = (i: number) => {
    haptics.tap();
    const token = ++readToken.current;
    setActiveStep(i);
    sayText(`${ORDINALS[i]} : ${steps[i]}`, {
      flush: true,
      onDone: () => {
        if (readToken.current === token) setActiveStep(-1);
      },
    });
  };

  useEffect(() => {
    if (refused) return;
    haptics.attention();
    readAll();
  }, [requestId, refused, readAll]);

  // En quittant l'espace chauffeur, la voix s'arrête : pas de consigne lue sur un autre écran.
  useEffect(
    () => () => {
      readToken.current += 1;
      stopSpeaking();
    },
    [],
  );

  const quiet = () => {
    readToken.current += 1;
    setActiveStep(-1);
  };

  const accept = () => {
    haptics.confirmation();
    quiet();
    sayText(`Course acceptée. Rendez-vous ${request.pickupLandmark}.`, { flush: true });
    router.push('/chauffeur/prise-en-charge');
  };

  const refuse = () => {
    haptics.tap();
    quiet();
    setRefused(true);
    sayText("Course refusée. En attente d'une nouvelle demande.", { flush: true });
  };

  const newDemoRequest = () => {
    haptics.tap();
    setRefused(false);
    setRequestId((id) => id + 1);
  };

  if (refused) {
    return (
      <View style={[styles.screen, styles.waiting, { paddingBottom: insets.bottom + spacing.lg }]}>
        <Reveal index={0} style={styles.waitingTop}>
          <WaitingPulse />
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
        <Reveal index={0} style={styles.topRow}>
          <View style={styles.badge} accessible accessibilityLabel="Course assistée">
            <View style={styles.badgeDot} />
            <Text style={styles.badgeText}>COURSE ASSISTÉE</Text>
          </View>
          <RafikVoiceBar compact />
        </Reveal>

        <Reveal index={1}>
          <Text style={styles.name} accessibilityRole="header" accessibilityLabel={`${request.passengerName}, passagère aveugle`}>
            {request.passengerName}
          </Text>
          <Text style={styles.nameSub}>passagère aveugle</Text>
        </Reveal>

        {/* Le trajet en deux points reliés : d'abord la prise en charge, puis la destination. */}
        <Reveal index={2}>
          <View style={styles.card}>
            <View
              style={styles.leg}
              accessible
              accessibilityLabel={`Prise en charge à ${formatDistance(request.pickupDistanceM)}, ${request.pickupEtaMin} minutes`}>
              <View style={styles.legRail}>
                <View style={[styles.legDot, styles.legDotFrom]} />
                <View style={styles.legLine} />
              </View>
              <View style={styles.legBody}>
                <Text style={styles.cardLabel}>Prise en charge</Text>
                <Text style={styles.legHero}>
                  {formatDistance(request.pickupDistanceM)}
                  <Text style={styles.legHeroSoft}> · {request.pickupEtaMin} min</Text>
                </Text>
              </View>
            </View>
            <View style={styles.leg} accessible accessibilityLabel={`Destination : ${request.destination}`}>
              <View style={styles.legRail}>
                <View style={[styles.legDot, styles.legDotTo]} />
              </View>
              <View style={styles.legBody}>
                <Text style={styles.cardLabel}>Destination</Text>
                <Text style={styles.legPlace}>{request.destination}</Text>
              </View>
            </View>
          </View>
        </Reveal>

        <Reveal index={3}>
          <View
            style={[styles.card, styles.gainCard]}
            accessible
            accessibilityLabel={`Gain : ${formatDt(total)}. Course ${formatDt(request.fareDt)}, plus prime d'assistance ${formatDt(request.assistanceBonusDt)}.`}>
            <Text style={styles.cardLabel}>Votre gain</Text>
            <CountUp value={total} format={formatDt} style={styles.gain} />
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

        <Reveal index={4}>
          <View style={styles.card}>
            <View style={styles.stepsHeader}>
              <Text style={styles.cardLabel} accessibilityRole="header">
                À l’arrivée
              </Text>
              <PressableScale
                onPress={() => {
                  haptics.tap();
                  setActiveStep(-1);
                  readAll();
                }}
                accessibilityRole="button"
                accessibilityLabel="Réécouter la demande et les consignes"
                style={styles.replay}>
                <Text style={styles.replayText}>↻ Réécouter</Text>
              </PressableScale>
            </View>
            {steps.map((step, i) => (
              <StepRow key={step} index={i} text={step} active={activeStep === i} onPress={() => readStep(i)} />
            ))}
          </View>
        </Reveal>
      </ScrollView>

      <Reveal index={5} style={[styles.actions, { paddingBottom: insets.bottom + spacing.md }]}>
        <PressableScale
          onPress={refuse}
          accessibilityRole="button"
          accessibilityLabel="Refuser la course"
          style={[styles.button, styles.refuse, styles.refuseWidth]}>
          <Text style={[styles.buttonText, styles.refuseText]}>Refuser</Text>
        </PressableScale>
        <View style={styles.acceptWrap}>
          <BreathingHalo active />
          <PressableScale
            onPress={accept}
            accessibilityRole="button"
            accessibilityLabel="Accepter la course"
            style={[styles.button, styles.accept]}>
            <Text style={[styles.buttonText, styles.acceptText]}>Accepter</Text>
          </PressableScale>
        </View>
      </Reveal>
    </View>
  );
}

/**
 * Une consigne : la ligne en cours de lecture s'allume (fond relevé, bord cyan, léger agrandissement), les autres
 * restent nettes mais calmes. Toucher la ligne relit cette consigne.
 */
function StepRow({ index, text, active, onPress }: { index: number; text: string; active: boolean; onPress: () => void }) {
  const reduceMotion = useReducedMotion();
  const lit = useSharedValue(active ? 1 : 0);

  useEffect(() => {
    lit.set(reduceMotion ? (active ? 1 : 0) : withSpring(active ? 1 : 0, motion.snappy));
  }, [active, reduceMotion, lit]);

  const rowStyle = useAnimatedStyle(() => ({
    borderColor: `rgba(0, 180, 216, ${lit.get()})`,
    backgroundColor: `rgba(19, 38, 143, ${lit.get()})`,
    transform: [{ scale: reduceMotion ? 1 : 1 + lit.get() * 0.02 }],
  }));

  return (
    <Pressable
      onPress={onPress}
      accessibilityRole="button"
      accessibilityLabel={`Consigne ${index + 1} : ${text}`}
      accessibilityHint="Touchez pour la réécouter">
      <Animated.View style={[styles.step, rowStyle]}>
        <View style={[styles.stepNumber, active && styles.stepNumberActive]}>
          <Text style={[styles.stepNumberText, active && styles.stepNumberTextActive]}>{index + 1}</Text>
        </View>
        <Text style={styles.stepText}>{text}</Text>
      </Animated.View>
    </Pressable>
  );
}

/** En attente : deux anneaux qui s'élargissent depuis un point → « le téléphone écoute les demandes ». */
function WaitingPulse() {
  const reduceMotion = useReducedMotion();
  const t = useSharedValue(0);

  useEffect(() => {
    if (!reduceMotion) t.set(withRepeat(withTiming(1, { duration: 2400, easing: Easing.out(Easing.quad) }), -1, false));
    return () => cancelAnimation(t);
  }, [reduceMotion, t]);

  const ringA = useAnimatedStyle(() => ({ opacity: 0.6 * (1 - t.get()), transform: [{ scale: 0.4 + t.get() }] }));
  const ringB = useAnimatedStyle(() => {
    const u = (t.get() + 0.5) % 1;
    return { opacity: 0.6 * (1 - u), transform: [{ scale: 0.4 + u }] };
  });

  return (
    <View style={styles.pulseBox} accessibilityElementsHidden importantForAccessibility="no-hide-descendants">
      {reduceMotion ? null : (
        <>
          <Animated.View style={[styles.pulseRing, ringA]} />
          <Animated.View style={[styles.pulseRing, ringB]} />
        </>
      )}
      <View style={styles.pulseCore} />
    </View>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: driverColors.background },
  content: { padding: spacing.md, gap: spacing.md, paddingBottom: spacing.lg },
  fullWidth: { alignSelf: 'stretch' },

  topRow: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', gap: spacing.sm },
  badge: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: spacing.sm,
    paddingVertical: spacing.xs + 2,
    paddingHorizontal: spacing.md,
    borderRadius: radius.pill,
    backgroundColor: driverColors.surface,
    borderWidth: 1,
    borderColor: driverColors.accent,
  },
  badgeDot: { width: 10, height: 10, borderRadius: 5, backgroundColor: driverColors.accent },
  badgeText: { color: driverColors.accent, fontSize: 15, fontFamily: fonts.textBold, letterSpacing: 1.5 },

  name: {
    color: driverColors.text,
    fontSize: driverFont.hero,
    lineHeight: driverFont.hero + 4,
    fontFamily: fonts.display,
    letterSpacing: -1.5,
  },
  nameSub: { color: driverColors.textSecondary, fontSize: driverFont.large, fontFamily: fonts.displayMedium },

  card: {
    padding: spacing.md,
    borderRadius: radius.lg,
    backgroundColor: driverColors.surface,
    gap: spacing.xs,
  },
  cardLabel: {
    color: driverColors.textSecondary,
    fontSize: 15,
    fontFamily: fonts.textBold,
    letterSpacing: 1.2,
    textTransform: 'uppercase',
  },
  cardSub: { color: driverColors.textSecondary, fontSize: driverFont.body, fontFamily: fonts.text },

  leg: { flexDirection: 'row', gap: spacing.md },
  legRail: { width: 20, alignItems: 'center', paddingTop: 6 },
  legDot: { width: 18, height: 18, borderRadius: 9 },
  legDotFrom: { backgroundColor: driverColors.accent },
  legDotTo: { borderWidth: 4, borderColor: driverColors.ice, backgroundColor: driverColors.background },
  legLine: { flex: 1, width: 3, marginVertical: 4, borderRadius: 2, backgroundColor: driverColors.muted },
  legBody: { flex: 1, paddingBottom: spacing.md },
  legHero: { color: driverColors.text, fontSize: driverFont.title, fontFamily: fonts.display, letterSpacing: -0.5 },
  legHeroSoft: { color: driverColors.textSecondary, fontSize: driverFont.large, fontFamily: fonts.displayMedium },
  legPlace: { color: driverColors.text, fontSize: driverFont.large, fontFamily: fonts.display },

  gainCard: { borderWidth: 1, borderColor: driverColors.muted },
  gain: {
    color: driverColors.accent,
    fontSize: driverFont.hero,
    fontFamily: fonts.display,
    letterSpacing: -1,
    height: driverFont.hero + 12,
  },
  gainLine: { flexDirection: 'row', justifyContent: 'space-between' },
  bonus: { color: driverColors.accent },

  stepsHeader: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' },
  replay: {
    minHeight: MIN_TOUCH,
    paddingHorizontal: spacing.md,
    justifyContent: 'center',
    borderRadius: radius.pill,
    backgroundColor: driverColors.surfaceRaised,
  },
  replayText: { color: driverColors.accent, fontSize: driverFont.label, fontFamily: fonts.textBold },
  step: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: spacing.md,
    minHeight: MIN_TOUCH,
    paddingHorizontal: spacing.sm,
    paddingVertical: spacing.xs,
    borderRadius: radius.md,
    borderWidth: 2,
  },
  stepNumber: {
    width: 44,
    height: 44,
    borderRadius: 22,
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: driverColors.surfaceRaised,
    borderWidth: 2,
    borderColor: driverColors.accent,
  },
  stepNumberActive: { backgroundColor: driverColors.accent },
  stepNumberText: { color: driverColors.text, fontSize: driverFont.body, fontFamily: fonts.display },
  // Chiffre marine sur cyan (7,2:1) quand la consigne est lue ; blanc sur bleu sinon.
  stepNumberTextActive: { color: driverColors.onAccent },
  stepText: { flex: 1, color: driverColors.text, fontSize: driverFont.body, fontFamily: fonts.text },

  actions: {
    flexDirection: 'row',
    gap: spacing.md,
    paddingHorizontal: spacing.md,
    paddingTop: spacing.md,
    backgroundColor: driverColors.background,
  },
  button: {
    minHeight: DRIVER_BUTTON_HEIGHT,
    borderRadius: radius.lg,
    alignItems: 'center',
    justifyContent: 'center',
    paddingHorizontal: spacing.md,
  },
  refuseWidth: { flex: 2 },
  acceptWrap: { flex: 3 },
  refuse: { borderWidth: 2, borderColor: driverColors.textSecondary, backgroundColor: 'transparent' },
  accept: { backgroundColor: driverColors.accent },
  buttonText: { fontSize: driverFont.large, fontFamily: fonts.display },
  refuseText: { color: driverColors.text },
  acceptText: { color: driverColors.onAccent },

  waiting: { alignItems: 'center', justifyContent: 'space-between', padding: spacing.lg, paddingTop: spacing.xl * 2 },
  waitingTop: { alignItems: 'center' },
  pulseBox: { width: 160, height: 160, alignItems: 'center', justifyContent: 'center', marginBottom: spacing.lg },
  pulseRing: {
    position: 'absolute',
    width: 160,
    height: 160,
    borderRadius: 80,
    borderWidth: 2,
    borderColor: driverColors.accent,
  },
  pulseCore: { width: 28, height: 28, borderRadius: 14, backgroundColor: driverColors.accent },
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
