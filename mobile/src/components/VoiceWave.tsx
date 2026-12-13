/**
 * La vague de voix, de part et d'autre du micro : des barres arrondies, comme un message vocal.
 *
 * - écoute   (corail) : la hauteur suit le VRAI niveau du micro (src/voice/level.ts), lissé par un ressort ;
 *              la crête part du micro vers l'extérieur : « votre voix sort, je la capte » ;
 * - Rafik parle (cyan) : même mouvement, amplitude simulée (la synthèse ne donne pas de niveau), seulement
 *              pendant qu'il parle ;
 * - réflexion (glace) : barres basses, une lueur les balaie du micro vers l'extérieur : « je travaille » ;
 * - repos     : de petits points immobiles. Rien ne bouge sans raison.
 *
 * Tout tourne sur le fil graphique (Reanimated) : une horloge partagée, et chaque barre calcule sa hauteur
 * (transform scaleY) et son opacité. Aucune mise à jour React pendant l'animation.
 * « Réduire les animations » : pas d'horloge ; les barres montrent seulement le niveau, sans onduler.
 */

import { useEffect } from 'react';
import { StyleSheet, View } from 'react-native';
import Animated, {
  cancelAnimation,
  Easing,
  type SharedValue,
  useAnimatedReaction,
  useAnimatedStyle,
  useReducedMotion,
  useSharedValue,
  withRepeat,
  withSpring,
  withTiming,
} from 'react-native-reanimated';

import { colors, motion } from '@/theme';
import { micLevel } from '@/voice/level';

export type VoiceMode = 'idle' | 'listening' | 'speaking' | 'thinking';

const MODE_CODE: Record<VoiceMode, number> = { idle: 0, listening: 1, speaking: 2, thinking: 3 };
const COLOR: Record<VoiceMode, string> = {
  idle: colors.textSecondary,
  listening: colors.danger,
  speaking: colors.accent,
  thinking: colors.ice,
};

export const WAVE = {
  barsPerSide: 9,
  barWidth: 5,
  barGap: 5,
  barHeight: 64,
  /** Durée d'un cycle de l'onde (ms). */
  cycleMs: 1400,
  /** Hauteur minimale (fraction) : la barre devient un point. */
  minScale: 0.1,
} as const;

/** Amplitude visée hors écoute (l'écoute suit le micro). */
const TARGET_AMP: Record<VoiceMode, number> = { idle: 0, listening: 0, speaking: 0.62, thinking: 0.2 };
/** Ressort du niveau du micro : assez vif pour suivre une syllabe, assez amorti pour ne pas trembler. */
const LEVEL_SPRING = { damping: 14, stiffness: 190, mass: 0.6 };

type BarProps = {
  d: number;
  color: string;
  clock: SharedValue<number>;
  amp: SharedValue<number>;
  mode: SharedValue<number>;
  still: boolean;
};

function Bar({ d, color, clock, amp, mode, still }: BarProps) {
  const last = WAVE.barsPerSide - 1;
  const pos = d / last; // 0 contre le micro, 1 au bout
  const envelope = 1 - 0.65 * pos; // plus haut près du micro

  const style = useAnimatedStyle(() => {
    const t = clock.get();
    const m = mode.get();
    const a = amp.get();
    if (m === 3) {
      // Réflexion : une lueur file du micro vers l'extérieur.
      let x = t - pos * 0.7;
      x -= Math.floor(x);
      const glow = x < 0.3 ? Math.sin((Math.PI * x) / 0.3) : 0;
      return {
        opacity: still ? 0.6 : 0.3 + 0.7 * glow,
        transform: [{ scaleY: WAVE.minScale + (still ? 0.1 : 0.12 + 0.22 * glow) }],
      };
    }
    // L'onde se déplace vers l'extérieur : la phase dépend de la distance au micro moins le temps.
    const wave = still ? 1 : 0.55 + 0.45 * Math.sin(2 * Math.PI * (pos * 0.9 - t));
    const h = WAVE.minScale + (1 - WAVE.minScale) * Math.min(1, a * envelope * wave);
    return {
      opacity: m === 0 ? 0.45 : 0.55 + 0.45 * Math.min(1, a * 1.6),
      transform: [{ scaleY: h }],
    };
  });

  return <Animated.View style={[styles.bar, { backgroundColor: color }, style]} />;
}

type Props = {
  mode: VoiceMode;
  /** Espace laissé au centre pour le micro (px). */
  gap: number;
};

export function VoiceWave({ mode, gap }: Props) {
  const reduceMotion = useReducedMotion();
  const clock = useSharedValue(0);
  const amp = useSharedValue(0);
  const modeCode = useSharedValue(MODE_CODE[mode]);

  // Horloge de l'onde : elle ne tourne que quand il y a quelque chose à montrer.
  useEffect(() => {
    modeCode.set(MODE_CODE[mode]);
    if (mode !== 'idle' && !reduceMotion) {
      clock.set(0);
      clock.set(withRepeat(withTiming(1, { duration: WAVE.cycleMs, easing: Easing.linear }), -1, false));
    } else {
      cancelAnimation(clock);
      clock.set(0);
    }
    if (mode === 'listening') amp.set(withSpring(micLevel.get(), LEVEL_SPRING));
    else amp.set(withSpring(TARGET_AMP[mode], motion.spring));
    return () => cancelAnimation(clock);
  }, [mode, reduceMotion, clock, amp, modeCode]);

  // En écoute : l'amplitude suit le micro (lissée).
  useAnimatedReaction(
    () => micLevel.get(),
    (level) => {
      if (modeCode.get() === 1) amp.set(withSpring(level, LEVEL_SPRING));
    },
  );

  const color = COLOR[mode];
  const still = reduceMotion;
  const side = (reverse: boolean) => {
    const ds = Array.from({ length: WAVE.barsPerSide }, (_, i) => i);
    return (reverse ? ds.reverse() : ds).map((d) => (
      <Bar key={d} d={d} color={color} clock={clock} amp={amp} mode={modeCode} still={still} />
    ));
  };

  return (
    <View style={styles.row} pointerEvents="none" accessibilityElementsHidden importantForAccessibility="no-hide-descendants">
      <View style={styles.side}>{side(true)}</View>
      <View style={{ width: gap }} />
      <View style={styles.side}>{side(false)}</View>
    </View>
  );
}

const styles = StyleSheet.create({
  row: { flexDirection: 'row', alignItems: 'center', justifyContent: 'center' },
  side: { flexDirection: 'row', alignItems: 'center', gap: WAVE.barGap },
  bar: { width: WAVE.barWidth, height: WAVE.barHeight, borderRadius: WAVE.barWidth / 2 },
});
