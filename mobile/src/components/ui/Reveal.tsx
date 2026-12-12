/**
 * Entrée d'un bloc à l'ouverture d'un écran : léger glissement vers le haut + fondu, en cascade (index × 50 ms).
 * Ce que ça explique : l'ordre de lecture (titre, puis infos, puis actions), le même que celui du lecteur d'écran.
 * « Réduire les animations » : simple fondu, sans déplacement.
 */

import type { ReactNode } from 'react';
import type { StyleProp, ViewStyle } from 'react-native';
import Animated, { FadeIn, FadeInDown, useReducedMotion } from 'react-native-reanimated';

import { motion } from '@/theme';

export function Reveal({ index = 0, children, style }: { index?: number; children: ReactNode; style?: StyleProp<ViewStyle> }) {
  const reduceMotion = useReducedMotion();
  const delay = Math.min(index, 8) * motion.stagger;
  const entering = reduceMotion
    ? FadeIn.duration(motion.duration.fast).delay(delay)
    : FadeInDown.springify().damping(motion.spring.damping).stiffness(motion.spring.stiffness).delay(delay);
  return (
    <Animated.View entering={entering} style={style}>
      {children}
    </Animated.View>
  );
}
