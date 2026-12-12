/**
 * Radar de proximité : la distance en très grand, entourée d'anneaux.
 *
 * Ce que le mouvement explique : à chaque vibration, une onde jaune part du centre (même rythme que la main).
 * Pour une personne malvoyante qui distingue encore les contrastes, l'onde et la vibration disent la même chose ;
 * pour une personne aveugle, seul compte le texte d'accessibilité (« Distance : environ 20 mètres »).
 * Les anneaux sont décoratifs (masqués au lecteur d'écran).
 *
 * L'écran déclenche l'onde en remettant `wave` à 0 puis en l'animant vers 1 (fil d'interface, pas de setState).
 * « Réduire les animations » : l'onde ne grandit pas, elle clignote doucement sur place.
 */

import { StyleSheet, View } from 'react-native';
import Animated, { interpolate, type SharedValue, useAnimatedStyle, useReducedMotion } from 'react-native-reanimated';

import { AppText } from '@/components/ui/AppText';
import { colors, fonts, fontSize } from '@/theme';

const SIZE = 260;

type Props = {
  /** Distance arrondie à afficher, ou null si inconnue. */
  distanceM: number | null;
  /** 0 → 1 à chaque impulsion. */
  wave: SharedValue<number>;
  arrived: boolean;
};

export function ProximityRadar({ distanceM, wave, arrived }: Props) {
  const reduceMotion = useReducedMotion();

  const waveStyle = useAnimatedStyle(() =>
    reduceMotion
      ? { opacity: interpolate(wave.value, [0, 0.3, 1], [0, 0.5, 0]) }
      : {
          opacity: interpolate(wave.value, [0, 0.1, 1], [0, 0.55, 0]),
          transform: [{ scale: interpolate(wave.value, [0, 1], [0.55, 1.25]) }],
        },
  );

  const spoken =
    distanceM === null
      ? 'Distance : en attente de la position de la voiture'
      : arrived
        ? `Distance : environ ${distanceM} mètres. Le chauffeur est arrivé.`
        : `Distance : environ ${distanceM} mètres`;

  return (
    <View accessible accessibilityRole="text" accessibilityLabel={spoken} style={styles.wrap}>
      <View style={[styles.ring, styles.ringOuter]} importantForAccessibility="no-hide-descendants" />
      <View style={[styles.ring, styles.ringMid]} importantForAccessibility="no-hide-descendants" />
      <Animated.View style={[styles.wave, waveStyle]} importantForAccessibility="no-hide-descendants" />
      <View style={[styles.core, arrived && styles.coreArrived]}>
        {distanceM === null ? (
          <AppText variant="title" style={styles.unknown}>
            …
          </AppText>
        ) : (
          <>
            <AppText
              variant="number"
              numberOfLines={1}
              adjustsFontSizeToFit
              style={[styles.number, arrived && styles.onArrived]}>
              {distanceM}
            </AppText>
            <AppText style={[styles.unit, arrived && styles.onArrived]}>mètres</AppText>
          </>
        )}
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  wrap: { width: SIZE, height: SIZE, alignSelf: 'center', alignItems: 'center', justifyContent: 'center' },
  ring: { position: 'absolute', borderRadius: SIZE, borderColor: colors.border, borderWidth: 2 },
  ringOuter: { width: SIZE, height: SIZE },
  ringMid: { width: SIZE * 0.78, height: SIZE * 0.78 },
  wave: {
    position: 'absolute',
    width: SIZE,
    height: SIZE,
    borderRadius: SIZE,
    borderWidth: 6,
    borderColor: colors.accent,
  },
  core: {
    width: SIZE * 0.6,
    height: SIZE * 0.6,
    borderRadius: SIZE,
    backgroundColor: colors.surface,
    borderWidth: 3,
    borderColor: colors.accent,
    alignItems: 'center',
    justifyContent: 'center',
  },
  coreArrived: { backgroundColor: colors.accent, borderColor: colors.text },
  number: { maxWidth: SIZE * 0.52, textAlign: 'center' },
  onArrived: { color: colors.onAccent },
  unit: { fontFamily: fonts.textBold, fontSize: fontSize.small, color: colors.textSecondary, marginTop: -8 },
  unknown: { color: colors.textSecondary },
});
