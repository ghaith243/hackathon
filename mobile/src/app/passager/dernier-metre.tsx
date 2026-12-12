/**
 * Dernier mètre (D-04) : trouver la bonne voiture, sans regarder l'écran.
 *
 * - Distance : celle du serveur (`last_meter`, contrat en attente) ; à défaut, calculée ici entre la voiture
 *   (`vehicle_position`) et le point de prise en charge (course acceptée, sinon celui de la démo de A).
 * - Vibrations de proximité (src/a11y/proximity.ts) et radar qui pulse au même rythme.
 * - Voix : annonce complète à l'ouverture, puis seulement aux paliers 50 / 20 / 10 / 5 m ; le code sonore est
 *   rappelé à 10 m et à l'arrivée. « Répéter les indications » relit tout.
 * - Le code sonore est une sécurité : la passagère ne monte que si le chauffeur le dit. On le lui rappelle
 *   à chaque étape, sans jamais le faire dire par l'app au chauffeur.
 *
 * Mise en page : informations défilables en haut, deux gros boutons TOUJOURS en bas (même place, mémoire du geste).
 */

import { router } from 'expo-router';
import { useEffect, useMemo, useRef } from 'react';
import { Linking, ScrollView, StyleSheet, View } from 'react-native';
import { useSharedValue, withTiming } from 'react-native-reanimated';
import { SafeAreaView } from 'react-native-safe-area-context';

import { announce } from '@/a11y/announce';
import * as haptics from '@/a11y/haptics';
import { roundDistance, ThresholdTracker, useProximityHaptics, vibrationIntervalMs } from '@/a11y/proximity';
import { ProximityRadar } from '@/components/ProximityRadar';
import { AppText } from '@/components/ui/AppText';
import { BigButton } from '@/components/ui/BigButton';
import { Reveal } from '@/components/ui/Reveal';
import { DRIVER_PHONE } from '@/config';
import { spokenPlate } from '@/format';
import { distanceM } from '@/geo';
import { DEMO_DRIVER, DEMO_PICKUP, DEMO_SOUND_CODE } from '@/pending-contract';
import { useRideStore, WAITING_FOR_CAR } from '@/store/rideStore';
import { colors, fonts, fontSize, radius, spacing, surfaceRaised } from '@/theme';

const REMIND_CODE_AT_M = 10;

/** « Salma (démo) » → « Salma » pour la voix. */
const spokenName = (name: string) => name.replace(/\s*\(démo\)\s*/i, '').trim();

