/**
 * Chauffeur (E-01) : prise en charge de la passagère, avec des données EN DUR (src/chauffeur/demo.ts).
 *
 * - Distance en chiffre géant et repère, dits à voix haute à l'ouverture.
 * - Le code sonore sur une grande carte claire : c'est le mot à dire, il doit se lire de loin.
 * - Un schéma simple, sans carte : la voiture, la passagère du bon côté, des points qui filent de l'une à l'autre
 *   (le chemin à faire). Une carte demanderait de la lire ; le schéma se comprend d'un coup d'œil.
 * - « Faire sonner son téléphone » : simulé à cette étape (vibration + annonce), branché au serveur en E-03.
 * - Liste à cocher avec barre de progression : « Démarrer la course » s'allume quand les trois cases sont cochées.
 *   Une règle simple, pas une IA : on ne part pas sans avoir fait les trois gestes.
 *
 * Branché sur la vraie course (démo) : la distance est celle de la voiture rejouée par le serveur jusqu'au point de
 * prise en charge ; « Démarrer la course » envoie `demo_trigger` « start » (passager à bord, trajet jusqu'à la
 * destination) ; l'état `arrived` du serveur termine la course et ramène à l'attente.
 */

import { useEffect, useState } from 'react';
import { type LayoutChangeEvent, Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';
import Animated, {
  cancelAnimation,
  Easing,
  FadeInDown,
  interpolateColor,
  type SharedValue,
  useAnimatedStyle,
  useReducedMotion,
  useSharedValue,
  withRepeat,
  withSequence,
  withSpring,
  withTiming,
  ZoomIn,
} from 'react-native-reanimated';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { announce, stopSpeaking } from '@/a11y/announce';
import * as haptics from '@/a11y/haptics';
import { router } from 'expo-router';

import { DEMO_PICKUP, DEMO_REQUEST, formatDistance, ON_SITE_M } from '@/chauffeur/demo';
import { ProgressBar, RafikVoiceBar } from '@/chauffeur/motion';
import { useDemoRoute } from '@/chauffeur/route';
import { TripMap } from '@/chauffeur/TripMap';
import { DRIVER_BUTTON_HEIGHT, driverColors, driverFont, fonts, motion, radius, spacing } from '@/chauffeur/theme';
import { PressableScale } from '@/components/ui/PressableScale';
import { Reveal } from '@/components/ui/Reveal';
import { distanceM } from '@/geo';
import { useRideStore } from '@/store/rideStore';
import { MIN_TOUCH } from '@/theme';
import { rideSocket } from '@/ws/client';

const request = DEMO_REQUEST;

const CHECKS = [
  { id: 'presented', label: 'Je me suis présenté' },
  { id: 'code', label: `J’ai dit le code « ${request.codeWord} »` },
  { id: 'seated', label: 'La passagère est installée' },
] as const;
type CheckId = (typeof CHECKS)[number]['id'];

export default function DriverPickupScreen() {
  const insets = useSafeAreaInsets();
  const [checked, setChecked] = useState<Record<CheckId, boolean>>({ presented: false, code: false, seated: false });
  const [started, setStarted] = useState(false);
  const rideState = useRideStore((s) => s.rideState);
  const vehicle = useRideStore((s) => s.vehicle);
  const onTrip = rideState === 'picked_up' || rideState === 'in_progress';
  const finished = rideState === 'arrived';
  /** Distance réelle voiture → passager pendant l'approche ; avant toute position, celle de la démo. */
  const live = vehicle && !onTrip && !finished ? Math.round(distanceM(vehicle, DEMO_PICKUP)) : null;
  const shownDistance = live ?? request.closeDistanceM;
  const onSite = rideState === 'driver_arrived' || (live !== null && live <= ON_SITE_M);
  const route = useDemoRoute();
  // Le serveur garde la course : en revenant sur cet écran, une course déjà démarrée le reste (cases cochées).
  const tripStarted = started || onTrip || finished;
  const boxes = tripStarted ? { presented: true, code: true, seated: true } : checked;
  const doneCount = CHECKS.filter((c) => boxes[c.id]).length;
  const allChecked = doneCount === CHECKS.length;
  const canStart = allChecked && !tripStarted;

  useEffect(() => {
    // Mis à la suite de « Course acceptée » (pas d'interruption) : rien n'est coupé en plein milieu.
    const state = useRideStore.getState().rideState;
    if (state === 'picked_up' || state === 'in_progress') {
      announce(`Course en cours avec ${request.passengerName}, direction ${request.destination}.`);
    } else if (state !== 'arrived') {
      announce(`Rejoignez ${request.passengerName}, ${request.pickupLandmark}. Code sonore : ${request.codeWord}.`);
    }
    return () => stopSpeaking();
  }, []);

  // Sur place : les gestes d'arrivée, dits une fois.
  useEffect(() => {
    if (!onSite || tripStarted) return;
    haptics.attention();
    announce(
      `Vous êtes arrivé. ${request.passengerName} est ${request.pickupLandmark}, à votre ${request.side}. ` +
        `Annoncez-vous, dites le code ${request.codeWord}, puis proposez votre bras.`,
      { interrupt: true },
    );
  }, [onSite, tripStarted]);

  // Fin de course : décidée par le serveur (voiture arrivée à destination).
  useEffect(() => {
    if (!finished) return;
    haptics.confirmation();
    announce(`Course terminée. Vous êtes arrivé à ${request.destination}. Merci.`, { interrupt: true });
  }, [finished]);

  const backToWaiting = () => {
    haptics.tap();
    router.back();
  };

  const ring = () => {
    haptics.confirmation();
    // Démo honnête : rien n'est envoyé au téléphone de la passagère avant E-03.
    announce('Démo : sonnerie simulée sur le téléphone de la passagère.', { interrupt: true });
  };

  const toggle = (id: CheckId, label: string) => {
    const next = { ...checked, [id]: !checked[id] };
    setChecked(next);
    const ready = CHECKS.every((c) => next[c.id]);
    if (ready) haptics.confirmation();
    else haptics.tap();
    announce(
      `${label} : ${next[id] ? 'coché' : 'non coché'}.` + (ready ? ' Tout est prêt, vous pouvez démarrer la course.' : ''),
      { interrupt: true },
    );
  };

  const start = () => {
    if (!canStart) return;
    haptics.confirmation();
    setStarted(true);
    rideSocket.send({ type: 'demo_trigger', scenario: 'start' }); // passager à bord : le serveur lance le trajet
    announce(`Course démarrée. Direction ${request.destination}. Bonne route.`, { interrupt: true });
  };

  return (
    <View style={styles.screen}>
      <ScrollView contentContainerStyle={styles.content}>
        <Reveal index={0}>
          <RafikVoiceBar />
        </Reveal>

        <Reveal index={1}>
          <Text
            style={styles.title}
            accessibilityRole="header"
            accessibilityLabel={
              tripStarted
                ? `${request.passengerName} à bord, direction ${request.destination}`
                : `${request.passengerName} est à ${shownDistance} mètres, ${request.pickupLandmark}, à votre ${request.side}`
            }>
            {tripStarted ? `${request.passengerName} à bord,\ndirection` : `${request.passengerName} est à`}
            {'\n'}
            <Text style={styles.titleHero}>{tripStarted ? request.destination : formatDistance(shownDistance)}</Text>
          </Text>
          {tripStarted ? null : (
            <Text style={styles.landmark} importantForAccessibility="no" accessibilityElementsHidden>
              {capitalize(request.pickupLandmark)}, à votre <Text style={styles.landmarkSide}>{request.side}</Text>
            </Text>
          )}
        </Reveal>

        <Reveal index={2}>
          {tripStarted && route ? (
            <TripMap
              route={route}
              car={vehicle}
              label={finished ? `Arrivé à ${request.destination}` : `Itinéraire vers ${request.destination}, voiture en route`}
            />
          ) : (
            <PositionSketch />
          )}
        </Reveal>

        <Reveal index={3}>
          <View
            style={styles.codeCard}
            accessible
            accessibilityLabel={`Code sonore à dire à voix haute : ${request.codeWord}`}>
            <Text style={styles.codeLabel}>DITES LE CODE</Text>
            <Text style={styles.codeWord}>{request.codeWord}</Text>
          </View>
        </Reveal>

        <Reveal index={4}>
          <PressableScale
            onPress={ring}
            accessibilityRole="button"
            accessibilityLabel="Faire sonner le téléphone de la passagère"
            accessibilityHint="Démo : la sonnerie est simulée pour l’instant"
            style={[styles.button, styles.ring]}>
            <Text style={[styles.buttonText, styles.ringText]}>Faire sonner son téléphone</Text>
          </PressableScale>
        </Reveal>

        <Reveal index={5}>
          <View style={styles.card}>
            <View style={styles.checksHeader}>
              <Text style={styles.cardLabel} accessibilityRole="header">
                Avant de démarrer
              </Text>
              <Text style={styles.counter} accessibilityLabel={`${doneCount} étapes sur 3`}>
                {doneCount}/3
              </Text>
            </View>
            <ProgressBar value={doneCount / CHECKS.length} />
            {CHECKS.map((c) => (
              <CheckRow key={c.id} label={c.label} checked={boxes[c.id]} onToggle={() => toggle(c.id, c.label)} />
            ))}
          </View>
        </Reveal>

        {finished ? (
          <Animated.View
            entering={FadeInDown.springify().damping(motion.spring.damping).stiffness(motion.spring.stiffness)}
            style={styles.startedBanner}
            accessible
            accessibilityLiveRegion="polite"
            accessibilityLabel={`Course terminée à ${request.destination}`}>
            <Text style={styles.startedTitle}>Course terminée</Text>
            <Text style={styles.startedText}>Arrivé à {request.destination}</Text>
          </Animated.View>
        ) : tripStarted ? (
          <Animated.View
            entering={FadeInDown.springify().damping(motion.spring.damping).stiffness(motion.spring.stiffness)}
            style={styles.startedBanner}
            accessible
            accessibilityLiveRegion="polite"
            accessibilityLabel={`Course démarrée, direction ${request.destination}`}>
            <Text style={styles.startedTitle}>Course démarrée</Text>
            <Text style={styles.startedText}>Direction {request.destination}</Text>
          </Animated.View>
        ) : null}
      </ScrollView>

      <View style={[styles.actions, { paddingBottom: insets.bottom + spacing.md }]}>
        {finished ? (
          <PressableScale
            onPress={backToWaiting}
            accessibilityRole="button"
            accessibilityLabel="Terminer et attendre une nouvelle course"
            style={[styles.button, styles.ring]}>
            <Text style={[styles.buttonText, styles.ringText]}>Terminer</Text>
          </PressableScale>
        ) : (
          <StartButton ready={canStart} started={tripStarted} onPress={start} />
        )}
      </View>
    </View>
  );
}

function capitalize(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/**
 * « Démarrer la course » : éteint (bleu, contour) tant que la liste n'est pas complète, puis s'allume en cyan avec
 * un petit rebond au moment où il devient utilisable → on voit qu'il vient de s'activer.
 */
function StartButton({ ready, started, onPress }: { ready: boolean; started: boolean; onPress: () => void }) {
  const reduceMotion = useReducedMotion();
  const on = useSharedValue(ready ? 1 : 0);
  const pop = useSharedValue(1);

  useEffect(() => {
    on.set(reduceMotion ? (ready ? 1 : 0) : withTiming(ready ? 1 : 0, { duration: motion.duration.base }));
    if (ready && !reduceMotion) pop.set(withSequence(withSpring(1.05, motion.snappy), withSpring(1, motion.spring)));
  }, [ready, reduceMotion, on, pop]);

  const fill = useAnimatedStyle(() => ({
    backgroundColor: interpolateColor(on.get(), [0, 1], [driverColors.surface, driverColors.accent]),
    borderColor: interpolateColor(on.get(), [0, 1], [driverColors.muted, driverColors.accent]),
    transform: [{ scale: pop.get() }],
  }));
  const label = useAnimatedStyle(() => ({
    color: interpolateColor(on.get(), [0, 1], [driverColors.textSecondary, driverColors.onAccent]),
  }));

  return (
    <PressableScale
      onPress={onPress}
      disabled={!ready}
      accessibilityRole="button"
      accessibilityLabel={started ? 'Course en cours' : 'Démarrer la course'}
      accessibilityHint={ready || started ? undefined : 'Cochez d’abord les trois étapes'}
      accessibilityState={{ disabled: !ready }}>
      <Animated.View style={[styles.button, styles.startButton, fill]}>
        <Animated.Text style={[styles.buttonText, label]}>{started ? 'Course en cours' : 'Démarrer la course'}</Animated.Text>
        {/* Éteint : on dit pourquoi, sans obliger à deviner (le lecteur d'écran l'a dans l'indice). */}
        {!ready && !started ? (
          <Text style={styles.startHint} importantForAccessibility="no" accessibilityElementsHidden>
            Cochez les 3 étapes
          </Text>
        ) : null}
      </Animated.View>
    </PressableScale>
  );
}

/** Case à cocher de 64 px : toute la ligne est la cible, la coche apparaît avec un petit ressort. */
function CheckRow({ label, checked, onToggle }: { label: string; checked: boolean; onToggle: () => void }) {
  const reduceMotion = useReducedMotion();
  return (
    <Pressable
      onPress={onToggle}
      accessibilityRole="checkbox"
      accessibilityLabel={label}
      accessibilityState={{ checked }}
      style={({ pressed }) => [styles.check, pressed && styles.checkPressed]}>
      <View style={[styles.box, checked && styles.boxOn]}>
        {checked ? (
          <Animated.Text
            entering={reduceMotion ? undefined : ZoomIn.springify().damping(14).stiffness(260)}
            style={styles.tick}>
            ✓
          </Animated.Text>
        ) : null}
      </View>
      <Text style={[styles.checkText, checked && styles.checkTextOn]}>{label}</Text>
    </Pressable>
  );
}

const DOTS = 7;

/** Un point du chemin : il s'allume au passage de la « vague » qui va de la voiture vers la passagère. */
function FlowDot({ t, clock, x, y }: { t: number; clock: SharedValue<number>; x: number; y: number }) {
  const style = useAnimatedStyle(() => {
    // Distance (sur un cycle) entre la vague et ce point ; 0 = la vague est dessus.
    const d = Math.abs(((clock.get() - t + 1.5) % 1) - 0.5) * 2;
    const glow = Math.max(0, 1 - d * 4);
    return { opacity: 0.35 + 0.65 * glow, transform: [{ scale: 1 + glow * 0.6 }] };
  });
  return <Animated.View style={[styles.dot, { left: x - 4, top: y - 4 }, style]} />;
}

/**
 * Schéma sans carte : la voiture en bas, la passagère en haut du côté indiqué, des points entre les deux où passe
 * une vague (le chemin à faire). Le point de la passagère « respire ».
 * « Réduire les animations » : tout est fixe. Pour le lecteur d'écran, le schéma se résume en une phrase.
 */
function PositionSketch() {
  const reduceMotion = useReducedMotion();
  const [width, setWidth] = useState(0);
  const pulse = useSharedValue(0);
  const clock = useSharedValue(0);

  useEffect(() => {
    if (reduceMotion) return;
    pulse.set(withRepeat(withTiming(1, { duration: 1400 }), -1, false));
    clock.set(withRepeat(withTiming(1, { duration: 1600, easing: Easing.linear }), -1, false));
    return () => {
      cancelAnimation(pulse);
      cancelAnimation(clock);
    };
  }, [pulse, clock, reduceMotion]);

  const halo = useAnimatedStyle(() => ({
    opacity: 0.5 * (1 - pulse.get()),
    transform: [{ scale: 1 + pulse.get() * 1.4 }],
  }));

  const height = 190;
  const onRight = request.side === 'droite';
  const car = { x: onRight ? width * 0.3 : width * 0.7, y: height - 46 };
  const person = { x: onRight ? width - 84 : 84, y: 56 };
  const dots = width ? Array.from({ length: DOTS }, (_, i) => (i + 1) / (DOTS + 1)) : [];

  return (
    <View
      style={[styles.sketch, { height }]}
      onLayout={(e: LayoutChangeEvent) => setWidth(e.nativeEvent.layout.width)}
      accessible
      accessibilityRole="image"
      accessibilityLabel={`Schéma : ${request.passengerName} est à ${request.closeDistanceM} mètres de la voiture, sur le trottoir à votre ${request.side}.`}>
      <View style={[styles.sidewalk, onRight ? { right: 0 } : { left: 0 }]}>
        <Text style={styles.sidewalkText}>TROTTOIR</Text>
      </View>

      {dots.map((t) => (
        <FlowDot
          key={t}
          t={t}
          clock={clock}
          x={car.x + (person.x - car.x) * t}
          y={car.y + (person.y - car.y) * t}
        />
      ))}

      {width ? (
        <>
          <View style={[styles.car, { left: car.x - 40, top: car.y - 26 }]}>
            <Text style={styles.carText}>Vous</Text>
          </View>

          <Animated.View style={[styles.halo, { left: person.x - 18, top: person.y - 18 }, halo]} />
          <View style={[styles.person, { left: person.x - 18, top: person.y - 18 }]} />
          <Text style={[styles.personLabel, { left: person.x - 50, top: person.y + 22 }]}>{request.passengerName}</Text>
        </>
      ) : null}
    </View>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: driverColors.background },
  content: { padding: spacing.md, gap: spacing.md, paddingBottom: spacing.lg },

  title: { color: driverColors.text, fontSize: driverFont.large, fontFamily: fonts.displayMedium },
  titleHero: {
    color: driverColors.accent,
    fontSize: 88,
    lineHeight: 92,
    fontFamily: fonts.display,
    letterSpacing: -3,
  },
  landmark: { color: driverColors.textSecondary, fontSize: driverFont.large, fontFamily: fonts.text },
  landmarkSide: { color: driverColors.text, fontFamily: fonts.textBold },

  sketch: { borderRadius: radius.lg, backgroundColor: driverColors.surface, overflow: 'hidden' },
  sidewalk: {
    position: 'absolute',
    top: 0,
    bottom: 0,
    width: 26,
    backgroundColor: driverColors.surfaceRaised,
    alignItems: 'center',
    justifyContent: 'center',
  },
  sidewalkText: {
    color: driverColors.textSecondary,
    fontSize: 11,
    fontFamily: fonts.textBold,
    letterSpacing: 2,
    width: 120,
    textAlign: 'center',
    transform: [{ rotate: '-90deg' }],
  },
  dot: { position: 'absolute', width: 8, height: 8, borderRadius: 4, backgroundColor: driverColors.accent },
  car: {
    position: 'absolute',
    width: 80,
    height: 52,
    borderRadius: 14,
    backgroundColor: driverColors.ice,
    alignItems: 'center',
    justifyContent: 'center',
  },
  carText: { color: driverColors.onAccent, fontSize: driverFont.label, fontFamily: fonts.textBold },
  halo: { position: 'absolute', width: 36, height: 36, borderRadius: 18, backgroundColor: driverColors.accent },
  person: {
    position: 'absolute',
    width: 36,
    height: 36,
    borderRadius: 18,
    backgroundColor: driverColors.accent,
    borderWidth: 4,
    borderColor: driverColors.background,
  },
  personLabel: {
    position: 'absolute',
    width: 100,
    textAlign: 'center',
    color: driverColors.text,
    fontSize: driverFont.label,
    fontFamily: fonts.textBold,
  },

  codeCard: {
    paddingVertical: spacing.md,
    paddingHorizontal: spacing.lg,
    borderRadius: radius.lg,
    backgroundColor: driverColors.ice,
  },
  codeLabel: { color: driverColors.onAccent, fontSize: 15, fontFamily: fonts.textBold, letterSpacing: 2 },
  codeWord: { color: driverColors.onAccent, fontSize: 52, fontFamily: fonts.display, letterSpacing: -1 },

  card: { padding: spacing.md, borderRadius: radius.lg, backgroundColor: driverColors.surface, gap: spacing.sm },
  cardLabel: {
    color: driverColors.textSecondary,
    fontSize: 15,
    fontFamily: fonts.textBold,
    letterSpacing: 1.2,
    textTransform: 'uppercase',
  },
  checksHeader: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' },
  counter: { color: driverColors.accent, fontSize: driverFont.body, fontFamily: fonts.display },

  check: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: spacing.md,
    minHeight: MIN_TOUCH,
    borderRadius: radius.md,
    paddingHorizontal: spacing.xs,
  },
  checkPressed: { backgroundColor: driverColors.surfaceRaised },
  box: {
    width: 40,
    height: 40,
    borderRadius: 10,
    borderWidth: 3,
    borderColor: driverColors.textSecondary,
    alignItems: 'center',
    justifyContent: 'center',
  },
  boxOn: { backgroundColor: driverColors.accent, borderColor: driverColors.accent },
  tick: { color: driverColors.onAccent, fontSize: 24, fontFamily: fonts.display, lineHeight: 28 },
  checkText: { flex: 1, color: driverColors.text, fontSize: driverFont.body, fontFamily: fonts.text },
  checkTextOn: { color: driverColors.textSecondary },

  button: {
    minHeight: DRIVER_BUTTON_HEIGHT,
    borderRadius: radius.lg,
    alignItems: 'center',
    justifyContent: 'center',
    paddingHorizontal: spacing.md,
  },
  buttonText: { fontSize: driverFont.large, fontFamily: fonts.display, textAlign: 'center' },
  ring: { borderWidth: 2, borderColor: driverColors.accent, backgroundColor: driverColors.surfaceRaised },
  ringText: { color: driverColors.accent },
  startButton: { borderWidth: 2 },
  startHint: { color: driverColors.textSecondary, fontSize: driverFont.label, fontFamily: fonts.text },

  startedBanner: {
    padding: spacing.md,
    borderRadius: radius.lg,
    backgroundColor: driverColors.surfaceRaised,
    borderLeftWidth: 6,
    borderLeftColor: driverColors.success,
  },
  startedTitle: { color: driverColors.success, fontSize: driverFont.large, fontFamily: fonts.display },
  startedText: { color: driverColors.text, fontSize: driverFont.body, fontFamily: fonts.text },

  actions: {
    paddingHorizontal: spacing.md,
    paddingTop: spacing.md,
    backgroundColor: driverColors.background,
  },
});
