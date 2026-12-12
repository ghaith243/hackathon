/**
 * Textes de l'app, avec les polices et tailles du thème. La taille suit le réglage du téléphone
 * (allowFontScaling, par défaut) : ne jamais fixer la hauteur du conteneur.
 */

import { StyleSheet, Text, type TextProps } from 'react-native';

import { colors, displaySize, fonts, fontSize } from '@/theme';

type Variant = 'hero' | 'title' | 'heading' | 'body' | 'bodyBold' | 'caption' | 'number' | 'code';

export function AppText({ variant = 'body', style, ...props }: TextProps & { variant?: Variant }) {
  return <Text {...props} style={[styles[variant], style]} />;
}

const styles = StyleSheet.create({
  hero: { fontFamily: fonts.display, fontSize: fontSize.hero, letterSpacing: -1, color: colors.text },
  title: { fontFamily: fonts.display, fontSize: fontSize.title, letterSpacing: -0.8, color: colors.text },
  heading: { fontFamily: fonts.textBold, fontSize: fontSize.body, color: colors.text },
  body: { fontFamily: fonts.text, fontSize: fontSize.body, lineHeight: 30, color: colors.text },
  bodyBold: { fontFamily: fonts.textBold, fontSize: fontSize.body, lineHeight: 30, color: colors.text },
  caption: { fontFamily: fonts.text, fontSize: fontSize.small, lineHeight: 24, color: colors.textSecondary },
  number: {
    fontFamily: fonts.display,
    fontSize: displaySize.number,
    letterSpacing: -3,
    lineHeight: displaySize.number * 1.05,
    color: colors.text,
  },
  code: { fontFamily: fonts.display, fontSize: displaySize.code, letterSpacing: 2, color: colors.onAccent },
});
