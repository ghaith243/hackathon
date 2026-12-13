/**
 * Proche (E-02) : suivi du trajet, avec des données EN DUR (src/proche/demo.ts). D'après la maquette « Espace du
 * proche — refonte UX/UI » (canevas Design).
 *
 * Le proche est voyant et souvent loin : l'écran répond d'abord à SA question, « quand arrive-t-elle, et tout va-t-il
 * bien ? ». Disposition des applis de VTC : la carte en haut (emplacement de la vraie carte, E-06), un panneau
 * qui glisse par-dessus quand on fait défiler :
 * 1. « Tout va bien » + « Amira arrive dans 9 min » + l'heure d'arrivée en grand ;
 * 2. la progression du trajet (barre + 3 étapes horodatées) ;
 * 3. qui conduit ; 4. trois actions ; 5. le rappel que c'est la passagère qui partage.
 *
 * Pas de serveur à cette étape : les actions sont simulées et le disent (« Démo : … »). Aucun lien tel: vers un faux
 * numéro, qui pourrait sonner chez une vraie personne.
 */

import { router, useFocusEffect } from 'expo-router';
import { useCallback, useEffect, useState } from 'react';
import { Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';
import Animated, { useAnimatedStyle, useReducedMotion, useSharedValue, withSpring } from 'react-native-reanimated';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import * as haptics from '@/a11y/haptics';
import { PressableScale } from '@/components/ui/PressableScale';
import { Reveal } from '@/components/ui/Reveal';
import { DEMO_TRIP, takePendingNotice } from '@/proche/demo';
import { Notice } from '@/proche/Notice';
import { RouteMap } from '@/proche/RouteMap';
import { contactColors, fonts, motion, radius, spacing } from '@/proche/theme';
import { MIN_TOUCH } from '@/theme';

const trip = DEMO_TRIP;
const MAP_HEIGHT = 380;
/** Le panneau recouvre le bas de la carte (coins arrondis par-dessus). */
const SHEET_OVERLAP = 44;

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
      <View style={styles.mapLayer}>
        <RouteMap
          height={MAP_HEIGHT}
          lines={[
            { points: trip.route.slice(trip.carAt), color: contactColors.muted, spacing: 14, size: 6 },
            { points: trip.route.slice(0, trip.carAt + 1), color: contactColors.accent, spacing: 5, size: 7 },
          ]}
          start={trip.route[0]}
          end={trip.route[trip.route.length - 1]}
          car={trip.route[trip.carAt]}
          label={`Carte : la voiture d'${trip.passengerName} est à mi-chemin de ${trip.destination}.`}>
          <View style={styles.livePill}>
            <View style={styles.liveDot} />
            <Text style={styles.liveText}>EN DIRECT · {trip.lastUpdate}</Text>
          </View>
          <View style={styles.destTag}>
            <Text style={styles.destTagText}>{trip.destination}</Text>
          </View>
        </RouteMap>
      </View>

      <ScrollView contentContainerStyle={{ paddingTop: MAP_HEIGHT - SHEET_OVERLAP }}>
        <View style={[styles.sheet, { paddingBottom: insets.bottom + spacing.lg }]}>
          <View style={styles.handle} />

          <Reveal index={0}>
            <View
              style={styles.hero}
              accessible
              accessibilityRole="summary"
              accessibilityLabel={`Tout va bien. ${trip.passengerName} arrive dans ${trip.etaMin} minutes, arrivée prévue à ${trip.arrivalTime}.`}>
              <View style={styles.heroLeft}>
                <View style={styles.okPill}>
                  <Text style={styles.okText}>✓ Tout va bien</Text>
                </View>
                <Text style={styles.heroTitle}>
                  {trip.passengerName} arrive{'\n'}dans {trip.etaMin} min
                </Text>
              </View>
              <View style={styles.heroRight}>
                <Text style={styles.heroTime}>{trip.arrivalTime}</Text>
                <Text style={styles.heroTimeLabel}>arrivée prévue</Text>
              </View>
            </View>
          </Reveal>

          <Reveal index={1}>
            <TripProgress />
          </Reveal>

          <Reveal index={2}>
            <View
              style={styles.driver}
              accessible
              accessibilityLabel={`Chauffeur : ${trip.driverName}, ${trip.car}, plaque ${trip.plate}.`}>
              <View style={styles.avatar}>
                <Text style={styles.avatarText}>{trip.driverName.charAt(0)}</Text>
              </View>
              <View style={styles.driverBody}>
                <Text style={styles.driverName}>{trip.driverName} · chauffeur Rafik</Text>
                <Text style={styles.driverCar}>{trip.car}</Text>
              </View>
              <View style={styles.plate}>
                <Text style={styles.plateText}>{trip.plate}</Text>
              </View>
            </View>
          </Reveal>

          <Reveal index={3} style={styles.tiles}>
            <Tile
              primary
              glyph="✆"
              label={`Appeler ${trip.passengerName}`}
              onPress={() => simulate(`Démo : appel simulé vers ${trip.passengerName}.`)}
            />
            <Tile
              glyph="◉"
              label="Message vocal"
              a11y={`Envoyer un message vocal à ${trip.passengerName}`}
              onPress={() => simulate('Démo : le message vocal arrive bientôt.')}
            />
            <Tile
              glyph="+"
              label="Commander"
              a11y={`Commander une course pour ${trip.passengerName}`}
              onPress={() => simulate(`Démo : la commande pour ${trip.passengerName} arrive bientôt.`)}
            />
          </Reveal>

          <Reveal index={4}>
            <View
              style={styles.consent}
              accessible
              accessibilityLabel={`${trip.passengerName} a choisi de partager ce trajet avec vous. Le partage s'arrête à l'arrivée.`}>
              <LockGlyph />
              <Text style={styles.consentText}>
                {trip.passengerName} a choisi de partager ce trajet avec vous. Le partage s’arrête à l’arrivée.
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
        </View>
      </ScrollView>

      {/* Après la feuille : le message passe par-dessus tout. */}
      {notice ? <Notice message={notice} onHide={hideNotice} /> : null}
    </View>
  );
}

