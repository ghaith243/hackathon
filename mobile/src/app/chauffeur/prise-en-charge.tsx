/**
 * Chauffeur (E-01) : prise en charge de la passagère, avec des données EN DUR (src/chauffeur/demo.ts).
 *
 * - Distance et repère en très grand, dits à voix haute à l'ouverture.
 * - Un schéma simple, sans carte : la voiture, la passagère du bon côté, la distance entre les deux.
 *   Une carte demanderait de la lire en conduisant ; le schéma se comprend d'un coup d'œil.
 * - « Faire sonner son téléphone » : simulé à cette étape (vibration + annonce), branché au serveur en E-03.
 * - Liste à cocher (présentation, code, installation) : « Démarrer la course » reste désactivé tant que les trois
 *   cases ne sont pas cochées. Une règle simple, pas une IA : on ne part pas sans avoir fait les trois gestes.
 */

import { useEffect, useState } from 'react';
import { type LayoutChangeEvent, Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';
import Animated, {
  FadeInDown,
  useAnimatedStyle,
  useReducedMotion,
  useSharedValue,
  withRepeat,
  withTiming,
  ZoomIn,
} from 'react-native-reanimated';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { announce, stopSpeaking } from '@/a11y/announce';
import * as haptics from '@/a11y/haptics';
import { DEMO_REQUEST, formatDistance } from '@/chauffeur/demo';
import { DRIVER_BUTTON_HEIGHT, driverColors, driverFont, fonts, motion, radius, spacing } from '@/chauffeur/theme';
import { PressableScale } from '@/components/ui/PressableScale';
import { Reveal } from '@/components/ui/Reveal';
import { MIN_TOUCH } from '@/theme';

const request = DEMO_REQUEST;

const CHECKS = [
  { id: 'presented', label: 'Je me suis présenté' },
  { id: 'code', label: `J’ai dit le code «\u00a0${request.codeWord}\u00a0»` },
  { id: 'seated', label: 'La passagère est installée' },
] as const;
type CheckId = (typeof CHECKS)[number]['id'];

export default function DriverPickupScreen() {
  const insets = useSafeAreaInsets();
  const [checked, setChecked] = useState<Record<CheckId, boolean>>({ presented: false, code: false, seated: false });
  const [started, setStarted] = useState(false);
  const allChecked = CHECKS.every((c) => checked[c.id]);

  useEffect(() => {
    // Mis à la suite de « Course acceptée » (pas d'interruption) : rien n'est coupé en plein milieu.
    announce(
      `${request.passengerName} est à ${request.closeDistanceM} mètres, ${request.pickupLandmark}, à votre ${request.side}. ` +
        `Annoncez-vous, dites le code ${request.codeWord}, puis proposez votre bras.`,
    );
    return () => stopSpeaking();
  }, []);

  const ring = () => {
    haptics.confirmation();
    // Démo honnête : rien n'est envoyé au téléphone de la passagère avant E-03.
    announce("Démo : sonnerie simulée sur le téléphone de la passagère.", { interrupt: true });
  };

  const toggle = (id: CheckId, label: string) => {
    const next = { ...checked, [id]: !checked[id] };
    setChecked(next);
    haptics.tap();
    const ready = CHECKS.every((c) => next[c.id]);
    announce(
      `${label} : ${next[id] ? 'coché' : 'non coché'}.` + (ready ? ' Tout est prêt, vous pouvez démarrer la course.' : ''),
      { interrupt: true },
    );
  };

  const start = () => {
    if (!allChecked || started) return;
    haptics.confirmation();
    setStarted(true);
    announce(`Course démarrée. Direction ${request.destination}. Bonne route.`, { interrupt: true });
  };

  return (
    <View style={styles.screen}>
      <ScrollView contentContainerStyle={styles.content}>
        <Reveal index={0}>
          <Text
            style={styles.title}
            accessibilityRole="header"
            accessibilityLabel={`${request.passengerName} est à ${request.closeDistanceM} mètres`}>
            {request.passengerName} est à <Text style={styles.titleAccent}>{formatDistance(request.closeDistanceM)}</Text>
          </Text>
          <Text style={styles.landmark}>
            {capitalize(request.pickupLandmark)}, à votre {request.side}
          </Text>
        </Reveal>

        <Reveal index={1}>
          <PositionSketch />
        </Reveal>

        <Reveal index={2}>
          <PressableScale
            onPress={ring}
            accessibilityRole="button"
            accessibilityLabel="Faire sonner le téléphone de la passagère"
            accessibilityHint="Démo : la sonnerie est simulée pour l’instant"
            style={[styles.button, styles.ring]}>
            <Text style={[styles.buttonText, styles.ringText]}>Faire sonner son téléphone</Text>
          </PressableScale>
        </Reveal>

        <Reveal index={3}>
          <View style={styles.card}>
            <Text style={styles.cardLabel} accessibilityRole="header">
              Avant de démarrer
            </Text>
            {CHECKS.map((c) => (
              <CheckRow key={c.id} label={c.label} checked={checked[c.id]} onToggle={() => toggle(c.id, c.label)} />
            ))}
          </View>
        </Reveal>

        {started ? (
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
        <PressableScale
          onPress={start}
          disabled={!allChecked || started}
          accessibilityRole="button"
          accessibilityLabel="Démarrer la course"
          accessibilityHint={allChecked ? undefined : 'Cochez d’abord les trois étapes'}
          accessibilityState={{ disabled: !allChecked || started }}
          style={[styles.button, allChecked && !started ? styles.startOn : styles.startOff]}>
          <Text style={[styles.buttonText, allChecked && !started ? styles.startOnText : styles.startOffText]}>
            {started ? 'Course en cours' : 'Démarrer la course'}
          </Text>
        </PressableScale>
      </View>
    </View>
  );
}

function capitalize(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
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

/**
 * Schéma sans carte : la voiture en bas à gauche, la passagère en haut du côté indiqué, des points entre les deux
 * et la distance au milieu. Le point de la passagère « respire » pour attirer l'œil (fixe si animations réduites).
 * Pour le lecteur d'écran, tout le schéma se résume en une phrase.
 */
function PositionSketch() {
  const reduceMotion = useReducedMotion();
  const [width, setWidth] = useState(0);
  const pulse = useSharedValue(0);

  useEffect(() => {
    if (reduceMotion) return;
    pulse.set(withRepeat(withTiming(1, { duration: 1400 }), -1, false));
  }, [pulse, reduceMotion]);

  const halo = useAnimatedStyle(() => ({
    opacity: 0.5 * (1 - pulse.get()),
    transform: [{ scale: 1 + pulse.get() * 1.4 }],
  }));

  const height = 200;
  const onRight = request.side === 'droite';
  const car = { x: onRight ? width * 0.3 : width * 0.7, y: height - 46 };
  const person = { x: onRight ? width - 84 : 84, y: 56 };
  const dots = width ? Array.from({ length: 7 }, (_, i) => (i + 1) / 8) : [];

  return (
    <View
      style={[styles.sketch, { height }]}
      onLayout={(e: LayoutChangeEvent) => setWidth(e.nativeEvent.layout.width)}
      accessible
      accessibilityRole="image"
      accessibilityLabel={`Schéma : ${request.passengerName} est à ${request.closeDistanceM} mètres de la voiture, sur le trottoir à votre ${request.side}.`}>
      {/* Trottoir du côté de la passagère. */}
      <View style={[styles.sidewalk, onRight ? { right: 0 } : { left: 0 }]}>
        <Text style={styles.sidewalkText}>TROTTOIR</Text>
      </View>

      {dots.map((t) => (
        <View
          key={t}
          style={[styles.dot, { left: car.x + (person.x - car.x) * t - 3, top: car.y + (person.y - car.y) * t - 3 }]}
        />
      ))}

      {width ? (
        <>
          <View style={[styles.distanceTag, { left: (car.x + person.x) / 2 - 32, top: (car.y + person.y) / 2 - 18 }]}>
            <Text style={styles.distanceText}>{formatDistance(request.closeDistanceM)}</Text>
          </View>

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

  title: { color: driverColors.text, fontSize: driverFont.title, fontFamily: fonts.display, letterSpacing: -0.5 },
  titleAccent: { color: driverColors.accent, fontSize: driverFont.hero },
  landmark: { marginTop: spacing.xs, color: driverColors.textSecondary, fontSize: driverFont.large, fontFamily: fonts.text },

  sketch: {
    borderRadius: radius.lg,
    backgroundColor: driverColors.surface,
    overflow: 'hidden',
  },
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
  dot: { position: 'absolute', width: 6, height: 6, borderRadius: 3, backgroundColor: driverColors.muted },
  distanceTag: {
    position: 'absolute',
    width: 64,
    height: 36,
    borderRadius: radius.pill,
    backgroundColor: driverColors.background,
    borderWidth: 1,
    borderColor: driverColors.accent,
    alignItems: 'center',
    justifyContent: 'center',
  },
  distanceText: { color: driverColors.accent, fontSize: driverFont.label, fontFamily: fonts.display },
  car: {
    position: 'absolute',
    width: 80,
    height: 52,
    borderRadius: 14,
    backgroundColor: driverColors.text,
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

  card: { padding: spacing.md, borderRadius: radius.lg, backgroundColor: driverColors.surface, gap: spacing.xs },
  cardLabel: { color: driverColors.textSecondary, fontSize: driverFont.label, fontFamily: fonts.textBold },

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
    borderTopWidth: 1,
    borderTopColor: driverColors.surfaceRaised,
    backgroundColor: driverColors.background,
  },
  startOn: { backgroundColor: driverColors.accent },
  startOff: { backgroundColor: driverColors.surface, borderWidth: 2, borderColor: driverColors.muted },
  startOnText: { color: driverColors.onAccent },
  startOffText: { color: driverColors.textSecondary },
});
