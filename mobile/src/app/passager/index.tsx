/**
 * Accueil passager, 100 % vocal : tout l'écran sert à parler à Rafik (components/VoiceSurface.tsx).
 *
 * Rien n'est commandé ici : la demande part au concierge (src/voice/talk.ts), sa proposition est lue à voix haute
 * et ouvre la confirmation, où seul un « oui » du passager envoie l'accord (ride_confirm).
 * L'écran ne fait qu'ouvrir les bons écrans au bon moment et dire chaque changement d'état de la course.
 */

import { router, useIsFocused } from 'expo-router';
import { useEffect, useRef } from 'react';
import { StyleSheet, View } from 'react-native';

import { announce } from '@/a11y/announce';
import * as haptics from '@/a11y/haptics';
import { PROXIMITY_START_M } from '@/a11y/proximity';
import { AppText } from '@/components/ui/AppText';
import { BigButton } from '@/components/ui/BigButton';
import { VoiceSurface } from '@/components/VoiceSurface';
import { distanceM } from '@/geo';
import { RIDE_STATE_LABELS } from '@/labels';
import { DEMO_PICKUP } from '@/pending-contract';
import { ON_TRIP, type RideStore, useRideStore, WAITING_FOR_CAR } from '@/store/rideStore';
import { colors, fonts, fontSize, spacing } from '@/theme';
import { say } from '@/voice/answers';

const WELCOME =
  'Bonjour, je suis Rafik. Maintenez l’écran n’importe où, et dites-moi où vous voulez aller. ' +
  'Pour donner un code à votre proche de confiance, touchez l’écran deux fois.';
/** Laisse TalkBack / VoiceOver lire le titre de l'écran avant l'accueil (valeur à ajuster sur téléphone). */
const WELCOME_DELAY_MS = 700;

/**
 * Faut-il ouvrir le dernier mètre ? Oui si le chauffeur est arrivé, si l'agent du dernier mètre a parlé, ou si la
 * voiture est à moins de 50 m du point de prise en charge. Booléen : l'accueil n'est redessiné que quand la réponse
 * change, pas à chaque position GPS.
 */
function lastMeterDue(s: RideStore): boolean {
  if (!s.rideState || !WAITING_FOR_CAR.has(s.rideState)) return false;
  if (s.rideState === 'driver_arrived' || s.lastMeter || s.lastMeterGuide) return true;
  return !!s.vehicle && distanceM(s.vehicle, s.acceptedPickup ?? DEMO_PICKUP) <= PROXIMITY_START_M;
}

/** Ouvre l'écran du code pour le proche : deux touches, action du lecteur d'écran, commande vocale ou bouton. */
function openContactCode(): void {
  router.push('/passager/proche');
}

export default function PassengerHomeScreen() {
  const rideState = useRideStore((s) => s.rideState);
  const configProblem = useRideStore((s) => s.configProblem);
  const proposal = useRideStore((s) => s.proposal);
  const showLastMeter = useRideStore(lastMeterDue);
  // Un écran ouvert par-dessus (confirmation, dernier mètre) parle à sa place : pas de doublon d'annonce.
  const focused = useIsFocused();
  const lastMeterOpened = useRef(false);
  const lastAnnouncedState = useRef<string | null>(null);
  const openedProposal = useRef<string | null>(null);

  useEffect(() => {
    // Déjà à bord (reconnexion en plein trajet) : l'écran de trajet parle, pas l'accueil.
    const timer = setTimeout(() => {
      const state = useRideStore.getState().rideState;
      if (!state || !ON_TRIP.has(state)) say(WELCOME, false);
    }, WELCOME_DELAY_MS);
    return () => clearTimeout(timer);
  }, []);

  useEffect(() => {
    if (configProblem) announce(configProblem, { interrupt: true });
  }, [configProblem]);

  // Chaque changement d'état de la course est dit (sauf le premier, pour ne pas couvrir l'accueil).
  useEffect(() => {
    if (!rideState) return;
    if (focused && lastAnnouncedState.current !== null && lastAnnouncedState.current !== rideState) {
      haptics.attention();
      announce(`${RIDE_STATE_LABELS[rideState]}.`);
    }
    lastAnnouncedState.current = rideState;
    // eslint-disable-next-line react-hooks/exhaustive-deps -- on réagit au changement d'état, pas au focus
  }, [rideState]);

  // Une proposition arrive : elle est déjà lue (src/voice/serverVoice.ts) ; on ouvre la confirmation, une fois.
  useEffect(() => {
    if (!proposal || openedProposal.current === proposal.proposal_id) return;
    openedProposal.current = proposal.proposal_id;
    router.push('/passager/confirmation');
  }, [proposal]);

  // Dernier mètre : ouvert une fois par approche ; ré-armé quand la passagère n'attend plus sa voiture.
  useEffect(() => {
    if (!rideState || !WAITING_FOR_CAR.has(rideState)) lastMeterOpened.current = false;
    if (!showLastMeter || lastMeterOpened.current) return;
    lastMeterOpened.current = true;
    router.push('/passager/dernier-metre');
  }, [showLastMeter, rideState]);

  // À bord : l'écran de trajet (vérifications du gardien, code de détresse). Tant que l'accueil est au premier
  // plan pendant le trajet, on y retourne : une navigation perdue (états qui défilent vite) se rattrape seule.
  useEffect(() => {
    if (rideState && ON_TRIP.has(rideState) && focused) router.push('/passager/trajet');
  }, [rideState, focused]);

  const stateLabel = rideState ? RIDE_STATE_LABELS[rideState] : 'Connexion au serveur';

  return (
    <VoiceSurface
      label={`Rafik. Course : ${stateLabel}.`}
      onDoubleTap={openContactCode}
      actions={[{ name: 'contact_code', label: 'Donner un code à mon proche', run: openContactCode }]}>
      <AppText variant="caption" style={styles.kicker}>
        RAFIK · VOTRE ASSISTANT
      </AppText>
      <AppText variant="hero" accessibilityRole="header">
        Où allez-vous ?
      </AppText>
      <View style={styles.statusRow}>
        <View style={styles.statusDot} />
        <AppText variant="caption">{stateLabel}</AppText>
      </View>
      {configProblem && <AppText style={styles.problem}>{configProblem}</AppText>}
      <BigButton
        variant="quiet"
        label="Mon proche de confiance"
        accessibilityHint="Ouvre l’écran qui donne un code à votre proche pour qu’il suive votre trajet."
        onPress={openContactCode}
      />
    </VoiceSurface>
  );
}

const styles = StyleSheet.create({
  kicker: { fontFamily: fonts.textBold, letterSpacing: 1.5, color: colors.accent },
  statusRow: { flexDirection: 'row', alignItems: 'center', gap: spacing.sm },
  statusDot: { width: 10, height: 10, borderRadius: 5, backgroundColor: colors.accent },
  problem: { fontFamily: fonts.textBold, fontSize: fontSize.small, color: colors.danger },
});
