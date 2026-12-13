/**
 * Carte dessinée de l'espace du proche (emplacement de la vraie carte, E-06) : rues stylisées, trajets en points,
 * départ, voiture et arrivée. Dessinée avec des vues (pas de bibliothèque de dessin dans l'app).
 *
 * - `done` : partie parcourue (points pleins) ; `todo` : reste à faire (points espacés) ;
 * - `deviation` : trajet réel qui s'écarte (corail), pour l'écran d'alerte.
 * La voiture « respire » (halo) pour montrer que la position est suivie ; fixe si animations réduites.
 * Pour le lecteur d'écran, toute la carte se résume en une phrase (`label`).
 */

import { type ReactNode, useEffect, useState } from 'react';
import { type LayoutChangeEvent, StyleSheet, View } from 'react-native';
import Animated, {
  cancelAnimation,
  Easing,
  useAnimatedStyle,
  useReducedMotion,
  useSharedValue,
  withRepeat,
  withTiming,
} from 'react-native-reanimated';

import type { Point } from './demo';
import { contactColors } from './theme';

type Line = { points: readonly Point[]; color: string; spacing: number; size: number };

/** Points régulièrement espacés le long d'une ligne brisée (en pixels). */
function sample(points: readonly Point[], w: number, h: number, spacing: number): { x: number; y: number }[] {
  const px = points.map((p) => ({ x: p.x * w, y: p.y * h }));
  const out: { x: number; y: number }[] = [];
  for (let i = 0; i < px.length - 1; i++) {
    const a = px[i];
    const b = px[i + 1];
    const len = Math.hypot(b.x - a.x, b.y - a.y);
    const n = Math.max(1, Math.round(len / spacing));
    for (let k = 0; k < n; k++) out.push({ x: a.x + ((b.x - a.x) * k) / n, y: a.y + ((b.y - a.y) * k) / n });
  }
  out.push(px[px.length - 1]);
  return out;
}

export function RouteMap({
  height,
  lines,
  start,
  end,
  car,
  carColor = contactColors.accent,
  label,
  children,
}: {
  height: number;
  lines: Line[];
  start: Point;
  end: Point;
  car: Point;
  carColor?: string;
  label: string;
  children?: ReactNode;
}) {
  const reduceMotion = useReducedMotion();
  const [width, setWidth] = useState(0);
  const t = useSharedValue(0);

  useEffect(() => {
    if (!reduceMotion) t.set(withRepeat(withTiming(1, { duration: 1800, easing: Easing.out(Easing.quad) }), -1, false));
    return () => cancelAnimation(t);
  }, [reduceMotion, t]);

  const halo = useAnimatedStyle(() => ({
    opacity: reduceMotion ? 0.2 : 0.35 * (1 - t.get()),
    transform: [{ scale: 1 + t.get() * 1.2 }],
  }));

  return (
    <View
      style={[styles.map, { height }]}
      onLayout={(e: LayoutChangeEvent) => setWidth(e.nativeEvent.layout.width)}
      accessible
      accessibilityRole="image"
      accessibilityLabel={label}>
      {/* Rues stylisées. */}
      <View style={[styles.street, { top: height * 0.72, transform: [{ rotate: '-6deg' }] }]} />
      <View style={[styles.street, { top: height * 0.26, transform: [{ rotate: '-4deg' }] }]} />
      <View style={[styles.avenue, { left: '33%', transform: [{ rotate: '6deg' }] }]} />
      <View style={[styles.avenue, { left: '68%', transform: [{ rotate: '-5deg' }] }]} />

      {width
        ? lines.map((line, li) =>
            sample(line.points, width, height, line.spacing).map((p, i) => (
              <View
                key={`${li}-${i}`}
                style={{
                  position: 'absolute',
                  left: p.x - line.size / 2,
                  top: p.y - line.size / 2,
                  width: line.size,
                  height: line.size,
                  borderRadius: line.size / 2,
                  backgroundColor: line.color,
                }}
              />
            )),
          )
        : null}

      {width ? (
        <>
          <View style={[styles.start, { left: start.x * width - 8, top: start.y * height - 8 }]} />
          <View style={[styles.end, { left: end.x * width - 11, top: end.y * height - 11 }]} />
          <Animated.View
            style={[styles.halo, { left: car.x * width - 30, top: car.y * height - 30, backgroundColor: carColor }, halo]}
          />
          <View style={[styles.car, { left: car.x * width - 15, top: car.y * height - 15, borderColor: carColor }]} />
        </>
      ) : null}
      {children}
    </View>
  );
}

const styles = StyleSheet.create({
  map: { backgroundColor: contactColors.surface, overflow: 'hidden' },
  street: { position: 'absolute', left: -40, right: -40, height: 14, backgroundColor: contactColors.surfaceRaised },
  avenue: { position: 'absolute', top: -40, bottom: -40, width: 14, backgroundColor: contactColors.surfaceRaised },
  start: { position: 'absolute', width: 16, height: 16, borderRadius: 8, backgroundColor: contactColors.accent },
  end: {
    position: 'absolute',
    width: 22,
    height: 22,
    borderRadius: 11,
    borderWidth: 5,
    borderColor: contactColors.ice,
    backgroundColor: contactColors.background,
  },
  halo: { position: 'absolute', width: 60, height: 60, borderRadius: 30 },
  car: {
    position: 'absolute',
    width: 30,
    height: 30,
    borderRadius: 15,
    borderWidth: 5,
    backgroundColor: contactColors.ice,
  },
});
