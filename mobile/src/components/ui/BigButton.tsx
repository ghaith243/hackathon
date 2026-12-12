/**
 * Gros bouton de l'app : ≥ 64 px (CLAUDE.md), libellé lisible, rôle et libellé d'accessibilité obligatoires.
 * - primary : jaune plein, l'action principale de l'écran (toujours en bas, au même endroit) ;
 * - secondary : contour jaune ;
 * - quiet : surface sans contour, actions d'appoint (Réécouter, Répéter).
 * La vibration est faite ici (haptics.tap) : aucun appui n'est muet, même si l'écran oublie d'annoncer.
 */

import { StyleSheet, View } from 'react-native';

import * as haptics from '@/a11y/haptics';
import { AppText } from '@/components/ui/AppText';
import { PressableScale } from '@/components/ui/PressableScale';
import { colors, fonts, fontSize, MIN_TOUCH, radius, spacing, surfaceRaised } from '@/theme';

type Props = {
  label: string;
  /** Lu par le lecteur d'écran ; par défaut, le libellé visible. */
  accessibilityLabel?: string;
  accessibilityHint?: string;
  onPress: () => void;
  variant?: 'primary' | 'secondary' | 'quiet';
  size?: 'normal' | 'large';
  /** Petit texte sous le libellé (ex. le numéro appelé). */
  detail?: string;
  disabled?: boolean;
  /** Pas de vibration automatique (l'écran fait déjà un motif plus parlant, ex. confirmation). */
  silentHaptic?: boolean;
};

export function BigButton({
  label,
  accessibilityLabel,
  accessibilityHint,
  onPress,
  variant = 'secondary',
  size = 'normal',
  detail,
  disabled,
  silentHaptic,
}: Props) {
  return (
    <PressableScale
      accessibilityRole="button"
      accessibilityLabel={accessibilityLabel ?? label}
      accessibilityHint={accessibilityHint}
      accessibilityState={{ disabled: !!disabled }}
      disabled={disabled}
      onPress={() => {
        if (!silentHaptic) haptics.tap();
        onPress();
      }}
      style={[
        styles.base,
        size === 'large' && styles.large,
        styles[variant],
        disabled && styles.disabled,
      ]}>
      <View style={styles.content}>
        <AppText
          style={[
            styles.label,
            size === 'large' && styles.labelLarge,
            variant === 'primary' ? styles.onPrimary : styles.onSecondary,
            variant === 'quiet' && styles.onQuiet,
          ]}>
          {label}
        </AppText>
        {detail ? (
          <AppText variant="caption" style={variant === 'primary' && styles.onPrimary}>
            {detail}
          </AppText>
        ) : null}
      </View>
    </PressableScale>
  );
}

const styles = StyleSheet.create({
  base: {
    minHeight: MIN_TOUCH + 8,
    borderRadius: radius.lg,
    paddingHorizontal: spacing.lg,
    paddingVertical: spacing.md,
    justifyContent: 'center',
  },
  large: { minHeight: MIN_TOUCH + 40, borderRadius: radius.lg + 4 },
  primary: { backgroundColor: colors.accent, borderWidth: 3, borderColor: colors.text },
  secondary: { backgroundColor: colors.surface, borderWidth: 2, borderColor: colors.accent },
  quiet: { backgroundColor: surfaceRaised },
  disabled: { opacity: 0.45 },
  content: { alignItems: 'center', gap: 2 },
  label: { fontFamily: fonts.textBold, fontSize: fontSize.large, textAlign: 'center' },
  labelLarge: { fontFamily: fonts.display, fontSize: fontSize.title, letterSpacing: -0.5 },
  onPrimary: { color: colors.onAccent },
  onSecondary: { color: colors.accent },
  onQuiet: { color: colors.text },
});
