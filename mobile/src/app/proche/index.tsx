/**
 * Proche (E-02) : suivi du trajet, avec des données EN DUR (src/proche/demo.ts).
 *
 * Le proche est voyant et souvent loin : l'écran doit rassurer sans inquiéter. Ordre de lecture :
 * 1. l'état en une phrase (bandeau vert, point « en direct ») ;
 * 2. la carte (emplacement réservé, E-06) ;
 * 3. qui conduit (chauffeur, voiture, plaque) ;
 * 4. les étapes horodatées ;
 * 5. les actions (appeler, commander pour elle) ;
 * 6. le rappel que c'est la passagère qui a choisi de partager.
 *
 * Pas de serveur à cette étape : les actions sont simulées et le disent (« Démo : … »). Aucun lien tel: vers un faux
 * numéro, qui pourrait sonner chez une vraie personne.
 */

import { router, useFocusEffect } from 'expo-router';
import { useCallback, useEffect, useState } from 'react';
import { Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';
import Animated, {
  cancelAnimation,
  Easing,
  useAnimatedStyle,
  useReducedMotion,
  useSharedValue,
  withRepeat,
  withTiming,
} from 'react-native-reanimated';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import * as haptics from '@/a11y/haptics';
import { PressableScale } from '@/components/ui/PressableScale';
import { Reveal } from '@/components/ui/Reveal';
import { DEMO_TRIP, takePendingNotice } from '@/proche/demo';
import { Notice } from '@/proche/Notice';
import { CONTACT_BUTTON_HEIGHT, contactColors, contactFont, fonts, radius, spacing } from '@/proche/theme';
import { MIN_TOUCH } from '@/theme';

const trip = DEMO_TRIP;

export default function ContactTrackingScreen() {
  const insets = useSafeAreaInsets();
  const [notice, setNotice] = useState<string | null>(null);
  const hideNotice = useCallback(() => setNotice(null), []);

  // En revenant d'une alerte (« C'est une fausse alerte »), on affiche le message laissé par l'autre écran.
  useFocusEffect(
    useCallback(() => {
      const pending = takePendingNotice();
      if (pending) setNotice(pending);
    }, []),
  );

  const simulate = (message: string) => {
    haptics.tap();
    setNotice(message);
  };

  return (
    <View style={styles.screen}>
      {notice ? <Notice message={notice} onHide={hideNotice} /> : null}
      <ScrollView contentContainerStyle={[styles.content, { paddingBottom: insets.bottom + spacing.lg }]}>
        <Reveal index={0}>
          <StatusBanner />
        </Reveal>

        <Reveal index={1}>
          <MapPlaceholder />
        </Reveal>

        <Reveal index={2}>
          <View
            style={[styles.card, styles.driver]}
            accessible
            accessibilityLabel={`Chauffeur : ${trip.driverName}. Voiture : ${trip.car}, plaque ${trip.plate}.`}>
            <View style={styles.avatar}>
              <Text style={styles.avatarText}>{trip.driverName.charAt(0)}</Text>
            </View>
            <View style={styles.driverBody}>
              <Text style={styles.cardLabel}>Chauffeur</Text>
              <Text style={styles.driverName}>{trip.driverName}</Text>
              <Text style={styles.cardSub}>{trip.car}</Text>
            </View>
            <View style={styles.plate}>
              <Text style={styles.plateText}>{trip.plate}</Text>
            </View>
          </View>
        </Reveal>

        <Reveal index={3}>
          <View style={styles.card}>
            <Text style={styles.cardLabel} accessibilityRole="header">
              Étapes
            </Text>
            {trip.steps.map((step, i) => (
              <TimelineStep key={step.id} {...step} last={i === trip.steps.length - 1} />
            ))}
          </View>
        </Reveal>

        <Reveal index={4} style={styles.actions}>
          <PressableScale
            onPress={() => simulate(`Démo : appel simulé vers ${trip.passengerName}.`)}
            accessibilityRole="button"
            accessibilityLabel={`Appeler ${trip.passengerName}`}
            style={[styles.button, styles.primary]}>
            <Text style={[styles.buttonText, styles.primaryText]}>Appeler {trip.passengerName}</Text>
          </PressableScale>
          <PressableScale
            onPress={() => simulate(`Démo : la commande pour ${trip.passengerName} arrive bientôt.`)}
            accessibilityRole="button"
            accessibilityLabel={`Commander une course pour ${trip.passengerName}`}
            style={[styles.button, styles.secondary]}>
            <Text style={[styles.buttonText, styles.secondaryText]}>Commander pour elle</Text>
          </PressableScale>
        </Reveal>

        <Reveal index={5}>
          <View style={styles.consent} accessible accessibilityLabel={`${trip.passengerName} a choisi de partager ce trajet avec vous.`}>
            <Text style={styles.consentIcon} importantForAccessibility="no">
              🔒
            </Text>
            <Text style={styles.consentText}>
              {trip.passengerName} a choisi de partager ce trajet avec vous.
            </Text>
          </View>
        </Reveal>

        <Pressable
          onPress={() => router.push('/proche/alerte')}
          accessibilityRole="link"
          accessibilityLabel="Simuler une alerte (démo)"
          style={styles.demoLink}>
          <Text style={styles.demoLinkText}>Simuler une alerte (démo)</Text>
        </Pressable>
      </ScrollView>
    </View>
  );
}

/** Bandeau d'état : une phrase, l'heure d'arrivée, et un point vert « en direct » qui respire (seule boucle). */
function StatusBanner() {
  const reduceMotion = useReducedMotion();
  const t = useSharedValue(0);

  useEffect(() => {
    if (!reduceMotion) t.set(withRepeat(withTiming(1, { duration: 2000, easing: Easing.out(Easing.quad) }), -1, false));
    return () => cancelAnimation(t);
  }, [reduceMotion, t]);

  const ring = useAnimatedStyle(() => ({
    opacity: reduceMotion ? 0 : 0.6 * (1 - t.get()),
    transform: [{ scale: 1 + t.get() * 1.6 }],
  }));

  return (
    <View
      style={styles.banner}
      accessible
      accessibilityRole="summary"
      accessibilityLabel={`${trip.passengerName} est en route, tout va bien. Arrivée à ${trip.arrivalTime}.`}>
      <View style={styles.liveRow}>
        <View style={styles.liveDotBox}>
          <Animated.View style={[styles.liveRing, ring]} />
          <View style={styles.liveDot} />
        </View>
        <Text style={styles.liveText}>EN DIRECT</Text>
      </View>
      <Text style={styles.bannerTitle}>
        {trip.passengerName} est en route,{'\n'}tout va bien
      </Text>
      <Text style={styles.bannerSub}>
        Arrivée à <Text style={styles.bannerTime}>{trip.arrivalTime}</Text> · {trip.destination}
      </Text>
    </View>
  );
}

/**
 * Emplacement réservé de la carte (E-06) : un trajet dessiné, le départ, la voiture, l'arrivée. Statique : on ne fait
 * pas bouger une voiture qui ne correspond à aucune vraie position.
 */
function MapPlaceholder() {
  const dots = Array.from({ length: 9 }, (_, i) => i / 8);
  return (
    <View
      style={styles.map}
      accessible
      accessibilityRole="image"
      accessibilityLabel="Emplacement de la carte en direct, bientôt disponible.">
      {dots.map((p) => (
        <View
          key={p}
          style={[
            styles.mapDot,
            { left: `${12 + p * 72}%`, top: `${72 - p * 46 - Math.sin(p * Math.PI) * 14}%` },
            p <= 0.5 && styles.mapDotDone,
          ]}
        />
      ))}
      <View style={[styles.mapPin, styles.mapStart, { left: '10%', top: '68%' }]} />
      <View style={[styles.mapCar, { left: '45%', top: '36%' }]} />
      <View style={[styles.mapPin, styles.mapEnd, { left: '82%', top: '22%' }]} />
      <View style={styles.mapTag}>
        <Text style={styles.mapTagText}>Carte en direct · bientôt</Text>
      </View>
    </View>
  );
}

function TimelineStep({ label, time, done, last }: { label: string; time: string; done: boolean; last: boolean }) {
  return (
    <View
      style={styles.step}
      accessible
      accessibilityLabel={`${label}, ${time}${done ? ', fait' : ', à venir'}`}>
      <View style={styles.rail}>
        <View style={[styles.node, done ? styles.nodeDone : styles.nodeNext]}>
          {done ? <Text style={styles.nodeTick}>✓</Text> : null}
        </View>
        {last ? null : <View style={[styles.railLine, done && styles.railLineDone]} />}
      </View>
      <View style={styles.stepBody}>
        <Text style={[styles.stepLabel, !done && styles.stepLabelNext]}>{label}</Text>
      </View>
      <Text style={[styles.stepTime, !done && styles.stepTimeNext]}>{time}</Text>
    </View>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: contactColors.background },
  content: { padding: spacing.md, gap: spacing.md },

  banner: {
    padding: spacing.md,
    borderRadius: radius.lg,
    backgroundColor: contactColors.okBackground,
    borderWidth: 1,
    borderColor: contactColors.ok,
    gap: spacing.xs,
  },
  liveRow: { flexDirection: 'row', alignItems: 'center', gap: spacing.sm },
  liveDotBox: { width: 14, height: 14, alignItems: 'center', justifyContent: 'center' },
  liveRing: { position: 'absolute', width: 14, height: 14, borderRadius: 7, backgroundColor: contactColors.ok },
  liveDot: { width: 10, height: 10, borderRadius: 5, backgroundColor: contactColors.ok },
  liveText: { color: contactColors.ok, fontSize: contactFont.label - 2, fontFamily: fonts.textBold, letterSpacing: 2 },
  bannerTitle: {
    color: contactColors.text,
    fontSize: contactFont.title,
    lineHeight: contactFont.title + 4,
    fontFamily: fonts.display,
    letterSpacing: -0.5,
  },
  bannerSub: { color: contactColors.textSecondary, fontSize: contactFont.body, fontFamily: fonts.text },
  bannerTime: { color: contactColors.ok, fontFamily: fonts.textBold },

  map: {
    height: 180,
    borderRadius: radius.lg,
    backgroundColor: contactColors.surface,
    borderWidth: 1,
    borderColor: contactColors.muted,
    overflow: 'hidden',
  },
  mapDot: { position: 'absolute', width: 6, height: 6, borderRadius: 3, backgroundColor: contactColors.muted },
  mapDotDone: { backgroundColor: contactColors.accent },
  mapPin: { position: 'absolute', width: 16, height: 16, borderRadius: 8, marginLeft: -8, marginTop: -8 },
  mapStart: { backgroundColor: contactColors.accent },
  mapEnd: { borderWidth: 4, borderColor: contactColors.ice, backgroundColor: contactColors.background },
  mapCar: {
    position: 'absolute',
    width: 24,
    height: 24,
    borderRadius: 12,
    marginLeft: -12,
    marginTop: -12,
    backgroundColor: contactColors.ice,
    borderWidth: 4,
    borderColor: contactColors.accent,
  },
  mapTag: {
    position: 'absolute',
    left: spacing.sm,
    bottom: spacing.sm,
    paddingVertical: spacing.xs,
    paddingHorizontal: spacing.sm,
    borderRadius: radius.pill,
    backgroundColor: contactColors.background,
  },
  mapTagText: { color: contactColors.textSecondary, fontSize: contactFont.label, fontFamily: fonts.textBold },

  card: { padding: spacing.md, borderRadius: radius.lg, backgroundColor: contactColors.surface, gap: spacing.sm },
  cardLabel: {
    color: contactColors.textSecondary,
    fontSize: contactFont.label,
    fontFamily: fonts.textBold,
    letterSpacing: 1.2,
    textTransform: 'uppercase',
  },
  cardSub: { color: contactColors.textSecondary, fontSize: contactFont.small, fontFamily: fonts.text },

  driver: { flexDirection: 'row', alignItems: 'center', gap: spacing.md },
  avatar: {
    width: 56,
    height: 56,
    borderRadius: 28,
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: contactColors.surfaceRaised,
    borderWidth: 2,
    borderColor: contactColors.accent,
  },
  avatarText: { color: contactColors.text, fontSize: contactFont.large, fontFamily: fonts.display },
  driverBody: { flex: 1, gap: 2 },
  driverName: { color: contactColors.text, fontSize: contactFont.large, fontFamily: fonts.display },
  plate: {
    paddingVertical: spacing.xs,
    paddingHorizontal: spacing.sm,
    borderRadius: radius.md - 6,
    backgroundColor: contactColors.ice,
  },
  plateText: { color: contactColors.onAccent, fontSize: contactFont.small, fontFamily: fonts.display },

  step: { flexDirection: 'row', gap: spacing.md, minHeight: 56 },
  rail: { width: 28, alignItems: 'center' },
  node: { width: 28, height: 28, borderRadius: 14, alignItems: 'center', justifyContent: 'center' },
  nodeDone: { backgroundColor: contactColors.accent },
  nodeNext: { borderWidth: 3, borderColor: contactColors.textSecondary },
  nodeTick: { color: contactColors.onAccent, fontSize: 16, fontFamily: fonts.display },
  railLine: { flex: 1, width: 3, marginVertical: 2, borderRadius: 2, backgroundColor: contactColors.muted },
  railLineDone: { backgroundColor: contactColors.accent },
  stepBody: { flex: 1, paddingTop: 2 },
  stepLabel: { color: contactColors.text, fontSize: contactFont.body, fontFamily: fonts.text },
  stepLabelNext: { color: contactColors.textSecondary },
  stepTime: { color: contactColors.text, fontSize: contactFont.body, fontFamily: fonts.display, paddingTop: 2 },
  stepTimeNext: { color: contactColors.accent },

  actions: { gap: spacing.sm },
  button: {
    minHeight: CONTACT_BUTTON_HEIGHT,
    borderRadius: radius.lg,
    alignItems: 'center',
    justifyContent: 'center',
    paddingHorizontal: spacing.md,
  },
  buttonText: { fontSize: contactFont.large - 2, fontFamily: fonts.display },
  primary: { backgroundColor: contactColors.accent },
  primaryText: { color: contactColors.onAccent },
  secondary: { borderWidth: 2, borderColor: contactColors.accent },
  secondaryText: { color: contactColors.accent },

  consent: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: spacing.sm,
    padding: spacing.md,
    borderRadius: radius.md,
    borderWidth: 1,
    borderColor: contactColors.muted,
  },
  consentIcon: { fontSize: contactFont.body },
  consentText: { flex: 1, color: contactColors.textSecondary, fontSize: contactFont.small, fontFamily: fonts.text },

  demoLink: { minHeight: MIN_TOUCH, alignItems: 'center', justifyContent: 'center' },
  demoLinkText: {
    color: contactColors.textSecondary,
    fontSize: contactFont.small,
    fontFamily: fonts.text,
    textDecorationLine: 'underline',
  },
});
