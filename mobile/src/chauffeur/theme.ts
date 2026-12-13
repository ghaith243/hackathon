/**
 * Thème de l'espace chauffeur (E) : fond sombre presque noir et accent turquoise #5EEAD4, distinct du bleu océan
 * du passager. Le chauffeur conduit : on mise sur le contraste et la taille, pas sur le détail.
 *
 * Contrastes (formule WCAG 2, calculés) : blanc sur fond 18,7:1 ; turquoise sur fond 12,6:1 ;
 * gris clair #A7C4C8 sur fond 10,1:1 ; texte foncé #04201C sur turquoise 11,6:1 ;
 * corail sur fond 7,3:1 ; blanc sur surface relevée 13,7:1.
 * Le gris #5B6E73 n'atteint que 3,5:1 : réservé aux bordures et aux états désactivés, jamais au texte utile.
 *
 * Polices et mouvement : ceux de l'app (src/theme.ts), pour une seule identité typographique.
 */

export { fonts, motion, radius, spacing } from '@/theme';

export const driverColors = {
  background: '#0B1416',
  surface: '#14232A',
  surfaceRaised: '#1C3038',
  accent: '#5EEAD4',
  /** Texte posé sur le turquoise. */
  onAccent: '#04201C',
  text: '#FFFFFF',
  textSecondary: '#A7C4C8',
  /** Bordures, pointillés, boutons désactivés (jamais du texte). */
  muted: '#5B6E73',
  success: '#5FD17A',
  warning: '#FFB020',
  danger: '#FF7A6B',
} as const;

/** Tailles de texte : plus grandes que chez le passager, lisibles d'un coup d'œil sur un support de téléphone. */
export const driverFont = {
  label: 18,
  body: 22,
  large: 28,
  title: 36,
  hero: 56,
} as const;

/** Les deux gros boutons de décision (au-delà des 64 px minimum, attrapables sans viser). */
export const DRIVER_BUTTON_HEIGHT = 88;
