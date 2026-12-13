/**
 * Carte du trajet (téléphone) : itinéraire prévu, voiture rejouée par le serveur, destination.
 * Tuiles OpenStreetMap par-dessus la carte du téléphone. Version web : TripMap.web.tsx (react-native-maps ne
 * fonctionne pas dans le navigateur).
 */

import { StyleSheet, View } from 'react-native';
import MapView, { Marker, Polyline, UrlTile } from 'react-native-maps';

import { driverColors, radius } from '@/chauffeur/theme';
import type { DemoRoute } from '@/chauffeur/route';
import type { LatLon } from '@/geo';

const MAP_HEIGHT = 260;
const MARGIN = 1.4; // la région montre tout l'itinéraire, avec un peu d'air autour

const toCoord = (p: LatLon) => ({ latitude: p.lat, longitude: p.lon });

function regionOf(points: LatLon[]) {
  const lats = points.map((p) => p.lat);
  const lons = points.map((p) => p.lon);
  const [minLat, maxLat, minLon, maxLon] = [Math.min(...lats), Math.max(...lats), Math.min(...lons), Math.max(...lons)];
  return {
    latitude: (minLat + maxLat) / 2,
    longitude: (minLon + maxLon) / 2,
    latitudeDelta: (maxLat - minLat) * MARGIN || 0.01,
    longitudeDelta: (maxLon - minLon) * MARGIN || 0.01,
  };
}

export function TripMap({ route, car, label }: { route: DemoRoute; car: LatLon | null; label: string }) {
  return (
    <View style={styles.frame} accessible accessibilityRole="image" accessibilityLabel={label}>
      <MapView style={StyleSheet.absoluteFill} initialRegion={regionOf(route.planned)} pointerEvents="none">
        <UrlTile urlTemplate="https://tile.openstreetmap.org/{z}/{x}/{y}.png" maximumZ={19} />
        <Polyline coordinates={route.planned.map(toCoord)} strokeColor="#3b82f6" strokeWidth={6} />
        <Marker coordinate={toCoord(route.destination)} title="Destination" pinColor="blue" />
        {car ? <Marker coordinate={toCoord(car)} title="Voiture" pinColor="orange" /> : null}
      </MapView>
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
