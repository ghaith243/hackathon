/**
 * Confirmation de la course (D-03) : la SEULE porte vers une commande.
 *
 * S'ouvre quand une ride_proposal arrive. La proposition est lue à voix haute, puis :
 * - « Oui, je commande » → ride_confirm { accepted: true } ;
 * - « Modifier »         → ride_confirm { accepted: false }, retour au micro pour une nouvelle demande.
 * Le mobile ne commande rien lui-même : il transmet le choix ; le serveur (concierge de B) ne crée la course
 * qu'après un « oui » qui correspond à la proposition en attente et non expirée.
 *
 * Écarts avec le contrat, signalés à A :
 * - « Assistance activée » n'a pas de champ : affiché en dur (le chauffeur attribué a le label d'assistance).
 * - eta_min est l'attente du chauffeur, pas la durée du trajet : on affiche donc « Chauffeur dans N min ».
 */

import { router } from 'expo-router';
import { useEffect, useRef, useState } from 'react';
import { Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import { announce } from '@/a11y/announce';
import * as haptics from '@/a11y/haptics';
import { minutesSpoken, priceDisplay, priceSpoken } from '@/format';
import type { RideProposal } from '@/protocol';
import { useRideStore } from '@/store/rideStore';
import { colors, fontSize, MIN_TOUCH, spacing } from '@/theme';
import { rideSocket } from '@/ws/client';

const ASSISTANCE_LABEL = 'Assistance activée';
const CHOICES_HINT = 'Pour commander, touchez « Oui, je commande ». Sinon, touchez « Modifier ».';

function destinationOf(p: RideProposal): string {
  return p.dropoff.label?.trim() || 'la destination choisie';
}

/** Phrase lue à l'ouverture : celle du serveur (catalogue de B), sinon une phrase composée ici. */
function spokenProposal(p: RideProposal): string {
  const server = p.spoken_text?.trim();
  const main =
    server ||
    `Course vers ${destinationOf(p)}, ${priceSpoken(p.price_millimes)}. ` +
      `Un chauffeur arrive dans ${minutesSpoken(p.eta_min)}.`;
  // « Assistance activée » doit précéder la question finale du serveur (« Confirmez-vous ? »), pas la suivre.
  const question = /\s*Confirmez-vous\s*\?\s*$/i;
  const body = main.replace(question, '').replace(/[.\s]*$/, '');
  return `${body}. ${ASSISTANCE_LABEL}. Confirmez-vous ? ${CHOICES_HINT}`;
}

export default function ConfirmationScreen() {
  const proposal = useRideStore((s) => s.proposal);
  /** Id de la proposition dont le délai local est écoulé (une nouvelle proposition repart à zéro). */
  const [expiredId, setExpiredId] = useState<string | null>(null);
  const expired = !!proposal && expiredId === proposal.proposal_id;
  const answering = useRef(false);

  // Lecture à l'ouverture, et à nouveau si une autre proposition remplace celle-ci.
  useEffect(() => {
    if (!proposal) return;
    answering.current = false;
    haptics.attention();
    announce(spokenProposal(proposal), { interrupt: true });

    // Expiration locale. Si l'horloge du téléphone est décalée (reste ≤ 0 dès l'arrivée), on ne devine pas :
    // le serveur refusera de toute façon un « oui » arrivé trop tard.
    const remaining = Date.parse(proposal.expires_at) - Date.now();
    if (!(remaining > 0)) return;
    const timer = setTimeout(() => {
      setExpiredId(proposal.proposal_id);
      haptics.attention();
      announce('La proposition a expiré. Rien n’a été commandé. Touchez « Refaire ma demande ».', {
        interrupt: true,
      });
    }, remaining);
    return () => clearTimeout(timer);
  }, [proposal]);

  // Plus de proposition (déjà répondue ou effacée) : retour à l'accueil.
  useEffect(() => {
    if (!proposal && router.canGoBack()) router.back();
  }, [proposal]);

  if (!proposal) return <View style={styles.screen} />;

  const answer = (accepted: boolean) => {
    if (answering.current) return; // un double appui n'envoie qu'une réponse
    answering.current = true;
    const sent = rideSocket.send({ type: 'ride_confirm', proposal_id: proposal.proposal_id, accepted });
    if (!sent) {
      answering.current = false;
      haptics.attention();
      announce('Pas de connexion au serveur : votre réponse n’est pas partie. Réessayez dans un instant.', {
        interrupt: true,
      });
      return;
    }
    if (accepted) {
      haptics.confirmation();
      announce('C’est noté, je commande.', { interrupt: true }); // court : l'état de la course suit vite
    } else {
      haptics.tap();
      announce('D’accord, rien n’est commandé. Dites votre nouvelle destination.', { interrupt: true });
    }
    useRideStore.getState().markProposalAnswered(proposal.proposal_id); // ferme l'écran (effet ci-dessus)
  };

  const onRetry = () => {
    haptics.tap();
    announce('D’accord. Dites votre destination.', { interrupt: true });
    useRideStore.getState().markProposalAnswered(proposal.proposal_id);
  };

  const onRepeat = () => {
    haptics.tap();
    announce(spokenProposal(proposal), { interrupt: true });
  };

  const destination = destinationOf(proposal);
  const price = priceDisplay(proposal.price_millimes);
  const eta = `${proposal.eta_min} min`;

  return (
    <SafeAreaView edges={['bottom', 'left', 'right']} style={styles.screen}>
      <ScrollView contentContainerStyle={styles.content}>
        <Text accessibilityRole="header" style={styles.title}>
          {expired ? 'Proposition expirée' : 'Confirmez votre course'}
        </Text>

        <View style={styles.card}>
          <Row label="Destination" value={destination} spoken={`Destination : ${destination}`} big />
          <Row label="Prix" value={price} spoken={`Prix : ${priceSpoken(proposal.price_millimes)}`} />
          <Row
            label="Chauffeur dans"
            value={eta}
            spoken={`Un chauffeur arrive dans ${minutesSpoken(proposal.eta_min)}`}
          />
          <Row label="Assistance" value="Activée" spoken={ASSISTANCE_LABEL} accent />
        </View>

        <Pressable
          accessibilityRole="button"
          accessibilityLabel="Réécouter la proposition"
          onPress={onRepeat}
          style={({ pressed }) => [styles.secondary, pressed && styles.secondaryPressed]}>
          <Text style={styles.secondaryText}>Réécouter</Text>
        </Pressable>

        <View style={styles.spacer} />

        {expired ? (
          <Pressable
            accessibilityRole="button"
            accessibilityLabel="Refaire ma demande"
            accessibilityHint="Retour au bouton pour parler. Rien n’a été commandé."
            onPress={onRetry}
            style={({ pressed }) => [styles.primary, pressed && styles.primaryPressed]}>
            <Text style={styles.primaryText}>Refaire ma demande</Text>
          </Pressable>
        ) : (
          <>
            <Pressable
              accessibilityRole="button"
              accessibilityLabel="Modifier"
              accessibilityHint="Ne commande rien et revient au bouton pour parler."
              onPress={() => answer(false)}
              style={({ pressed }) => [styles.secondary, pressed && styles.secondaryPressed]}>
              <Text style={styles.secondaryText}>Modifier</Text>
            </Pressable>
            <Pressable
              accessibilityRole="button"
              accessibilityLabel="Oui, je commande"
              accessibilityHint={`Commande la course vers ${destination} pour ${priceSpoken(proposal.price_millimes)}.`}
              onPress={() => answer(true)}
              style={({ pressed }) => [styles.primary, pressed && styles.primaryPressed]}>
              <Text style={styles.primaryText}>Oui, je commande</Text>
            </Pressable>
          </>
        )}
      </ScrollView>
    </SafeAreaView>
  );
}

/** Une ligne d'information, lue d'un bloc par le lecteur d'écran (« Prix : 14 dinars 500 »). */
function Row(props: { label: string; value: string; spoken: string; big?: boolean; accent?: boolean }) {
  return (
    <View accessible accessibilityLabel={props.spoken} style={styles.row}>
      <Text style={styles.rowLabel}>{props.label}</Text>
      <Text style={[styles.rowValue, props.big && styles.rowValueBig, props.accent && styles.rowValueAccent]}>
        {props.value}
      </Text>
    </View>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.background },
  content: { flexGrow: 1, padding: spacing.lg, gap: spacing.md },
  title: { fontSize: fontSize.title, fontWeight: '800', color: colors.text },

  card: {
    borderRadius: 20,
    borderWidth: 2,
    borderColor: colors.border,
    backgroundColor: colors.surface,
    padding: spacing.lg,
    gap: spacing.md,
  },
  row: { gap: spacing.xs },
  rowLabel: { fontSize: fontSize.small, color: colors.textSecondary },
  rowValue: { fontSize: fontSize.large, fontWeight: '800', color: colors.text },
  rowValueBig: { fontSize: fontSize.title, color: colors.accent },
  rowValueAccent: { color: colors.success },

  spacer: { flexGrow: 1 },

  secondary: {
    minHeight: MIN_TOUCH,
    borderRadius: 16,
    borderWidth: 2,
    borderColor: colors.accent,
    backgroundColor: colors.surface,
    justifyContent: 'center',
    paddingHorizontal: spacing.lg,
  },
  secondaryPressed: { backgroundColor: colors.surfacePressed },
  secondaryText: { fontSize: fontSize.body, fontWeight: '700', color: colors.accent, textAlign: 'center' },
  primary: {
    minHeight: MIN_TOUCH + 32,
    borderRadius: 20,
    backgroundColor: colors.accent,
    borderWidth: 4,
    borderColor: colors.text,
    justifyContent: 'center',
    paddingHorizontal: spacing.lg,
  },
  primaryPressed: { backgroundColor: colors.accentPressed },
  primaryText: { fontSize: fontSize.hero, fontWeight: '800', color: colors.onAccent, textAlign: 'center' },
});
