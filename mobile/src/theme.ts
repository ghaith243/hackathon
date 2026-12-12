/**
 * Thème de l'application : fond très sombre, accent jaune, contraste élevé, grandes polices.
 *
 * Contrastes (formule WCAG 2) : jaune sur fond 13,1:1 ; texte sur fond 17,6:1 ; texte secondaire sur fond 10,3:1 ;
 * texte sombre sur jaune 13,1:1. Tous au-dessus du niveau AAA (7:1).
 * Les tailles de police suivent le réglage du téléphone (allowFontScaling reste activé) : ne pas fixer de hauteur
 * aux conteneurs de texte, laisser le contenu pousser.
 */

export const colors = {
  background: '#0E1116',
  surface: '#1C222B',
  surfacePressed: '#2A323E',
  accent: '#FFD23F',
  accentPressed: '#E6B820',
  /** Texte posé sur l'accent jaune. */
  onAccent: '#0E1116',
  text: '#F5F7FA',
  textSecondary: '#B8C0CC',
  border: '#3A4350',
  success: '#5FD17A',
  warning: '#FFB020',
  danger: '#FF6B6B',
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

/** Surface plus claire (cartes mises en avant). Texte sur cette surface : contraste ≥ 12:1. */
export const surfaceRaised = '#252D38';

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
