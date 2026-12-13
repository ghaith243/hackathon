/**
 * Carte du trajet dans le navigateur : react-native-maps ne fonctionne pas sur le web, on intègre donc la carte
 * OpenStreetMap du serveur (page /salle en mode « carte seule », Leaflet), qui suit la voiture en direct.
 */

import { createElement } from 'react';
import { StyleSheet, View } from 'react-native';

import type { DemoRoute } from '@/chauffeur/route';
import { driverColors, radius } from '@/chauffeur/theme';
import { DEMO_COURSE_ID, httpBaseFromWs, resolveBackendUrl } from '@/config';
import type { LatLon } from '@/geo';

const MAP_HEIGHT = 300;

// `route` et `car` gardent la même signature que la version téléphone ; la page du serveur les lit elle-même.
export function TripMap({ label }: { route: DemoRoute; car: LatLon | null; label: string }) {
  const backend = resolveBackendUrl();
  if (!backend.ok) return null;
  const src = `${httpBaseFromWs(backend.url)}/salle?carte=1&ride=${encodeURIComponent(DEMO_COURSE_ID)}`;
  return (
    <View style={styles.frame} accessible accessibilityRole="image" accessibilityLabel={label}>
      {createElement('iframe', { src, title: label, style: { border: 0, width: '100%', height: '100%' } })}
    </View>
  );
}

const styles = StyleSheet.create({
  frame: {
    height: MAP_HEIGHT,
    borderRadius: radius.lg,
    overflow: 'hidden',
    borderWidth: 1,
    borderColor: driverColors.accent,
  },
});
