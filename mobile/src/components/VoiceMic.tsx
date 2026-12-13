/**
 * Le micro de Rafik, au centre de la surface vocale, avec la vague de voix de part et d'autre.
 * Ce n'est PAS un bouton : tout l'écran sert à parler (components/VoiceSurface.tsx). Le micro montre l'état,
 * pour les personnes malvoyantes et les proches ; le lecteur d'écran, lui, entend l'état dans le libellé.
 *
 * - repos       : micro cyan, immobile, fin anneau ;
 * - écoute      : le micro passe au corail (glissement de couleur), son halo grandit avec la VOIX réelle ;
 * - Rafik parle : micro cyan, vague cyan ;
 * - réflexion   : micro sombre qui respire lentement, lueur sur la vague.
 * Appui : enfoncement à ressort. « Réduire les animations » : couleurs seulement, aucune boucle.
 */

import { useEffect } from 'react';
import { StyleSheet, View } from 'react-native';
import Animated, {
  cancelAnimation,
  Easing,
  interpolateColor,
  useAnimatedReaction,
  useAnimatedStyle,
  useReducedMotion,
  useSharedValue,
  withRepeat,
  withSequence,
  withSpring,
  withTiming,
} from 'react-native-reanimated';

import { MicGlyph } from '@/components/MicGlyph';
import { AppText } from '@/components/ui/AppText';
import { type VoiceMode, VoiceWave } from '@/components/VoiceWave';
import { colors, fonts, fontSize, motion, spacing } from '@/theme';
import { micLevel } from '@/voice/level';

export type { VoiceMode } from '@/components/VoiceWave';

export const MIC_BUTTON = 112;
const HALO = MIC_BUTTON + 28;
const WAVE_GAP = HALO + 12;

type Props = {
  mode: VoiceMode;
  /** État en mots, sous le micro (« Je vous écoute »). */
  text: string;
  pressed: boolean;
};

export function VoiceMic({ mode, text, pressed: isPressed }: Props) {
  const reduceMotion = useReducedMotion();

  const pressed = useSharedValue(0);
  const listen = useSharedValue(0);
  const think = useSharedValue(0);
  const breath = useSharedValue(0);
  const level = useSharedValue(0);

  useEffect(() => {
    pressed.set(isPressed ? withSpring(1, motion.snappy) : withSpring(0, motion.spring));
  }, [isPressed, pressed]);

  useEffect(() => {
    listen.set(withTiming(mode === 'listening' ? 1 : 0, { duration: motion.duration.base }));
    think.set(withTiming(mode === 'thinking' ? 1 : 0, { duration: motion.duration.base }));
    if (mode === 'thinking' && !reduceMotion) {
      breath.set(
        withRepeat(
          withSequence(
            withTiming(1, { duration: 900, easing: Easing.inOut(Easing.sin) }),
            withTiming(0, { duration: 900, easing: Easing.inOut(Easing.sin) }),
          ),
          -1,
        ),
      );
    } else {
      cancelAnimation(breath);
      breath.set(withTiming(0, { duration: motion.duration.fast }));
    }
    return () => cancelAnimation(breath);
  }, [mode, reduceMotion, listen, think, breath]);

  // Halo : suit la voix réelle, lissée.
  useAnimatedReaction(
    () => micLevel.get(),
    (v) => level.set(withSpring(v, { damping: 14, stiffness: 190, mass: 0.6 })),
  );

  const button = useAnimatedStyle(() => {
    const base = interpolateColor(think.get(), [0, 1], [colors.accent, colors.surfacePressed]);
    return {
      backgroundColor: interpolateColor(listen.get(), [0, 1], [base, colors.danger]),
      transform: [{ scale: (1 - pressed.get() * (1 - motion.pressScale)) * (1 + breath.get() * 0.05) }],
    };
  });

  const halo = useAnimatedStyle(() => {
    const l = listen.get();
    const v = reduceMotion ? 0 : level.get();
    return {
      borderColor: interpolateColor(l, [0, 1], [colors.ocean, colors.danger]),
      opacity: 0.45 + 0.45 * l * Math.min(1, v * 1.4),
      transform: [{ scale: 1 + l * v * 0.28 }],
    };
  });

  return (
    <View style={styles.zone} accessibilityElementsHidden importantForAccessibility="no-hide-descendants">
      <View style={styles.stage}>
        <View style={StyleSheet.absoluteFill}>
          <View style={styles.center}>
            <VoiceWave mode={mode} gap={WAVE_GAP} />
          </View>
        </View>
        <Animated.View style={[styles.halo, halo]} />
        <Animated.View style={[styles.button, button]}>
          <MicGlyph size={50} color={mode === 'thinking' ? colors.ice : colors.background} />
        </Animated.View>
      </View>
      <AppText style={styles.state}>{text}</AppText>
    </View>
  );
}

const styles = StyleSheet.create({
  zone: { alignItems: 'center', gap: spacing.sm },
  stage: { width: '100%', height: HALO + 24, alignItems: 'center', justifyContent: 'center' },
  center: { flex: 1, alignItems: 'center', justifyContent: 'center' },
  halo: {
    position: 'absolute',
    width: HALO,
    height: HALO,
    borderRadius: HALO / 2,
    borderWidth: 3,
  },
  button: {
    width: MIC_BUTTON,
    height: MIC_BUTTON,
    borderRadius: MIC_BUTTON / 2,
    alignItems: 'center',
    justifyContent: 'center',
    shadowColor: colors.accent,
    shadowOpacity: 0.45,
    shadowRadius: 24,
    shadowOffset: { width: 0, height: 0 },
    elevation: 8,
  },
  state: {
    fontFamily: fonts.displayMedium,
    fontSize: fontSize.small,
    letterSpacing: 1.2,
    textTransform: 'uppercase',
    color: colors.textSecondary,
  },
});
