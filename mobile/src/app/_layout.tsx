import {
  AtkinsonHyperlegible_400Regular,
  AtkinsonHyperlegible_700Bold,
} from '@expo-google-fonts/atkinson-hyperlegible';
import { SpaceGrotesk_500Medium, SpaceGrotesk_700Bold } from '@expo-google-fonts/space-grotesk';
import { useFonts } from 'expo-font';
import { Stack } from 'expo-router';
import { StatusBar } from 'expo-status-bar';

import { ConnectionIndicator } from '@/components/ConnectionIndicator';
import { colors, fonts, fontSize } from '@/theme';

/**
 * Navigation en pile : écran de choix du rôle, puis l'espace du rôle (passager/, chauffeur/, proche/).
 * Dossiers « normaux » et non des groupes `(passager)` : un groupe n'apparaît pas dans l'adresse, donc
 * `(passager)/index` et `(chauffeur)/index` seraient tous deux « / », comme l'écran de choix du rôle.
 *
 * Thème sombre pour toute l'app (en-tête compris) : une app à moitié blanche éblouirait les personnes malvoyantes.
 * L'indicateur de connexion est dans l'en-tête de chaque espace : visible partout, sans gêner l'écran.
 */
export default function RootLayout() {
  // Polices embarquées dans l'app (pas de réseau). En cas d'échec, on affiche quand même avec la police du système :
  // un écran vide serait un silence.
  const [loaded, error] = useFonts({
    AtkinsonHyperlegible_400Regular,
    AtkinsonHyperlegible_700Bold,
    SpaceGrotesk_500Medium,
    SpaceGrotesk_700Bold,
  });
  if (!loaded && !error) return null;

  return (
    <>
      <StatusBar style="light" />
      <Stack
        screenOptions={{
          headerRight: () => <ConnectionIndicator />,
          headerBackTitle: 'Rôle',
          headerStyle: { backgroundColor: colors.background },
          headerTintColor: colors.accent,
          headerTitleStyle: { fontSize: fontSize.body, fontFamily: fonts.textBold, color: colors.text },
          headerShadowVisible: false,
          contentStyle: { backgroundColor: colors.background },
        }}>
        <Stack.Screen name="index" options={{ headerShown: false }} />
        <Stack.Screen name="passager/index" options={{ title: 'Passager' }} />
        <Stack.Screen name="passager/confirmation" options={{ title: 'Confirmation' }} />
        <Stack.Screen name="passager/dernier-metre" options={{ title: 'Votre chauffeur' }} />
        <Stack.Screen name="passager/trajet" options={{ title: 'Trajet' }} />
        {/* L'espace chauffeur a sa propre pile et son propre en-tête (chauffeur/_layout.tsx, E). */}
        <Stack.Screen name="chauffeur" options={{ headerShown: false }} />
        {/* L'espace du proche a sa propre pile et son propre en-tête (proche/_layout.tsx, E). */}
        <Stack.Screen name="proche" options={{ headerShown: false }} />
      </Stack>
    </>
  );
}
