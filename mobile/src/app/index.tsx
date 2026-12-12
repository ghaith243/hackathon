/**
 * Choix du rôle : trois très grands boutons. Le rôle est gardé dans le store (en mémoire, pas sur le disque :
 * en démo, on repart volontairement de cet écran à chaque lancement) et la connexion à la course démarre ici.
 */

import { router, type Href } from 'expo-router';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import * as haptics from '@/a11y/haptics';
import type { Role } from '@/protocol';
import { colors, fontSize, spacing } from '@/theme';
import { startRideSession } from '@/ws/sync';

interface RoleOption {
  role: Role;
  label: string;
  hint: string;
  href: Href;
  /** Le passager, utilisateur principal, a le bouton jaune. */
  primary: boolean;
}

const OPTIONS: RoleOption[] = [
  {
    role: 'passenger',
    label: 'Passager',
    hint: 'Ouvre l’espace passager, pour commander et suivre une course à la voix.',
    href: '/passager',
    primary: true,
  },
  {
    role: 'driver',
    label: 'Chauffeur',
    hint: 'Ouvre l’espace chauffeur.',
    href: '/chauffeur',
    primary: false,
  },
  {
    role: 'trusted_contact',
    label: 'Proche',
    hint: 'Ouvre l’espace du proche de confiance, pour suivre le trajet.',
    href: '/proche',
    primary: false,
  },
];

export default function RoleChoiceScreen() {
  const choose = (option: RoleOption) => {
    haptics.tap();
    // Même si l'adresse du serveur est mal configurée, on ouvre l'écran : l'indicateur annonce le problème.
    startRideSession(option.role);
    router.push(option.href);
  };

  return (
    <SafeAreaView style={styles.screen}>
      <Text style={styles.title} accessibilityRole="header">
        Rafik
      </Text>
      <Text style={styles.subtitle}>Qui êtes-vous ?</Text>
      <View style={styles.buttons}>
        {OPTIONS.map((option) => (
          <Pressable
            key={option.role}
            accessibilityRole="button"
            accessibilityLabel={option.label}
            accessibilityHint={option.hint}
            onPress={() => choose(option)}
            style={({ pressed }) => [
              styles.button,
              option.primary ? styles.primary : styles.secondary,
              pressed && styles.pressed,
            ]}>
            <Text style={[styles.buttonText, option.primary && styles.primaryText]}>{option.label}</Text>
          </Pressable>
        ))}
      </View>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.background, paddingHorizontal: spacing.lg, paddingBottom: spacing.lg },
  title: { fontSize: fontSize.hero, fontWeight: '800', color: colors.accent, textAlign: 'center', marginTop: spacing.md },
  subtitle: { fontSize: fontSize.large, color: colors.text, textAlign: 'center', marginBottom: spacing.md },
  buttons: { flex: 1, gap: spacing.md },
  // Boutons qui se partagent l'écran : chacun fait bien plus que les 64 px minimum du CLAUDE.md.
  button: { flex: 1, minHeight: 120, borderRadius: 24, alignItems: 'center', justifyContent: 'center' },
  primary: { backgroundColor: colors.accent },
  secondary: { backgroundColor: colors.surface, borderWidth: 3, borderColor: colors.accent },
  pressed: { opacity: 0.8 },
  buttonText: { fontSize: 36, fontWeight: '800', color: colors.text },
  primaryText: { color: colors.onAccent },
});