export default function LastMeterScreen() {
  const lastMeter = useRideStore((s) => s.lastMeter);
  const vehicle = useRideStore((s) => s.vehicle);
  const pickup = useRideStore((s) => s.acceptedPickup);
  const rideState = useRideStore((s) => s.rideState);

  const fromServer = lastMeter !== null;
  const driver = lastMeter?.driver ?? DEMO_DRIVER;
  const code = lastMeter?.sound_code ?? DEMO_SOUND_CODE;
  const landmark = lastMeter?.landmark?.trim() || null;
  const name = spokenName(driver.name);
  const arrived = rideState === 'driver_arrived';
  const guiding = rideState === null || WAITING_FOR_CAR.has(rideState);

  const rawDistance = useMemo(() => {
    if (lastMeter) return lastMeter.distance_m;
    if (!vehicle) return null;
    return distanceM(vehicle, pickup ?? DEMO_PICKUP);
  }, [lastMeter, vehicle, pickup]);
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
    const where = shown === null ? 'Je cherche la position de la voiture.' : `À environ ${shown} mètres.`;
    return [
      arrived ? `${name} est là.` : `${name} arrive.`,
      where,
      `${driver.car}, plaque ${spokenPlate(driver.plate)}.`,
      landmark ? `Repère : ${landmark}.` : '',
      `Votre code est ${code}. Le chauffeur doit vous le dire avant que vous montiez.`,
    ]
      .filter(Boolean)
      .join(' ');
  };

  const tracker = useRef(new ThresholdTracker());
  const opened = useRef(false);
  const lastState = useRef(rideState);

  // Ouverture : annonce complète. Les paliers déjà franchis à l'ouverture sont marqués « dits ».
  useEffect(() => {
    if (opened.current) return;
    opened.current = true;
    if (rawDistance !== null) tracker.current.update(rawDistance);
    haptics.attention();
    announce(instructions(), { interrupt: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- une seule fois, à l'ouverture
  }, []);

  // Paliers : 50, 20, 10, 5 m. Jamais en continu.
  useEffect(() => {
    if (!opened.current || rawDistance === null || !guiding || arrived) return;
    const crossed = tracker.current.update(rawDistance);
    if (crossed === null) return;
    const reminder = crossed <= REMIND_CODE_AT_M ? ` Demandez le code : ${code}.` : '';
    announce(`${crossed} mètres.${reminder}`, { interrupt: true });
  }, [rawDistance, guiding, arrived, code]);

  // Arrivée du chauffeur, puis montée à bord.
  useEffect(() => {
    const previous = lastState.current;
    lastState.current = rideState;
    if (previous === rideState) return;
    if (rideState === 'driver_arrived') {
      haptics.confirmation();
      announce(`${name} est là. Avant de monter, demandez le code. Le bon code est ${code}.`, {
        interrupt: true,
      });
    } else if (rideState === 'picked_up' || rideState === 'in_progress') {
      haptics.confirmation();
      announce('Vous êtes à bord. Bon trajet.', { interrupt: true });
      if (router.canGoBack()) router.back();
    }
  }, [rideState, name, code]);

  const onRepeat = () => announce(instructions(), { interrupt: true });

  const onCall = async () => {
    if (!DRIVER_PHONE) {
      haptics.attention();
      announce('L’appel du chauffeur n’est pas disponible dans cette démo.', { interrupt: true });
      return;
    }
    announce(`J’appelle ${name}.`, { interrupt: true });
    try {
      await Linking.openURL(`tel:${DRIVER_PHONE}`);
    } catch {
      haptics.attention();
      announce('Je n’arrive pas à ouvrir l’appel sur ce téléphone.', { interrupt: true });
    }
  };

  return (
    <SafeAreaView edges={['bottom', 'left', 'right']} style={styles.screen}>
      <ScrollView contentContainerStyle={styles.content}>
        <Reveal index={0}>
          <AppText variant="caption" style={styles.kicker}>
            {arrived ? 'VOTRE CHAUFFEUR EST ARRIVÉ' : 'VOTRE CHAUFFEUR APPROCHE'}
          </AppText>
          <AppText variant="hero" accessibilityRole="header">
            {arrived ? `${name} est là` : `${name} arrive`}
          </AppText>
          {!fromServer && (
            <AppText variant="caption" style={styles.demo}>
              Données de démonstration
            </AppText>
          )}
        </Reveal>

        <Reveal index={1}>
          <View
            accessible
            accessibilityLabel={`Voiture : ${driver.car}. Plaque : ${spokenPlate(driver.plate)}.`}
            style={styles.carCard}>
            <AppText variant="bodyBold" style={styles.car}>
              {driver.car}
            </AppText>
            <View style={styles.plate}>
              <AppText style={styles.plateText}>{driver.plate}</AppText>
            </View>
          </View>
        </Reveal>

        <Reveal index={2}>
          <ProximityRadar distanceM={shown} wave={wave} arrived={arrived} />
        </Reveal>

        {landmark && (
          <Reveal index={3}>
            <View accessible accessibilityLabel={`Repère : ${landmark}`} style={styles.landmark}>
              <AppText variant="caption">Repère</AppText>
              <AppText variant="bodyBold">{landmark}</AppText>
            </View>
          </Reveal>
        )}

        <Reveal index={4}>
          <View
            accessible
            accessibilityLabel={`Code sonore : ${code}. Le chauffeur doit vous le dire avant que vous montiez.`}
            style={styles.codeCard}>
            <AppText style={styles.codeKicker}>CODE SONORE</AppText>
            <AppText variant="code">{code}</AppText>
            <AppText style={styles.codeHelp}>Le chauffeur doit vous le dire avant que vous montiez.</AppText>
          </View>
        </Reveal>
      </ScrollView>

      <View style={styles.actions}>
        <BigButton
          label="Répéter les indications"
          accessibilityHint="Relit la distance, la voiture, le repère et le code."
          variant="secondary"
          onPress={onRepeat}
        />
        <BigButton
          label="Appeler le chauffeur"
          accessibilityHint={DRIVER_PHONE ? `Ouvre l’appel vers ${name}.` : 'Appel indisponible dans cette démo.'}
          variant="primary"
          size="large"
          onPress={() => void onCall()}
        />
      </View>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.background },
  content: { padding: spacing.lg, gap: spacing.lg, paddingBottom: spacing.xl },
  kicker: { fontFamily: fonts.textBold, letterSpacing: 1.5, color: colors.accent, marginBottom: spacing.xs },
  demo: { marginTop: spacing.xs },

  carCard: {
    backgroundColor: surfaceRaised,
    borderRadius: radius.lg,
    padding: spacing.lg,
    gap: spacing.md,
    alignItems: 'flex-start',
  },
  car: { fontSize: fontSize.large },
  // Plaque tunisienne stylisée : fond noir, texte blanc, contraste maximal.
  plate: {
    backgroundColor: '#000000',
    borderColor: colors.text,
    borderWidth: 3,
    borderRadius: 10,
    paddingHorizontal: spacing.md,
    paddingVertical: spacing.sm,
  },
  plateText: { fontFamily: fonts.textBold, fontSize: fontSize.title, letterSpacing: 2, color: '#FFFFFF' },

  landmark: {
    borderLeftWidth: 6,
    borderLeftColor: colors.accent,
    paddingLeft: spacing.md,
    gap: spacing.xs,
  },

  codeCard: {
    backgroundColor: colors.accent,
    borderRadius: radius.lg,
    padding: spacing.lg,
    gap: spacing.xs,
  },
  codeKicker: { fontFamily: fonts.textBold, fontSize: fontSize.small, letterSpacing: 1.5, color: colors.onAccent },
  codeHelp: { fontFamily: fonts.text, fontSize: fontSize.small, lineHeight: 24, color: colors.onAccent },

  actions: {
    paddingHorizontal: spacing.lg,
    paddingTop: spacing.md,
    paddingBottom: spacing.md,
    gap: spacing.md,
    borderTopWidth: 1,
    borderTopColor: colors.border,
    backgroundColor: colors.background,
  },
});
