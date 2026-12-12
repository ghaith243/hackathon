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
import { ScrollView, StyleSheet, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import { announce } from '@/a11y/announce';
import * as haptics from '@/a11y/haptics';
import { AppText } from '@/components/ui/AppText';
import { BigButton } from '@/components/ui/BigButton';
import { Reveal } from '@/components/ui/Reveal';
import { minutesSpoken, priceDisplay, priceSpoken } from '@/format';
import type { RideProposal } from '@/protocol';
import { useRideStore } from '@/store/rideStore';
import { colors, fonts, fontSize, radius, spacing, surfaceRaised } from '@/theme';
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
      useRideStore.getState().setAcceptedPickup(proposal.pickup);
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
  const [dinars, millimes] = priceDisplay(proposal.price_millimes).replace(' DT', '').split(',');

  return (
    <SafeAreaView edges={['bottom', 'left', 'right']} style={styles.screen}>
      <ScrollView contentContainerStyle={styles.content}>
        <Reveal index={0}>
          <AppText variant="caption" style={styles.kicker}>
            {expired ? 'PROPOSITION EXPIRÉE' : 'CONFIRMEZ VOTRE COURSE'}
          </AppText>
          <AppText variant="hero" accessibilityRole="header">
            {destination}
          </AppText>
        </Reveal>

        <Reveal index={1}>
          <View
            accessible
            accessibilityLabel={`Prix : ${priceSpoken(proposal.price_millimes)}`}
            style={styles.priceRow}>
            <AppText variant="number">{dinars}</AppText>
            <AppText style={styles.priceDecimals}>,{millimes} DT</AppText>
          </View>
        </Reveal>

        <Reveal index={2} style={styles.facts}>
          <Fact
            label="Chauffeur dans"
            value={`${proposal.eta_min} min`}
            spoken={`Un chauffeur arrive dans ${minutesSpoken(proposal.eta_min)}`}
          />
          <Fact label="Assistance" value="Activée" spoken={ASSISTANCE_LABEL} accent />
        </Reveal>

        <Reveal index={3}>
          <BigButton
            label="Réécouter"
            accessibilityLabel="Réécouter la proposition"
            variant="quiet"
            silentHaptic
            onPress={onRepeat}
          />
        </Reveal>
      </ScrollView>

      <View style={styles.actions}>
        {expired ? (
          <BigButton
            label="Refaire ma demande"
            accessibilityHint="Retour au bouton pour parler. Rien n’a été commandé."
            variant="primary"
            size="large"
            silentHaptic
            onPress={onRetry}
          />
        ) : (
          <>
            <BigButton
              label="Modifier"
              accessibilityHint="Ne commande rien et revient au bouton pour parler."
              silentHaptic
              onPress={() => answer(false)}
            />
            <BigButton
              label="Oui, je commande"
              accessibilityHint={`Commande la course vers ${destination} pour ${priceSpoken(proposal.price_millimes)}.`}
              variant="primary"
              size="large"
              silentHaptic
              onPress={() => answer(true)}
            />
          </>
        )}
      </View>
    </SafeAreaView>
  );
}

/** Une information, lue d'un bloc par le lecteur d'écran (« Un chauffeur arrive dans 4 minutes »). */
function Fact(props: { label: string; value: string; spoken: string; accent?: boolean }) {
  return (
    <View accessible accessibilityLabel={props.spoken} style={styles.fact}>
      <AppText variant="caption">{props.label}</AppText>
      <AppText style={[styles.factValue, props.accent && styles.factAccent]}>{props.value}</AppText>
    </View>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.background },
  content: { padding: spacing.lg, gap: spacing.lg },
  kicker: { fontFamily: fonts.textBold, letterSpacing: 1.5, color: colors.accent, marginBottom: spacing.xs },
  priceRow: { flexDirection: 'row', alignItems: 'flex-end' },
  priceDecimals: {
    fontFamily: fonts.display,
    fontSize: fontSize.title,
    color: colors.accent,
    marginBottom: spacing.md,
    marginLeft: spacing.xs,
  },
  facts: { flexDirection: 'row', gap: spacing.md },
  fact: { flex: 1, backgroundColor: surfaceRaised, borderRadius: radius.lg, padding: spacing.md, gap: spacing.xs },
  factValue: { fontFamily: fonts.display, fontSize: fontSize.title, letterSpacing: -0.5, color: colors.text },
  factAccent: { color: colors.success },
  actions: {
    paddingHorizontal: spacing.lg,
    paddingVertical: spacing.md,
    gap: spacing.md,
    borderTopWidth: 1,
    borderTopColor: colors.border,
  },
});
