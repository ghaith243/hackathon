/**
 * Indicateur discret de connexion (en-tête des écrans), annoncé quand il change.
 *
 * L'annonce passe par src/a11y/announce.ts : lecteur d'écran s'il est actif, sinon synthèse vocale.
 * Pas de « live region » en plus (Android seulement) : on aurait une double lecture.
 */

import { useEffect, useRef } from 'react';
import { StyleSheet, Text, View } from 'react-native';

import { announce } from '@/a11y/announce';
import { CONNECTION_LABELS } from '@/labels';
import { useRideStore } from '@/store/rideStore';
import { colors } from '@/theme';
import type { ConnectionStatus } from '@/ws/client';

const DOT_COLORS: Record<ConnectionStatus, string> = {
  idle: colors.textSecondary,
  connecting: colors.warning,
  connected: colors.success,
  reconnecting: colors.warning,
  failed: colors.danger,
};

export function ConnectionIndicator() {
  const connection = useRideStore((s) => s.connection);
  const configProblem = useRideStore((s) => s.configProblem);
  const previous = useRef<ConnectionStatus | null>(null);

  useEffect(() => {
    // Pas d'annonce au premier affichage ni pour « idle » : seulement les vrais changements.
    if (previous.current !== null && previous.current !== connection && connection !== 'idle') {
      announce(CONNECTION_LABELS[connection].spoken);
    }
    previous.current = connection;
  }, [connection]);

  useEffect(() => {
    if (configProblem) announce(configProblem);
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
  text: { fontSize: 16, fontWeight: '600', color: colors.text },
});
