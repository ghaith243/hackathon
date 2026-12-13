/**
 * Message court en haut de l'écran du proche (« Démo : appel simulé », « Merci, c'est noté »), qui disparaît seul
 * après 3,5 s. Il glisse depuis le haut avec un ressort et repart en fondu.
 *
 * Le proche est voyant : pas de voix automatique. Le message est seulement annoncé au lecteur d'écran s'il est actif
 * (announceForAccessibility), pour ne jamais parler à voix haute en public.
 */

import { useEffect } from 'react';
import { AccessibilityInfo, Platform, StyleSheet, Text } from 'react-native';
import Animated, { FadeInUp, FadeOut, useReducedMotion } from 'react-native-reanimated';

import { contactColors, contactFont, fonts, motion, radius, spacing } from './theme';

const VISIBLE_MS = 3500;

export function Notice({ message, onHide }: { message: string; onHide: () => void }) {
  const reduceMotion = useReducedMotion();

  useEffect(() => {
    if (Platform.OS !== 'web') AccessibilityInfo.announceForAccessibility(message);
    const timer = setTimeout(onHide, VISIBLE_MS);
    return () => clearTimeout(timer);
  }, [message, onHide]);

  return (
    <Animated.View
      key={message}
      entering={
        reduceMotion
          ? undefined
          : FadeInUp.springify().damping(motion.spring.damping).stiffness(motion.spring.stiffness)
      }
      exiting={FadeOut.duration(motion.duration.fast)}
      style={styles.notice}
      accessibilityRole="alert"
      accessibilityLiveRegion="polite">
      <Text style={styles.text}>{message}</Text>
    </Animated.View>
  );
}

const styles = StyleSheet.create({
  notice: {
    position: 'absolute',
    top: spacing.sm,
    left: spacing.md,
    right: spacing.md,
    zIndex: 10,
    paddingVertical: spacing.md,
    paddingHorizontal: spacing.md,
    borderRadius: radius.md,
    backgroundColor: contactColors.ice,
  },
  text: { color: contactColors.onAccent, fontSize: contactFont.body, fontFamily: fonts.textBold },
});