/** Barre de progression du trajet : se remplit avec un ressort à l'ouverture, curseur sur la position actuelle. */
function TripProgress() {
  const reduceMotion = useReducedMotion();
  const [width, setWidth] = useState(0);
  const p = useSharedValue(reduceMotion ? trip.progress : 0);

  useEffect(() => {
    p.set(reduceMotion ? trip.progress : withSpring(trip.progress, motion.spring));
  }, [p, reduceMotion]);

  const fill = useAnimatedStyle(() => ({ width: p.get() * width }));
  const knob = useAnimatedStyle(() => ({ transform: [{ translateX: p.get() * width - 10 }] }));

  return (
    <View
      style={styles.progress}
      accessible
      accessibilityRole="progressbar"
      accessibilityLabel={`Trajet fait à ${Math.round(trip.progress * 100)} %. ${trip.steps
        .map((s) => `${s.label.replace(' · code ✓', ', code confirmé')} ${s.time}`)
        .join(', ')}.`}>
      <View style={styles.track} onLayout={(e) => setWidth(e.nativeEvent.layout.width)}>
        <Animated.View style={[styles.trackFill, fill]} />
        <Animated.View style={[styles.knob, knob]} />
      </View>
      <View style={styles.stepsRow}>
        {trip.steps.map((s, i) => (
          <View key={s.id} style={[styles.stepCol, i === 1 && styles.center, i === 2 && styles.right]}>
            <Text style={styles.stepLabel}>{s.label}</Text>
            <Text style={[styles.stepTime, i === 2 && styles.stepTimeNext]}>{s.time}</Text>
          </View>
        ))}
      </View>
    </View>
  );
}

function Tile({
  glyph,
  label,
  a11y,
  primary,
  onPress,
}: {
  glyph: string;
  label: string;
  a11y?: string;
  primary?: boolean;
  onPress: () => void;
}) {
  return (
    <View style={styles.tileCell}>
      <PressableScale
        onPress={onPress}
        accessibilityRole="button"
        accessibilityLabel={a11y ?? label}
        style={[styles.tile, primary ? styles.tilePrimary : styles.tileSecondary]}>
        <Text style={[styles.tileGlyph, primary ? styles.onPrimary : styles.onSecondary]} importantForAccessibility="no">
          {glyph}
        </Text>
        <Text style={[styles.tileLabel, primary ? styles.onPrimary : styles.onSecondary]}>{label}</Text>
      </PressableScale>
    </View>
  );
}

