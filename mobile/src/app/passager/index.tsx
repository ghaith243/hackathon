/**
 * Espace passager — version D-01 : affiche et annonce l'état de la course reçu du serveur.
 * Base des étapes suivantes (D-02…) : demande vocale, proposition, questions du gardien.
 */

import { useEffect, useRef } from 'react';
import { AccessibilityInfo, StyleSheet, Text, View } from 'react-native';

import { RIDE_STATE_LABELS } from '@/labels';
import { useRideStore } from '@/store/rideStore';

function formatTime(ms: number): string {
  return new Date(ms).toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

export default function PassengerScreen() {
  const rideState = useRideStore((s) => s.rideState);
  const stateUpdatedAt = useRideStore((s) => s.stateUpdatedAt);
  const configProblem = useRideStore((s) => s.configProblem);
  const announced = useRef<string | null>(null);

  const stateLabel = rideState ? RIDE_STATE_LABELS[rideState] : 'En attente du serveur';

  // Jamais de silence : chaque nouvel état de la course est annoncé.
  useEffect(() => {
    if (rideState && announced.current !== rideState) {
      AccessibilityInfo.announceForAccessibility(`Course : ${RIDE_STATE_LABELS[rideState]}.`);
      announced.current = rideState;
    }
  }, [rideState]);

  return (
    <View style={styles.screen}>
      <View accessible accessibilityLabel={`État de la course : ${stateLabel}`} style={styles.card}>
        <Text style={styles.caption}>État de la course</Text>
        <Text style={styles.state}>{stateLabel}</Text>
        {stateUpdatedAt !== null && (
          <Text style={styles.meta}>Mis à jour à {formatTime(stateUpdatedAt)}</Text>
        )}
      </View>
      {configProblem && (
        <Text accessibilityRole="alert" style={styles.problem}>
          {configProblem}
        </Text>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: '#FFFFFF', padding: 20, gap: 16 },
  card: { borderRadius: 20, backgroundColor: '#EEF3FA', padding: 24, gap: 8 },
  caption: { fontSize: 18, color: '#333333' },
  state: { fontSize: 32, fontWeight: '800', color: '#0B2E59' },
  meta: { fontSize: 16, color: '#444444' },
  problem: { fontSize: 18, fontWeight: '700', color: '#B3261E' },
});
