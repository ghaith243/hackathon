/**
 * Mouvements de l'espace chauffeur. Chacun explique quelque chose, aucun ne décore :
 * - RafikVoiceBar : la vague du passager, en petit, qui ondule quand Rafik parle → « écoutez, pas besoin de lire » ;
 * - CountUp : le gain monte jusqu'à sa valeur → l'œil se pose sur le chiffre qui compte ;
 * - BreathingHalo : un halo respire derrière l'action attendue → « c'est ici qu'on appuie » ;
 * - ProgressBar : la progression de la liste à cocher se remplit avec un ressort → « il reste N étapes ».
 *
 * Tout tourne sur le fil d'interface (Reanimated). « Réduire les animations » : valeurs finales directes, pas de
 * boucle, pas de déplacement.
 */

import { useEffect, useState } from 'react';
import { StyleSheet, Text, TextInput, View, type StyleProp, type TextStyle } from 'react-native';
import Animated, {
  cancelAnimation,
  Easing,
  useAnimatedProps,
  useAnimatedStyle,
  useReducedMotion,
  useSharedValue,
  withRepeat,
  withSpring,
  withTiming,
} from 'react-native-reanimated';

import { VoiceWave } from '@/components/VoiceWave';
import { isRafikSpeaking, onRafikSpeaking } from '@/voice/level';

import { driverColors, fonts, motion, radius, spacing } from './theme';

/** Rafik est-il en train de parler ? (haut-parleur unique de l'app) */
export function useRafikSpeaking(): boolean {
  const [speaking, setSpeaking] = useState(isRafikSpeaking());
  useEffect(() => onRafikSpeaking(setSpeaking), []);
  return speaking;
}

/**
 * Bandeau « Rafik parle » : la même vague que chez le passager, réduite. Décor pour le lecteur d'écran.
 * `compact` : la vague seule, sans l'étiquette (rangée déjà chargée).
 */
export function RafikVoiceBar({ compact = false }: { compact?: boolean }) {
  const speaking = useRafikSpeaking();
  return (
    <View style={styles.voiceBar} accessibilityElementsHidden importantForAccessibility="no-hide-descendants">
      <View style={styles.waveBox}>
        <View style={styles.waveScale}>
          <VoiceWave mode={speaking ? 'speaking' : 'idle'} gap={8} />
        </View>
      </View>
      {compact ? null : (
        <Text style={[styles.voiceLabel, speaking && styles.voiceLabelOn]}>{speaking ? 'RAFIK PARLE' : 'RAFIK'}</Text>
      )}
    </View>
  );
}

const AnimatedTextInput = Animated.createAnimatedComponent(TextInput);

/**
 * Nombre qui monte de 0 à `value` en 700 ms (courbe qui ralentit à l'arrivée). Le texte est poussé par le fil
 * d'interface dans un TextInput non éditable, sans rendu React à chaque image.
 * Masqué au lecteur d'écran : le bloc parent porte l'étiquette avec la valeur finale.
 */
export function CountUp({
  value,
  format,
  style,
}: {
  value: number;
  format: (n: number) => string;
  style?: StyleProp<TextStyle>;
}) {
  const reduceMotion = useReducedMotion();
  const shown = useSharedValue(reduceMotion ? value : 0);
  const decimals = 3;

  useEffect(() => {
    if (reduceMotion) shown.set(value);
    else shown.set(withTiming(value, { duration: 700, easing: Easing.out(Easing.cubic) }));
    return () => cancelAnimation(shown);
  }, [value, reduceMotion, shown]);

  const animatedProps = useAnimatedProps(() => {
    const text = `${shown.get().toFixed(decimals).replace('.', ',')} DT`;
    return { text, defaultValue: text } as object;
  });

  return (
    <AnimatedTextInput
      editable={false}
      underlineColorAndroid="transparent"
      defaultValue={format(reduceMotion ? value : 0)}
      animatedProps={animatedProps}
      style={[styles.countUp, style]}
      accessibilityElementsHidden
      importantForAccessibility="no"
    />
  );
}

/** Halo qui respire derrière un bouton (agrandissement + fondu, 1,8 s). Arrêté si `active` est faux. */
export function BreathingHalo({ active, borderRadius = radius.lg }: { active: boolean; borderRadius?: number }) {
  const reduceMotion = useReducedMotion();
  const t = useSharedValue(0);

  useEffect(() => {
    if (active && !reduceMotion) {
      t.set(withRepeat(withTiming(1, { duration: 1800, easing: Easing.out(Easing.quad) }), -1, false));
    } else {
      cancelAnimation(t);
      t.set(0);
    }
    return () => cancelAnimation(t);
  }, [active, reduceMotion, t]);

  const style = useAnimatedStyle(() => ({
    opacity: active && !reduceMotion ? 0.45 * (1 - t.get()) : 0,
    transform: [{ scaleX: 1 + t.get() * 0.08 }, { scaleY: 1 + t.get() * 0.3 }],
  }));

  return <Animated.View pointerEvents="none" style={[StyleSheet.absoluteFill, styles.halo, { borderRadius }, style]} />;
}

/** Barre de progression (0 → 1) : se remplit depuis la gauche avec un ressort. */
export function ProgressBar({ value }: { value: number }) {
  const reduceMotion = useReducedMotion();
  const progress = useSharedValue(value);

  useEffect(() => {
    progress.set(reduceMotion ? value : withSpring(value, motion.spring));
  }, [value, reduceMotion, progress]);

  const fill = useAnimatedStyle(() => ({ transform: [{ scaleX: Math.max(progress.get(), 0.0001) }] }));

  return (
    <View style={styles.track} accessibilityElementsHidden importantForAccessibility="no-hide-descendants">
      <Animated.View style={[styles.fill, fill]} />
    </View>
  );
}

const styles = StyleSheet.create({
  voiceBar: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: spacing.sm,
    height: 40,
  },
  waveBox: { width: 120, height: 40, overflow: 'hidden', alignItems: 'center', justifyContent: 'center' },
  // La vague du passager (64 px de haut, 9 barres de chaque côté) réduite de moitié.
  waveScale: { transform: [{ scale: 0.5 }] },
  voiceLabel: { color: driverColors.textSecondary, fontSize: 14, fontFamily: fonts.textBold, letterSpacing: 2 },
  voiceLabelOn: { color: driverColors.accent },

  countUp: { padding: 0, margin: 0, borderWidth: 0 },

  halo: { backgroundColor: driverColors.accent },

  track: {
    height: 8,
    borderRadius: radius.pill,
    backgroundColor: driverColors.background,
    overflow: 'hidden',
  },
  fill: {
    height: '100%',
    width: '100%',
    borderRadius: radius.pill,
    backgroundColor: driverColors.accent,
    transformOrigin: 'left',
  },
});
