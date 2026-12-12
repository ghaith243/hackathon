/**
 * Zone appuyable qui s'enfonce légèrement (ressort) : le mouvement confirme l'appui pour qui voit un peu,
 * la vibration (appelée par l'écran) pour qui ne voit pas. Animation sur le fil d'interface (Reanimated).
 * « Réduire les animations » activé : pas d'échelle, seulement une légère baisse d'opacité.
 *
 * Toutes les props d'accessibilité sont transmises telles quelles au Pressable.
 */

import { Pressable, type PressableProps, type StyleProp, type ViewStyle } from 'react-native';
import Animated, { useAnimatedStyle, useReducedMotion, useSharedValue, withSpring } from 'react-native-reanimated';

import { motion } from '@/theme';

type Props = Omit<PressableProps, 'style'> & { style?: StyleProp<ViewStyle> };

export function PressableScale({ style, onPressIn, onPressOut, children, ...props }: Props) {
  const reduceMotion = useReducedMotion();
  const pressed = useSharedValue(0);

  const animated = useAnimatedStyle(() =>
    reduceMotion
      ? { opacity: 1 - pressed.value * 0.15 }
      : { transform: [{ scale: 1 - pressed.value * (1 - motion.pressScale) }] },
  );

  return (
    <Pressable
      {...props}
      onPressIn={(e) => {
        pressed.value = withSpring(1, motion.snappy);
        onPressIn?.(e);
      }}
      onPressOut={(e) => {
        pressed.value = withSpring(0, motion.spring);
        onPressOut?.(e);
      }}>
      {(state) => (
        <Animated.View style={[style, animated]}>
          {typeof children === 'function' ? children(state) : children}
        </Animated.View>
      )}
    </Pressable>
  );
}
