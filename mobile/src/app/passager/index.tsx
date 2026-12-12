/**
 * Accueil passager (D-02). Utilisable sans regarder l'écran :
 * - avec TalkBack / VoiceOver : ordre de lecture = ordre visuel, chaque bouton a libellé, rôle et indice ;
 * - sans lecteur d'écran : chaque appui est annoncé par la synthèse vocale (src/a11y/announce.ts).
 * Jamais de silence : chaque appui vibre ET parle ; un message d'accueil est annoncé à l'ouverture.
 *
 * Pas de logique de voix ici (D-03) : le bouton central annonce seulement « Je vous écoute ».
 */

import { useEffect, useRef } from 'react';
import { Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import { announce } from '@/a11y/announce';
import * as haptics from '@/a11y/haptics';
import { FAVORITES, type Favorite } from '@/favorites';
import { RIDE_STATE_LABELS } from '@/labels';
import { useRideStore } from '@/store/rideStore';
import { colors, fontSize, MIC_SIZE, MIN_TOUCH, spacing } from '@/theme';

const WELCOME =
  'Bonjour. Espace passager. Le bouton pour parler est au centre de l’écran. ' +
  'Vos destinations favorites sont en dessous.';
/** Laisse TalkBack / VoiceOver lire le titre de l'écran avant l'accueil (valeur à ajuster sur téléphone). */
const WELCOME_DELAY_MS = 700;

export default function PassengerHomeScreen() {
  const rideState = useRideStore((s) => s.rideState);
  const configProblem = useRideStore((s) => s.configProblem);
  const lastAnnouncedState = useRef<string | null>(null);

  // Message d'accueil à l'ouverture.
  useEffect(() => {
    const timer = setTimeout(() => announce(WELCOME), WELCOME_DELAY_MS);
    return () => clearTimeout(timer);
  }, []);

  // Chaque changement d'état de la course est annoncé. Le premier état reçu (à l'entrée dans la course)
  // n'est pas annoncé pour ne pas couvrir l'accueil : il reste lisible dans la ligne d'état.
  useEffect(() => {
    if (!rideState) return;
    if (lastAnnouncedState.current !== null && lastAnnouncedState.current !== rideState) {
      haptics.attention();
      announce(`Course : ${RIDE_STATE_LABELS[rideState]}.`, { interrupt: true });
    }
    lastAnnouncedState.current = rideState;
  }, [rideState]);

  const onTalk = () => {
    haptics.tap();
    announce('Je vous écoute.', { interrupt: true });
  };

  const onFavorite = (favorite: Favorite) => {
    haptics.tap();
    announce(`Destination : ${favorite.name}, ${favorite.detail}. La commande arrive bientôt.`, {
      interrupt: true,
    });
  };

  const stateLabel = rideState ? RIDE_STATE_LABELS[rideState] : 'En attente du serveur';

  return (
    <SafeAreaView edges={['bottom', 'left', 'right']} style={styles.screen}>
      <ScrollView contentContainerStyle={styles.content}>
        <View>
          <Text accessibilityRole="header" style={styles.title}>
            Où allez-vous ?
          </Text>
          <Text
            accessibilityLabel={`État de la course : ${stateLabel}`}
            style={styles.status}>
            {stateLabel}
          </Text>
          {configProblem && (
            <Text accessibilityRole="alert" style={styles.problem}>
              {configProblem}
            </Text>
          )}
        </View>

        <View style={styles.micZone}>
          <Pressable
            accessibilityRole="button"
            accessibilityLabel="Appuyez et parlez"
            accessibilityHint="Lance l’écoute de votre demande de course."
            onPress={onTalk}
            style={({ pressed }) => [styles.mic, pressed && styles.micPressed]}>
            <Text style={styles.micText}>Appuyez{'\n'}et parlez</Text>
          </Pressable>
        </View>

        <View style={styles.favorites}>
          <Text accessibilityRole="header" style={styles.sectionTitle}>
            Destinations favorites
          </Text>
          {FAVORITES.map((favorite) => (
            <Pressable
              key={favorite.id}
              accessibilityRole="button"
              accessibilityLabel={`${favorite.name}, ${favorite.detail}`}
              accessibilityHint={`Prépare une course vers ${favorite.name}.`}
              onPress={() => onFavorite(favorite)}
              style={({ pressed }) => [styles.favorite, pressed && styles.favoritePressed]}>
              <Text style={styles.favoriteName}>{favorite.name}</Text>
              <Text style={styles.favoriteDetail}>{favorite.detail}</Text>
            </Pressable>
          ))}
        </View>

        <Text style={styles.footer}>Dites « annuler » à tout moment</Text>
      </ScrollView>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.background },
  content: { flexGrow: 1, padding: spacing.lg, gap: spacing.lg },
  title: { fontSize: fontSize.title, fontWeight: '800', color: colors.text },
  status: { fontSize: fontSize.small, color: colors.textSecondary, marginTop: spacing.xs },
  problem: { fontSize: fontSize.small, fontWeight: '700', color: colors.danger, marginTop: spacing.sm },

  micZone: { flexGrow: 1, alignItems: 'center', justifyContent: 'center', paddingVertical: spacing.md },
  mic: {
    width: MIC_SIZE,
    height: MIC_SIZE,
    borderRadius: MIC_SIZE / 2,
    backgroundColor: colors.accent,
    alignItems: 'center',
    justifyContent: 'center',
    borderWidth: 6,
    borderColor: colors.text,
  },
  micPressed: { backgroundColor: colors.accentPressed, transform: [{ scale: 0.97 }] },
  micText: { fontSize: fontSize.large, fontWeight: '800', color: colors.onAccent, textAlign: 'center' },

  favorites: { gap: spacing.md },
  sectionTitle: { fontSize: fontSize.body, fontWeight: '700', color: colors.text },
  favorite: {
    minHeight: MIN_TOUCH + 8,
    borderRadius: 16,
    borderWidth: 2,
    borderColor: colors.accent,
    backgroundColor: colors.surface,
    paddingHorizontal: spacing.lg,
    paddingVertical: spacing.md,
    justifyContent: 'center',
  },
  favoritePressed: { backgroundColor: colors.surfacePressed },
  favoriteName: { fontSize: fontSize.large, fontWeight: '800', color: colors.accent },
  favoriteDetail: { fontSize: fontSize.small, color: colors.text },

  footer: { fontSize: fontSize.body, color: colors.textSecondary, textAlign: 'center', paddingVertical: spacing.sm },
});
