/**
 * Indicateur discret de connexion (en-tête des écrans), annoncé au lecteur d'écran quand il change.
 *
 * On annonce avec AccessibilityInfo.announceForAccessibility plutôt qu'avec une « live region » : la live region
 * n'existe que sur Android, l'annonce marche sur Android et iOS. On n'utilise pas les deux, sinon double lecture.
 */

import { useEffect, useRef } from 'react';
import { AccessibilityInfo, StyleSheet, Text, View } from 'react-native';

import { CONNECTION_LABELS } from '@/labels';
import { useRideStore } from '@/store/rideStore';
import type { ConnectionStatus } from '@/ws/client';

const DOT_COLORS: Record<ConnectionStatus, string> = {
  idle: '#8A8A8A',
  connecting: '#B26B00',
  connected: '#1E7B34',
  reconnecting: '#B26B00',
  failed: '#B3261E',
};

export function ConnectionIndicator() {
  const connection = useRideStore((s) => s.connection);
  const configProblem = useRideStore((s) => s.configProblem);
  const previous = useRef<ConnectionStatus | null>(null);

  useEffect(() => {
    // Pas d'annonce au premier affichage ni pour « idle » : seulement les vrais changements.
    if (previous.current !== null && previous.current !== connection && connection !== 'idle') {
      AccessibilityInfo.announceForAccessibility(CONNECTION_LABELS[connection].spoken);
    }
    previous.current = connection;
  }, [connection]);

  useEffect(() => {
    if (configProblem) AccessibilityInfo.announceForAccessibility(configProblem);
  }, [configProblem]);

  const label = configProblem ? 'Serveur non configuré' : CONNECTION_LABELS[connection].short;
  const color = configProblem ? DOT_COLORS.failed : DOT_COLORS[connection];

  return (
    <View
      accessible
      accessibilityRole="text"
      accessibilityLabel={`État de la connexion : ${configProblem ?? CONNECTION_LABELS[connection].short}`}
      style={styles.container}>
      <View style={[styles.dot, { backgroundColor: color }]} />
      <Text style={styles.text}>{label}</Text>
    </View>
  );
}

const styles = StyleSheet.create({
  container: { flexDirection: 'row', alignItems: 'center', gap: 6, paddingHorizontal: 8, minHeight: 44 },
  dot: { width: 12, height: 12, borderRadius: 6 },
  text: { fontSize: 15, fontWeight: '600', color: '#1A1A1A' },
});
