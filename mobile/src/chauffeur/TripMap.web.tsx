/**
 * Version navigateur de la carte du trajet : react-native-maps ne fonctionne pas sur le web. On montre l'avancée
 * sur l'itinéraire (barre) et la distance restante ; la vraie carte OpenStreetMap est dans la salle de contrôle.
 */

import { StyleSheet, Text, View } from 'react-native';

import { ProgressBar } from '@/chauffeur/motion';
import type { DemoRoute } from '@/chauffeur/route';
import { driverColors, radius, spacing } from '@/chauffeur/theme';
import { distanceM, type LatLon } from '@/geo';

function routeLength(points: LatLon[]): number {
  let total = 0;
  for (let i = 1; i < points.length; i += 1) total += distanceM(points[i - 1], points[i]);
  return total;
}

export function TripMap({ route, car, label }: { route: DemoRoute; car: LatLon | null; label: string }) {
  const total = routeLength(route.planned) || 1;
  const left = car ? distanceM(car, route.destination) : total;
  const done = Math.max(0, Math.min(1, 1 - left / total));
  return (
    <View style={styles.card} accessible accessibilityLabel={label}>
      <Text style={styles.title}>Itinéraire</Text>
      <ProgressBar value={done} />
      <Text style={styles.text}>
        Encore {left >= 1000 ? `${(left / 1000).toFixed(1).replace('.', ',')} km` : `${Math.round(left)} m`}
      </Text>
    </View>
  );
}

const styles = StyleSheet.create({
  card: {
    gap: spacing.sm,
    padding: spacing.md,
    borderRadius: radius.lg,
    borderWidth: 1,
    borderColor: driverColors.accent,
    backgroundColor: driverColors.surface,
  },
  title: { color: driverColors.text, fontSize: 18, fontWeight: '700' },
  text: { color: driverColors.text, fontSize: 22, fontWeight: '700' },
});
