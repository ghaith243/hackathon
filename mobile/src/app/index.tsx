/**
 * Choix du rôle : trois très grands boutons. Le rôle est gardé dans le store (en mémoire, pas sur le disque :
 * en démo, on repart volontairement de cet écran à chaque lancement) et la connexion à la course démarre ici.
 */

import * as Haptics from 'expo-haptics';
import { router, type Href } from 'expo-router';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import type { Role } from '@/protocol';
import { startRideSession } from '@/ws/sync';

interface RoleOption {
  role: Role;
  label: string;
  hint: string;
  href: Href;
  color: string;
}

const OPTIONS: RoleOption[] = [
  {
    role: 'passenger',
    label: 'Passager',
    hint: 'Ouvre l’espace passager, pour commander et suivre une course à la voix.',
    href: '/passager',
    color: '#0B4F9C',
  },
  {
    role: 'driver',
    label: 'Chauffeur',
    hint: 'Ouvre l’espace chauffeur.',
    href: '/chauffeur',
    color: '#1E5E2E',
  },
  {
    role: 'trusted_contact',
    label: 'Proche',
    hint: 'Ouvre l’espace du proche de confiance, pour suivre le trajet.',
    href: '/proche',
    color: '#6B2A7A',
  },
];

export default function RoleChoiceScreen() {
  const choose = (option: RoleOption) => {
    Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Medium).catch(() => {});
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
              { backgroundColor: option.color },
              pressed && styles.pressed,
            ]}>
            <Text style={styles.buttonText}>{option.label}</Text>
          </Pressable>
        ))}
      </View>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: '#FFFFFF', paddingHorizontal: 20, paddingBottom: 20 },
  title: { fontSize: 40, fontWeight: '800', color: '#111111', textAlign: 'center', marginTop: 12 },
  subtitle: { fontSize: 24, color: '#333333', textAlign: 'center', marginBottom: 16 },
  buttons: { flex: 1, gap: 16 },
  // Boutons qui se partagent l'écran : chacun fait bien plus que les 64 px minimum du CLAUDE.md.
  button: { flex: 1, minHeight: 120, borderRadius: 24, alignItems: 'center', justifyContent: 'center' },
  pressed: { opacity: 0.8 },
  buttonText: { fontSize: 36, fontWeight: '800', color: '#FFFFFF' },
});
