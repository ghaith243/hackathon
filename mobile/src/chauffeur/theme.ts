/**
 * Thème de l'espace chauffeur (E) : la palette « océan » du passager (src/theme.ts), pour une seule identité Rafik.
 * Ce qui distingue le chauffeur n'est plus la couleur mais la mise en page : chiffres géants, deux gros boutons,
 * consignes lues à voix haute. Il conduit : contraste et taille avant le détail.
 *
 * Contrastes (formule WCAG 2, calculés) : blanc sur fond 17,8:1 ; bleu ciel #90E0EF sur fond 11,9:1 et sur surface
 * relevée 8,3:1 ; cyan #00B4D8 sur fond 7,2:1 et sur surface relevée 5,0:1 ; marine sur cyan 7,2:1 ;
 * glace #CAF0F8 sur fond 14,7:1. Le bleu #0077B6 (muted) n'atteint que 3,6:1 : bordures et décor, jamais de texte.
 */

import { colors } from '@/theme';

export { fonts, motion, radius, spacing } from '@/theme';

export const driverColors = {
  background: colors.background,
  surface: colors.surface,
  surfaceRaised: colors.surfacePressed,
  accent: colors.accent,
  /** Texte posé sur le cyan. */
  onAccent: colors.onAccent,
  text: colors.text,
  textSecondary: colors.textSecondary,
  /** Bordures, pointillés, état désactivé (jamais du texte). */
  muted: colors.ocean,
  /** Grandes cartes claires : le code sonore. */
  ice: colors.ice,
  success: colors.success,
  warning: colors.warning,
  danger: colors.danger,
} as const;

/** Tailles de texte : plus grandes que chez le passager, lisibles d'un coup d'œil sur un support de téléphone. */
export const driverFont = {
  label: 18,
  body: 22,
  large: 28,
  title: 36,
  hero: 56,
} as const;

/** Les gros boutons de décision (au-delà des 64 px minimum, attrapables sans viser). */
export const DRIVER_BUTTON_HEIGHT = 88;
