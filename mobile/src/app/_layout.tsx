import { Stack } from 'expo-router';
import { StatusBar } from 'expo-status-bar';

import { ConnectionIndicator } from '@/components/ConnectionIndicator';
import { colors, fontSize } from '@/theme';

/**
 * Navigation en pile : écran de choix du rôle, puis l'espace du rôle (passager/, chauffeur/, proche/).
 * Dossiers « normaux » et non des groupes `(passager)` : un groupe n'apparaît pas dans l'adresse, donc
 * `(passager)/index` et `(chauffeur)/index` seraient tous deux « / », comme l'écran de choix du rôle.
 *
 * Thème sombre pour toute l'app (en-tête compris) : une app à moitié blanche éblouirait les personnes malvoyantes.
 * L'indicateur de connexion est dans l'en-tête de chaque espace : visible partout, sans gêner l'écran.
 */
export default function RootLayout() {
  return (
    <>
      <StatusBar style="light" />
      <Stack
        screenOptions={{
          headerRight: () => <ConnectionIndicator />,
          headerBackTitle: 'Rôle',
          headerStyle: { backgroundColor: colors.background },
          headerTintColor: colors.accent,
          headerTitleStyle: { fontSize: fontSize.body, fontWeight: '700', color: colors.text },
          contentStyle: { backgroundColor: colors.background },
        }}>
        <Stack.Screen name="index" options={{ headerShown: false }} />
        <Stack.Screen name="passager/index" options={{ title: 'Passager' }} />
        <Stack.Screen name="passager/confirmation" options={{ title: 'Confirmation' }} />
        <Stack.Screen name="chauffeur/index" options={{ title: 'Chauffeur' }} />
        <Stack.Screen name="proche/index" options={{ title: 'Proche' }} />
      </Stack>
    </>
  );
}