/** Cadenas dessiné (anse + corps) : pas d'emoji, rendu identique partout. */
function LockGlyph() {
  return (
    <View style={styles.lock} importantForAccessibility="no-hide-descendants" accessibilityElementsHidden>
      <View style={styles.lockShackle} />
      <View style={styles.lockBody} />
    </View>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: contactColors.background },
  mapLayer: { position: 'absolute', top: 0, left: 0, right: 0 },

  livePill: {
    position: 'absolute',
    left: spacing.md,
    top: spacing.md,
    flexDirection: 'row',
    alignItems: 'center',
    gap: spacing.sm,
    paddingVertical: spacing.sm,
    paddingHorizontal: 14,
    borderRadius: radius.pill,
    backgroundColor: contactColors.background,
  },
  liveDot: { width: 10, height: 10, borderRadius: 5, backgroundColor: contactColors.ok },
  liveText: { color: contactColors.ok, fontSize: 13, fontFamily: fonts.textBold, letterSpacing: 2 },
  destTag: {
    position: 'absolute',
    right: spacing.md,
    top: 64,
    paddingVertical: 6,
    paddingHorizontal: 10,
    borderRadius: 10,
    backgroundColor: contactColors.background,
  },
  destTagText: { color: contactColors.ice, fontSize: 14, fontFamily: fonts.textBold },

  sheet: {
    minHeight: 520,
    backgroundColor: contactColors.background,
    borderTopLeftRadius: 28,
    borderTopRightRadius: 28,
    paddingHorizontal: 20,
    paddingTop: spacing.sm + 4,
    gap: spacing.md,
  },
  handle: { alignSelf: 'center', width: 44, height: 5, borderRadius: 3, backgroundColor: contactColors.muted },

  hero: { flexDirection: 'row', alignItems: 'flex-end', justifyContent: 'space-between', gap: spacing.sm },
  heroLeft: { flex: 1, gap: spacing.xs },
  okPill: {
    alignSelf: 'flex-start',
    paddingVertical: spacing.xs,
    paddingHorizontal: 10,
    borderRadius: radius.pill,
    backgroundColor: contactColors.okBackground,
  },
  okText: { color: contactColors.ok, fontSize: 14, fontFamily: fonts.textBold },
  heroTitle: { color: contactColors.text, fontSize: 28, lineHeight: 32, fontFamily: fonts.display, letterSpacing: -0.5 },
  heroRight: { alignItems: 'flex-end' },
  heroTime: { color: contactColors.accent, fontSize: 34, fontFamily: fonts.display, letterSpacing: -1 },
  heroTimeLabel: { color: contactColors.textSecondary, fontSize: 14, fontFamily: fonts.text },

  progress: { gap: spacing.sm },
  track: { height: 8, borderRadius: 4, backgroundColor: contactColors.surface, justifyContent: 'center' },
  trackFill: { position: 'absolute', left: 0, height: 8, borderRadius: 4, backgroundColor: contactColors.accent },
  knob: {
    position: 'absolute',
    left: 0,
    width: 20,
    height: 20,
    borderRadius: 10,
    borderWidth: 4,
    borderColor: contactColors.accent,
    backgroundColor: contactColors.ice,
  },
  stepsRow: { flexDirection: 'row' },
  stepCol: { flex: 1 },
  center: { alignItems: 'center' },
  right: { alignItems: 'flex-end' },
  stepLabel: { color: contactColors.textSecondary, fontSize: 13, fontFamily: fonts.text },
  stepTime: { color: contactColors.text, fontSize: 13, fontFamily: fonts.textBold },
  stepTimeNext: { color: contactColors.accent },

  driver: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: spacing.sm + 4,
    padding: spacing.sm + 4,
    borderRadius: 20,
    backgroundColor: contactColors.surface,
  },
  avatar: {
    width: 48,
    height: 48,
    borderRadius: 24,
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: contactColors.surfaceRaised,
    borderWidth: 2,
    borderColor: contactColors.accent,
  },
  avatarText: { color: contactColors.text, fontSize: 20, fontFamily: fonts.display },
  driverBody: { flex: 1, minWidth: 0 },
  driverName: { color: contactColors.text, fontSize: 17, fontFamily: fonts.display },
  driverCar: { color: contactColors.textSecondary, fontSize: 14, fontFamily: fonts.text },
  plate: { paddingVertical: 6, paddingHorizontal: spacing.sm, borderRadius: 8, backgroundColor: contactColors.ice },
  plateText: { color: contactColors.onAccent, fontSize: 13, fontFamily: fonts.display },

  tiles: { flexDirection: 'row', gap: 10 },
  tileCell: { flex: 1 },
  tile: {
    minHeight: 76,
    borderRadius: 20,
    alignItems: 'center',
    justifyContent: 'center',
    gap: 4,
    paddingHorizontal: spacing.xs,
  },
  tilePrimary: { backgroundColor: contactColors.accent },
  tileSecondary: { borderWidth: 2, borderColor: contactColors.accent },
  tileGlyph: { fontSize: 20, fontFamily: fonts.display, lineHeight: 22 },
  tileLabel: { fontSize: 15, fontFamily: fonts.display, textAlign: 'center' },
  onPrimary: { color: contactColors.onAccent },
  onSecondary: { color: contactColors.accent },

  consent: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 10,
    paddingVertical: 10,
    paddingHorizontal: spacing.sm + 4,
    borderRadius: 14,
    borderWidth: 1,
    borderColor: contactColors.muted,
  },
  consentText: { flex: 1, color: contactColors.textSecondary, fontSize: 14, fontFamily: fonts.text },
  lock: { width: 18, height: 20, alignItems: 'center' },
  lockShackle: {
    width: 10,
    height: 9,
    borderTopLeftRadius: 5,
    borderTopRightRadius: 5,
    borderWidth: 2,
    borderBottomWidth: 0,
    borderColor: contactColors.textSecondary,
  },
  lockBody: { width: 16, height: 11, borderRadius: 3, backgroundColor: contactColors.textSecondary },

  demoLink: { minHeight: MIN_TOUCH, alignItems: 'center', justifyContent: 'center' },
  demoLinkText: {
    color: contactColors.textSecondary,
    fontSize: 16,
    fontFamily: fonts.text,
    textDecorationLine: 'underline',
  },
});
