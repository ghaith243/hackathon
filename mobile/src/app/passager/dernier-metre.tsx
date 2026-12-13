/**
 * Dernier mètre : trouver la bonne voiture, sans regarder l'écran. 100 % vocal.
 *
 * - Guidage parlé : l'agent du dernier mètre de B (`spoken` lm_passenger_…, lu par src/voice/serverVoice.ts)
 *   donne le repère, la direction et le CODE SONORE, le même que celui dit au chauffeur. Sans ces messages
 *   (serveur de démo sans agents), l'écran utilise les données de démonstration et le dit.
 * - Distance : calculée ici entre la voiture (`vehicle_position`) et le point de prise en charge.
 * - Vibrations de proximité (src/a11y/proximity.ts) et radar au même rythme ; la distance n'est dite qu'aux
 *   paliers 50 / 20 / 10 / 5 m ; le code est rappelé à 10 m et à l'arrivée.
 * - Répondre à la voix : maintenir l'écran et dire « je ne trouve pas la voiture » ou « je l'ai trouvée »
 *   (réponse à la question lm- de B, envoyée avec reply_to par src/voice/talk.ts).
 * - Une touche : répéter les indications ; deux touches : appeler le chauffeur.
 */

import { router, useIsFocused } from 'expo-router';
import { useEffect, useMemo, useRef } from 'react';
import { Linking, StyleSheet, View } from 'react-native';
import { useSharedValue, withTiming } from 'react-native-reanimated';

import * as haptics from '@/a11y/haptics';
import { roundDistance, ThresholdTracker, useProximityHaptics, vibrationIntervalMs } from '@/a11y/proximity';
import { ProximityRadar } from '@/components/ProximityRadar';
import { AppText } from '@/components/ui/AppText';
import { VoiceSurface } from '@/components/VoiceSurface';
import { DRIVER_PHONE } from '@/config';
import { spokenPlate } from '@/format';
import { distanceM } from '@/geo';
import { DEMO_DRIVER, DEMO_PICKUP, DEMO_SOUND_CODE } from '@/pending-contract';
import { useRideStore, WAITING_FOR_CAR } from '@/store/rideStore';
import { colors, fonts, fontSize, radius, spacing, surfaceRaised } from '@/theme';
import { say } from '@/voice/answers';

const REMIND_CODE_AT_M = 10;

/** « Salma (démo) » → « Salma » pour la voix. */
const spokenName = (name: string) => name.replace(/\s*\(démo\)\s*/i, '').trim();

