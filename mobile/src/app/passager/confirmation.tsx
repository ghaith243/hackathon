/**
 * Confirmation de la course : la SEULE porte vers une commande. 100 % vocal.
 *
 * La proposition est lue à voix haute dès son arrivée (src/voice/serverVoice.ts). Le passager maintient l'écran
 * et répond « oui » ou « non » ; la règle de src/voice/yesNo.ts décide, et seul un oui clair envoie
 * ride_confirm { accepted: true } (src/voice/answers.ts). Dans le doute, la question est reposée.
 * Secours si la voix ne marche pas : deux touches = oui (geste volontaire, rappelé après deux échecs de la voix) ;
 * avec le lecteur d'écran, actions « Oui, je commande » et « Non ».
 * Le serveur (concierge de B) ne crée la course qu'après un oui qui correspond à la proposition non expirée.
 *
 * eta_min est l'attente du chauffeur, pas la durée du trajet : on affiche donc « Chauffeur dans N min ».
 */

import { router } from 'expo-router';
import { useEffect, useState } from 'react';
import { StyleSheet, View } from 'react-native';

import * as haptics from '@/a11y/haptics';
import { AppText } from '@/components/ui/AppText';
import { VoiceSurface } from '@/components/VoiceSurface';
import { minutesSpoken, priceDisplay, priceSpoken } from '@/format';
import { useRideStore } from '@/store/rideStore';
import { colors, fonts, fontSize, radius, spacing, surfaceRaised } from '@/theme';
import { answerProposal, ASSISTANCE_LABEL, destinationOf, say, spokenProposal } from '@/voice/answers';

export default function ConfirmationScreen() {
  const proposal = useRideStore((s) => s.proposal);
  /** Id de la proposition dont le délai local est écoulé (une nouvelle proposition repart à zéro). */
  const [expiredId, setExpiredId] = useState<string | null>(null);
  const expired = !!proposal && expiredId === proposal.proposal_id;

  // Expiration locale. Horloge du téléphone décalée (reste ≤ 0 dès l'arrivée) : on ne devine pas, le serveur
  // refusera de toute façon un « oui » arrivé trop tard.
  useEffect(() => {
    if (!proposal) return;
    const remaining = Date.parse(proposal.expires_at) - Date.now();
    if (!(remaining > 0)) return;
    const timer = setTimeout(() => {
      setExpiredId(proposal.proposal_id);
      haptics.attention();
      say('La proposition a expiré. Rien n’a été commandé. Maintenez l’écran et redites votre destination.');
      useRideStore.getState().markProposalAnswered(proposal.proposal_id);
    }, remaining);
    return () => clearTimeout(timer);
  }, [proposal]);

  // Plus de proposition (répondue, expirée ou effacée) : retour à l'accueil.
  useEffect(() => {
    if (!proposal && router.canGoBack()) router.back();
  }, [proposal]);

  if (!proposal) return <View style={styles.screen} />;

  const destination = destinationOf(proposal);
  const [dinars, millimes] = priceDisplay(proposal.price_millimes).replace(' DT', '').split(',');

  return (
    <VoiceSurface
      compact
      label={`Course vers ${destination}, ${priceSpoken(proposal.price_millimes)}. Répondez oui ou non.`}
      onRepeat={() => say(spokenProposal(proposal))}
      onDoubleTap={() => answerProposal(true)}
      actions={[
        { name: 'yes', label: 'Oui, je commande', run: () => answerProposal(true) },
        { name: 'no', label: 'Non, ne rien commander', run: () => answerProposal(false) },
      ]}>
      <AppText variant="caption" style={styles.kicker}>
        {expired ? 'PROPOSITION EXPIRÉE' : 'DITES « OUI » OU « NON »'}
      </AppText>
      <AppText variant="hero" accessibilityRole="header" numberOfLines={2}>
        {destination}
      </AppText>
      <View style={styles.priceRow}>
        <AppText variant="number">{dinars}</AppText>
        <AppText style={styles.priceDecimals}>,{millimes} DT</AppText>
      </View>
      <View style={styles.facts}>
        <Fact label="Chauffeur dans" value={`${proposal.eta_min} min`} spoken={minutesSpoken(proposal.eta_min)} />
        <Fact label="Assistance" value="Activée" spoken={ASSISTANCE_LABEL} accent />
      </View>
    </VoiceSurface>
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
  kicker: { fontFamily: fonts.textBold, letterSpacing: 1.5, color: colors.accent },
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
});
