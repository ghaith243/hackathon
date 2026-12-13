/**
 * L'orbe de Rafik (220 px), au centre de la surface vocale. Ce n'est PAS un bouton : tout l'écran sert à parler
 * (components/VoiceSurface.tsx). L'orbe montre seulement l'état, pour les personnes malvoyantes et les proches :
 * - écoute   : deux ondes partent de l'orbe en boucle et le bord devient corail (« je capte votre voix ») ;
 * - réflexion : le bouton respire lentement (« je travaille, rien n'est perdu ») ;
 * - repos    : immobile. Un bouton qui bouge sans raison distrait et fatigue.
 * Appui : léger enfoncement (ressort). « Réduire les animations » : aucune boucle, seules les couleurs changent.
 *
 * L'état est aussi dans le libellé d'accessibilité : l'animation n'est jamais le seul indice.
 */

import { useEffect } from 'react';
import { StyleSheet, View } from 'react-native';
import Animated, {
  cancelAnimation,
  Easing,
  interpolate,
  useAnimatedStyle,
  useReducedMotion,
  useSharedValue,
  withDelay,
  withRepeat,
  withSequence,
  withSpring,
  withTiming,
} from 'react-native-reanimated';

import { AppText } from '@/components/ui/AppText';
import { colors, fonts, fontSize, MIC_SIZE, motion } from '@/theme';

export type MicMode = 'idle' | 'listening' | 'thinking';

type Props = { mode: MicMode; text: string; pressed: boolean };

const WAVE_MS = 1400;

function useWave(active: boolean, delayMs: number) {
  const v = useSharedValue(0);
  useEffect(() => {
    if (active) {
      v.value = 0;
      v.value = withDelay(delayMs, withRepeat(withTiming(1, { duration: WAVE_MS, easing: Easing.out(Easing.quad) }), -1));
    } else {
      cancelAnimation(v);
      v.value = withTiming(0, { duration: motion.duration.fast });
    }
    return () => cancelAnimation(v);
  }, [active, delayMs, v]);
  return useAnimatedStyle(() => ({
    opacity: interpolate(v.value, [0, 0.15, 1], [0, 0.6, 0]),
    transform: [{ scale: interpolate(v.value, [0, 1], [1, 1.45]) }],
  }));
}

export function VoiceOrb({ mode, text, pressed: isPressed }: Props) {
  const reduceMotion = useReducedMotion();
  const listening = mode === 'listening' && !reduceMotion;
  const wave1 = useWave(listening, 0);
  const wave2 = useWave(listening, WAVE_MS / 2);

  const pressed = useSharedValue(0);
  useEffect(() => {
    pressed.value = isPressed ? withSpring(1, motion.snappy) : withSpring(0, motion.spring);
  }, [isPressed, pressed]);
  const breath = useSharedValue(0);
  useEffect(() => {
    if (mode === 'thinking' && !reduceMotion) {
      breath.value = withRepeat(
        withSequence(withTiming(1, { duration: 900, easing: Easing.inOut(Easing.sin) }), withTiming(0, { duration: 900 })),
        -1,
      );
    } else {
      cancelAnimation(breath);
      breath.value = withTiming(0, { duration: motion.duration.fast });
    }
    return () => cancelAnimation(breath);
  }, [mode, reduceMotion, breath]);

  const body = useAnimatedStyle(() => ({
    transform: [{ scale: (1 - pressed.value * (1 - motion.pressScale)) * (1 + breath.value * 0.04) }],
  }));

  return (
    <View style={styles.zone} importantForAccessibility="no-hide-descendants" accessibilityElementsHidden>
      <Animated.View style={[styles.wave, wave1]} />
      <Animated.View style={[styles.wave, wave2]} />
      <Animated.View style={[styles.mic, mode === 'listening' && styles.micListening, body]}>
        <AppText style={styles.text}>{text}</AppText>
      </Animated.View>
    </View>
  );
}

const styles = StyleSheet.create({
  zone: { width: MIC_SIZE * 1.5, height: MIC_SIZE * 1.5, alignItems: 'center', justifyContent: 'center' },
  wave: {
    position: 'absolute',
    width: MIC_SIZE,
    height: MIC_SIZE,
    borderRadius: MIC_SIZE / 2,
    borderWidth: 6,
    borderColor: colors.ocean,
  },
  mic: {
    width: MIC_SIZE,
    height: MIC_SIZE,
    borderRadius: MIC_SIZE / 2,
    backgroundColor: colors.accent,
    alignItems: 'center',
    justifyContent: 'center',
    borderWidth: 6,
    borderColor: colors.ice,
  },
  // En écoute : bord corail épais, un indice qui ne dépend pas du mouvement.
  micListening: { borderColor: colors.danger, borderWidth: 10 },
  text: {
    fontFamily: fonts.display,
    fontSize: fontSize.large,
    lineHeight: fontSize.large * 1.15,
    letterSpacing: -0.5,
    color: colors.onAccent,
    textAlign: 'center',
  },
});
