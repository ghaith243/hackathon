/**
 * Pile de l'espace du proche (E) : suivi du trajet, puis alerte.
 * Palette océan de l'app (src/proche/theme.ts) ; l'écran d'alerte a son propre fond prune, réservé aux alertes.
 * Pas d'indicateur de connexion à cette étape : données en dur (E-02) ; il viendra au branchement (E-05).
 */

import { router, Stack } from 'expo-router';
import { Pressable, StyleSheet, Text } from 'react-native';

import { contactColors, contactFont, fonts } from '@/proche/theme';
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

export default function ContactLayout() {
  return (
    <Stack
      screenOptions={{
        headerBackTitle: 'Retour',
        headerStyle: { backgroundColor: contactColors.background },
        headerTintColor: contactColors.accent,
        headerTitleStyle: { fontSize: contactFont.body, fontFamily: fonts.textBold, color: contactColors.text },
        headerShadowVisible: false,
        contentStyle: { backgroundColor: contactColors.background },
      }}>
      {/* Premier écran de cette pile : pas de flèche retour automatique, on remet celle du choix du rôle. */}
      <Stack.Screen name="index" options={{ title: 'Trajet d’Amira', headerLeft: () => <BackToRoles /> }} />
      <Stack.Screen
        name="alerte"
        options={{
          title: 'Alerte',
          headerStyle: { backgroundColor: contactColors.alertBackground },
          contentStyle: { backgroundColor: contactColors.alertBackground },
        }}
      />
    </Stack>
  );
}

const styles = StyleSheet.create({
  back: { minHeight: MIN_TOUCH, minWidth: MIN_TOUCH, justifyContent: 'center', paddingRight: 8 },
  backText: { color: contactColors.accent, fontSize: contactFont.body, fontFamily: fonts.textBold },
});
