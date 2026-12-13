/**
 * Thème « océan » : palette donnée par l'équipe (coolors 03045E · 0077B6 · 00B4D8 · 90E0EF · CAF0F8),
 * plus un corail hors palette, réservé à l'urgence et à l'écoute (on ne le confond avec rien d'autre).
 *
 * Contrastes (formule WCAG 2, calculés) : blanc sur fond 17,8:1 ; bleu ciel #90E0EF sur fond 11,9:1 ;
 * cyan #00B4D8 sur fond 7,2:1 ; fond sur glace #CAF0F8 14,7:1 ; corail sur fond 7,0:1 ;
 * blanc sur surface 15,2:1. Le bleu #0077B6 sur le fond n'atteint que 3,6:1 : réservé aux bordures et halos,
 * jamais au texte.
 * Les tailles de police suivent le réglage du téléphone (allowFontScaling reste activé).
 */

export const colors = {
  background: '#03045E',
  surface: '#0A1478',
  surfacePressed: '#13268F',
  accent: '#00B4D8',
  accentPressed: '#0096B7',
  /** Texte posé sur l'accent cyan. */
  onAccent: '#03045E',
  text: '#FFFFFF',
  textSecondary: '#90E0EF',
  border: '#0077B6',
  success: '#5FD17A',
  warning: '#FFB020',
  danger: '#FF7A6B',
  /** Glace : grandes cartes claires (code sonore), texte en fond marine. */
  ice: '#CAF0F8',
  /** Bleu moyen : halos et ondes de l'orbe (décor, jamais du texte). */
  ocean: '#0077B6',
} as const;

export const fontSize = {
  small: 18,
  body: 22,
  large: 26,
  title: 32,
  hero: 40,
} as const;

export const spacing = {
  xs: 4,
  sm: 8,
  md: 16,
  lg: 24,
  xl: 32,
} as const;

/** Hauteur minimale d'une cible tactile (CLAUDE.md : ≥ 64 px). */
export const MIN_TOUCH = 64;
/** Diamètre du bouton « Appuyez et parlez ». */
export const MIC_SIZE = 220;

/** Surface plus claire (cartes mises en avant). Blanc sur cette surface : 12,3:1. */
export const surfaceRaised = '#13268F';

/**
 * Polices (chargées dans _layout.tsx) :
 * - Atkinson Hyperlegible, pour le texte : dessinée par le Braille Institute pour les personnes malvoyantes ;
 *   lettres ambiguës bien distinctes (0/O, 1/l/I), utile pour lire une plaque.
 * - Space Grotesk, pour les titres et les grands chiffres : chiffres larges et ouverts.
 */
export const fonts = {
  text: 'AtkinsonHyperlegible_400Regular',
  textBold: 'AtkinsonHyperlegible_700Bold',
  display: 'SpaceGrotesk_700Bold',
  displayMedium: 'SpaceGrotesk_500Medium',
} as const;

/** Tailles d'affichage des moments forts (distance, prix, code). */
export const displaySize = {
  number: 96,
  code: 48,
} as const;

export const radius = {
  md: 16,
  lg: 24,
  pill: 999,
} as const;

/**
 * Mouvement : il explique (état, origine, proximité), il ne décore pas. Ressorts plutôt que durées fixes.
 * Si « Réduire les animations » est activé sur le téléphone, les composants remplacent le mouvement par un fondu
 * ou rien (useReducedMotion de Reanimated).
 */
export const motion = {
  spring: { damping: 18, stiffness: 180, mass: 1 },
  snappy: { damping: 20, stiffness: 300, mass: 1 },
  pressScale: 0.96,
  duration: { fast: 180, base: 320 },
  /** Entrée en cascade des blocs d'un écran (ms par bloc). */
  stagger: 50,
} as const;
