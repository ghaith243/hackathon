/**
 * Thème de l'espace du proche (E) : la palette « océan » de l'app (src/theme.ts), pour une seule identité Rafik.
 * Le proche est voyant et souvent loin : l'écran doit rassurer sans inquiéter.
 * - Vert : « tout va bien » (bandeau d'état).
 * - Corail : réservé aux alertes, jamais ailleurs (même règle que chez le passager).
 *
 * Contrastes (formule WCAG 2, calculés) : blanc sur fond 17,8:1 ; bleu ciel sur fond 11,9:1 ;
 * vert #5FD17A sur surface 7,9:1 ; vert sur bandeau #0B2A5E 7,2:1 ; corail sur surface 6,0:1 ;
 * marine sur corail 7,0:1 ; marine sur cyan 7,2:1 ; blanc et corail sur fond d'alerte #3A1240 : 15,7:1 et 6,2:1.
 */

import { colors } from '@/theme';

export { fonts, motion, radius, spacing } from '@/theme';

export const contactColors = {
  background: colors.background,
  surface: colors.surface,
  surfaceRaised: colors.surfacePressed,
  accent: colors.accent,
  onAccent: colors.onAccent,
  text: colors.text,
  textSecondary: colors.textSecondary,
  /** Bordures, traits de la frise, décor de la carte (jamais du texte). */
  muted: colors.ocean,
  ice: colors.ice,
  ok: colors.success,
  /** Fond du bandeau « tout va bien ». */
  okBackground: '#0B2A5E',
  alert: colors.danger,
  /** Fond de l'écran d'alerte : prune sombre, distinct sans être criard. */
  alertBackground: '#3A1240',
  onAlert: colors.onAccent,
} as const;

export const contactFont = {
  label: 15,
  small: 18,
  body: 20,
  large: 26,
  title: 32,
} as const;

export const CONTACT_BUTTON_HEIGHT = 72;
