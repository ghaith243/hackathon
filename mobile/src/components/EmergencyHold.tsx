/**
 * Bouton d'urgence visible : il faut le MAINTENIR 3 secondes (un frôlement ne déclenche rien).
 * Pendant l'appui, une barre se remplit ; à 3 s, `onFire` (le même `distress` que le code de détresse).
 *
 * Lecteur d'écran : TalkBack et VoiceOver transmettent « toucher deux fois et maintenir » comme un appui long ;
 * la durée réelle de 3 s reste à vérifier sur chaque téléphone. Un simple double-tap ne fait rien d'autre
 * qu'une petite vibration : le bouton n'envoie jamais d'alerte sans l'appui long.
 */

import { Pressable, StyleSheet, View } from 'react-native';
import Animated, {
  cancelAnimation,
  Easing,
  useAnimatedStyle,
  useSharedValue,
  withTiming,
} from 'react-native-reanimated';

import { EMERGENCY_HOLD_MS } from '@/a11y/gestures';
import * as haptics from '@/a11y/haptics';
import { AppText } from '@/components/ui/AppText';
import { colors, fonts, fontSize, MIN_TOUCH, radius, spacing } from '@/theme';

type Props = { onFire: () => void };

export function EmergencyHold({ onFire }: Props) {
  const progress = useSharedValue(0);
  const fill = useAnimatedStyle(() => ({ transform: [{ scaleX: progress.get() }] }));

  const start = () => {
    progress.set(0);
    progress.set(withTiming(1, { duration: EMERGENCY_HOLD_MS, easing: Easing.linear }));
  };
  const stop = () => {
    cancelAnimation(progress);
    progress.set(withTiming(0, { duration: 150 }));
  };

  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel="Urgence"
      accessibilityHint="Touchez deux fois et maintenez trois secondes pour donner l’alerte en silence."
      delayLongPress={EMERGENCY_HOLD_MS}
      onPressIn={start}
      onPressOut={stop}
      onPress={haptics.tap}
      onLongPress={onFire}
      style={styles.button}>
      <Animated.View style={[styles.fill, fill]} />
      <View style={styles.content}>
        <AppText style={styles.title}>Urgence</AppText>
        <AppText style={styles.hint}>Maintenir 3 secondes</AppText>
      </View>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  button: {
    minHeight: MIN_TOUCH + 8,
    borderRadius: radius.md,
    borderWidth: 3,
    borderColor: colors.danger,
    backgroundColor: colors.background,
    overflow: 'hidden',
    justifyContent: 'center',
  },
  // Barre en bas, qui grandit depuis la gauche ; le texte reste sur le fond sombre (contraste intact).
  fill: {
    position: 'absolute',
    left: 0,
    right: 0,
    bottom: 0,
    height: 10,
    backgroundColor: colors.danger,
    transformOrigin: 'left',
  },
  content: { alignItems: 'center', paddingVertical: spacing.sm },
  title: { fontFamily: fonts.textBold, fontSize: fontSize.large, color: colors.text },
  hint: { fontFamily: fonts.text, fontSize: fontSize.small, color: colors.ice },
});
