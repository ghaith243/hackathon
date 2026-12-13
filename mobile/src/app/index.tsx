/**
 * Choix du rôle : trois très grands boutons. Le rôle est gardé dans le store (en mémoire, pas sur le disque :
 * en démo, on repart volontairement de cet écran à chaque lancement) et la connexion à la course démarre ici.
 */

import { router, type Href } from 'expo-router';
import { StyleSheet, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import * as haptics from '@/a11y/haptics';
import { AppText } from '@/components/ui/AppText';
import { PressableScale } from '@/components/ui/PressableScale';
import { Reveal } from '@/components/ui/Reveal';
import type { Role } from '@/protocol';
import { colors, fonts, fontSize, radius, spacing } from '@/theme';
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
    // Le proche ne rejoint rien ici : il entre d'abord le code du passager (src/ws/pairing.ts, ajout A-14).
    if (option.role !== 'trusted_contact') startRideSession(option.role);
    router.push(option.href);
  };

  return (
    <SafeAreaView style={styles.screen}>
      <Reveal index={0} style={styles.header}>
        <AppText style={styles.brand} accessibilityRole="header">
          Rafik
        </AppText>
        <AppText variant="title">Qui êtes-vous ?</AppText>
      </Reveal>
      <View style={styles.buttons}>
        {OPTIONS.map((option, i) => (
          <Reveal key={option.role} index={i + 1} style={styles.flex}>
            <PressableScale
              accessibilityRole="button"
              accessibilityLabel={option.label}
              accessibilityHint={option.hint}
              onPress={() => choose(option)}
              style={[styles.button, option.primary ? styles.primary : styles.secondary]}>
              <AppText style={[styles.buttonText, option.primary && styles.primaryText]}>{option.label}</AppText>
            </PressableScale>
          </Reveal>
        ))}
      </View>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.background, paddingHorizontal: spacing.lg, paddingBottom: spacing.lg },
  header: { marginTop: spacing.lg, marginBottom: spacing.lg, gap: spacing.xs },
  brand: { fontFamily: fonts.display, fontSize: 64, letterSpacing: -2, lineHeight: 70, color: colors.accent },
  buttons: { flex: 1, gap: spacing.md },
  flex: { flex: 1 },
  // Boutons qui se partagent l'écran : chacun fait bien plus que les 64 px minimum du CLAUDE.md.
  button: { flex: 1, minHeight: 120, borderRadius: radius.lg + 4, justifyContent: 'center', paddingHorizontal: spacing.lg },
  primary: { backgroundColor: colors.accent, borderWidth: 3, borderColor: colors.text },
  secondary: { backgroundColor: colors.surface, borderWidth: 2, borderColor: colors.accent },
  buttonText: { fontFamily: fonts.display, fontSize: fontSize.hero, letterSpacing: -1, color: colors.text },
  primaryText: { color: colors.onAccent },
});
