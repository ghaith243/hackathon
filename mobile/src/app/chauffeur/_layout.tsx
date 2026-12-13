/**
 * Pile de l'espace chauffeur (E) : demande de course, puis prise en charge.
 * En-tête sombre et retour turquoise, aux couleurs du chauffeur (src/chauffeur/theme.ts).
 * Pas d'indicateur de connexion à cette étape : les écrans utilisent des données en dur (E-01) ; il viendra en E-03.
 */

import { router, Stack } from 'expo-router';
import { Pressable, StyleSheet, Text } from 'react-native';

import { driverColors, driverFont, fonts } from '@/chauffeur/theme';
import { MIN_TOUCH } from '@/theme';

function BackToRoles() {
  return (
    <Pressable
      onPress={() => (router.canGoBack() ? router.back() : router.replace('/'))}
      accessibilityRole="button"
      accessibilityLabel="Retour au choix du rôle"
      hitSlop={8}
      style={styles.back}>
      <Text style={styles.backText}>‹ Rôle</Text>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  back: { minHeight: MIN_TOUCH, minWidth: MIN_TOUCH, justifyContent: 'center', paddingRight: 8 },
  backText: { color: driverColors.accent, fontSize: driverFont.body, fontFamily: fonts.textBold },
});

export default function DriverLayout() {
  return (
    <Stack
      screenOptions={{
        headerBackTitle: 'Retour',
        headerStyle: { backgroundColor: driverColors.background },
        headerTintColor: driverColors.accent,
        headerTitleStyle: { fontSize: driverFont.body, fontFamily: fonts.textBold, color: driverColors.text },
        headerShadowVisible: false,
        contentStyle: { backgroundColor: driverColors.background },
      }}>
      {/* Premier écran de cette pile : pas de flèche retour automatique, on remet celle du choix du rôle. */}
      <Stack.Screen name="index" options={{ title: 'Chauffeur', headerLeft: () => <BackToRoles /> }} />
      <Stack.Screen name="prise-en-charge" options={{ title: 'Prise en charge' }} />
    </Stack>
  );
}