export default function LastMeterScreen() {
  const legacy = useRideStore((s) => s.lastMeter);
  const guide = useRideStore((s) => s.lastMeterGuide);
  const vehicle = useRideStore((s) => s.vehicle);
  const pickup = useRideStore((s) => s.acceptedPickup);
  const rideState = useRideStore((s) => s.rideState);

  const fromServer = guide !== null || legacy !== null;
  const driver = legacy?.driver ?? DEMO_DRIVER;
  const code = guide?.code ?? legacy?.sound_code ?? DEMO_SOUND_CODE;
  const landmark = guide?.landmark?.trim() || legacy?.landmark?.trim() || null;
  const name = spokenName(driver.name);
  const arrived = rideState === 'driver_arrived';
  const guiding = rideState === null || WAITING_FOR_CAR.has(rideState);

  const rawDistance = useMemo(() => {
    if (vehicle) return distanceM(vehicle, pickup ?? DEMO_PICKUP);
    return legacy?.distance_m ?? null;
  }, [legacy, vehicle, pickup]);
  const shown = rawDistance === null ? null : roundDistance(rawDistance);

  // --- Vibrations + onde du radar, au même rythme ---
  const wave = useSharedValue(0);
  useProximityHaptics(rawDistance, guiding, () => {
    const interval = rawDistance === null ? null : vibrationIntervalMs(rawDistance);
    wave.value = 0;
    wave.value = withTiming(1, { duration: Math.min(interval ?? 1200, 1200) });
  });

  // --- Voix ---
  const instructions = () => {
    const where = shown === null ? 'Je cherche la position de la voiture.' : `Votre voiture est à environ ${shown} mètres.`;
    if (guide) return `${where} ${guide.text}`; // phrase du serveur : repère, direction, code
    return [
      arrived ? `${name} est là.` : `${name} arrive.`,
      where,
      `${driver.car}, plaque ${spokenPlate(driver.plate)}.`,
      landmark ? `Repère : ${landmark}.` : '',
      `Votre code est ${code}. Le chauffeur doit vous le dire avant que vous montiez.`,
      'Si vous ne trouvez pas la voiture, maintenez l’écran et dites-le.',
    ]
      .filter(Boolean)
      .join(' ');
  };

  const tracker = useRef(new ThresholdTracker());
  const opened = useRef(false);
  const lastState = useRef(rideState);

  // Ouverture : si l'agent de B a déjà parlé, on ne répète pas ; sinon annonce complète (démo).
  useEffect(() => {
    if (opened.current) return;
    opened.current = true;
    if (rawDistance !== null) tracker.current.update(rawDistance);
    haptics.attention();
    if (!guide) say(instructions());
    // eslint-disable-next-line react-hooks/exhaustive-deps -- une seule fois, à l'ouverture
  }, []);

  // Paliers : 50, 20, 10, 5 m. Jamais en continu.
  useEffect(() => {
    if (!opened.current || rawDistance === null || !guiding || arrived) return;
    const crossed = tracker.current.update(rawDistance);
    if (crossed === null) return;
    const reminder = crossed <= REMIND_CODE_AT_M ? ` Demandez le code : ${code}.` : '';
    // Une distance dépassée n'est plus dite ; le rappel du code est retenu en mode discret.
    say(`Encore ${crossed} mètres.${reminder}`, false, 'info', reminder !== '');
  }, [rawDistance, guiding, arrived, code]);

  // À bord : cet écran laisse la place au trajet. Vérifié tant qu'il est au premier plan, pour rattraper un
  // retour perdu quand les états défilent vite (remise à zéro de la démo).
  const focused = useIsFocused();
  useEffect(() => {
    if ((rideState === 'picked_up' || rideState === 'in_progress') && focused && router.canGoBack()) router.back();
  }, [rideState, focused]);

  // Arrivée du chauffeur, puis montée à bord.
  useEffect(() => {
    const previous = lastState.current;
    lastState.current = rideState;
    if (previous === rideState) return;
    if (rideState === 'driver_arrived') {
      haptics.confirmation();
      say(`Votre chauffeur est là. Avant de monter, demandez le code. Le bon code est ${code}.`, true, 'normal', true);
    } else if (rideState === 'picked_up' || rideState === 'in_progress') {
      haptics.confirmation();
      say('Vous êtes à bord. Bon trajet.'); // le retour se fait juste au-dessus
    }
  }, [rideState, code]);

  const onCall = async () => {
    if (!DRIVER_PHONE) {
      haptics.attention();
      say('L’appel du chauffeur n’est pas disponible dans cette démo. Dites « je ne trouve pas la voiture » : il viendra vers vous.');
      return;
    }
    say('J’appelle votre chauffeur.');
    try {
      await Linking.openURL(`tel:${DRIVER_PHONE}`);
    } catch {
      haptics.attention();
      say('Je n’arrive pas à ouvrir l’appel sur ce téléphone.');
    }
  };

  return (
    <VoiceSurface
      compact
      label={`${arrived ? 'Votre chauffeur est là' : 'Votre chauffeur arrive'}. Code : ${code}.`}
      onRepeat={() => say(instructions())}
      onDoubleTap={() => void onCall()}
      actions={[{ name: 'call', label: 'Appeler le chauffeur', run: () => void onCall() }]}>
      <AppText variant="caption" style={styles.kicker}>
        {arrived ? 'VOTRE CHAUFFEUR EST ARRIVÉ' : 'VOTRE CHAUFFEUR APPROCHE'}
        {fromServer ? '' : ' · DÉMO'}
      </AppText>
      <View style={styles.row}>
        <ProximityRadar distanceM={shown} wave={wave} arrived={arrived} />
      </View>
      <View style={styles.codeCard}>
        <AppText style={styles.codeKicker}>CODE SONORE</AppText>
        <AppText variant="code">{code}</AppText>
      </View>
      {landmark && (
        <View style={styles.landmark}>
          <AppText variant="caption">Repère</AppText>
          <AppText variant="bodyBold">{landmark}</AppText>
        </View>
      )}
      {!guide && (
        <View style={styles.carCard}>
          <AppText variant="bodyBold">{driver.car}</AppText>
          <View style={styles.plate}>
            <AppText style={styles.plateText}>{driver.plate}</AppText>
          </View>
        </View>
      )}
    </VoiceSurface>
  );
}

const styles = StyleSheet.create({
  kicker: { fontFamily: fonts.textBold, letterSpacing: 1.5, color: colors.accent },
  row: { alignItems: 'center' },
  carCard: {
    backgroundColor: surfaceRaised,
    borderRadius: radius.lg,
    padding: spacing.md,
    gap: spacing.sm,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
  },
  // Plaque tunisienne stylisée : fond noir, texte blanc, contraste maximal.
  plate: {
    backgroundColor: '#000000',
    borderColor: colors.text,
    borderWidth: 3,
    borderRadius: 10,
    paddingHorizontal: spacing.md,
    paddingVertical: spacing.xs,
  },
  plateText: { fontFamily: fonts.textBold, fontSize: fontSize.body, letterSpacing: 2, color: '#FFFFFF' },
  landmark: { borderLeftWidth: 6, borderLeftColor: colors.accent, paddingLeft: spacing.md, gap: spacing.xs },
  // Carte « glace » : le code sonore est l'information la plus importante, fond clair et texte marine (14,7:1).
  codeCard: { backgroundColor: colors.ice, borderRadius: radius.lg, padding: spacing.md, gap: spacing.xs },
  codeKicker: { fontFamily: fonts.textBold, fontSize: fontSize.small, letterSpacing: 1.5, color: colors.onAccent },
});
