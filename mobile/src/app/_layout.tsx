import { Stack } from 'expo-router';
import { StatusBar } from 'expo-status-bar';

import { ConnectionIndicator } from '@/components/ConnectionIndicator';

/**
 * Navigation en pile : écran de choix du rôle, puis l'espace du rôle (passager/, chauffeur/, proche/).
 * Dossiers « normaux » et non des groupes `(passager)` : un groupe n'apparaît pas dans l'adresse, donc
 * `(passager)/index` et `(chauffeur)/index` seraient tous deux « / », comme l'écran de choix du rôle.
 *
 * L'indicateur de connexion est dans l'en-tête de chaque espace : visible partout, sans gêner l'écran.
 */
export default function RootLayout() {
  return (
    <>
      <StatusBar style="dark" />
      <Stack
        screenOptions={{
          headerRight: () => <ConnectionIndicator />,
          headerBackTitle: 'Rôle',
          headerTitleStyle: { fontSize: 20, fontWeight: '700' },
        }}>
        <Stack.Screen name="index" options={{ headerShown: false }} />
        <Stack.Screen name="passager/index" options={{ title: 'Passager' }} />
        <Stack.Screen name="chauffeur/index" options={{ title: 'Chauffeur' }} />
        <Stack.Screen name="proche/index" options={{ title: 'Proche' }} />
      </Stack>
    </>
  );
}
