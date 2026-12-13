/**
 * Proche (E-02) : écran d'alerte, avec des données EN DUR (src/proche/demo.ts). D'après la maquette « Espace du
 * proche — refonte UX/UI » (canevas Design).
 *
 * Ton factuel, jamais alarmiste :
 * - la carte MONTRE l'écart (itinéraire prévu en pointillés, trajet réel en corail, « ≈ 600 m d'écart ») ;
 * - « Qui est prévenu » rend visible la chaîne d'escalade (passagère → chauffeur → vous → opérateur) : le proche
 *   voit qu'il n'est pas seul et où en est la chaîne. C'est la règle de sûreté du projet, montrée à l'écran ;
 * - deux faits seulement, dont la réponse du chauffeur, qui peut tout expliquer ;
 * - puis quoi faire, par ordre d'importance, et la fausse alerte.
 * Une seule vibration, une seule entrée animée ; pas de clignotement, pas de sirène.
 * Pas de serveur à cette étape : rien n'est envoyé (escalation_ack en E-05).
 */

import { router } from 'expo-router';
import { useCallback, useEffect, useState } from 'react';
import { AccessibilityInfo, Platform, Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';
import Animated, { FadeInDown, useReducedMotion } from 'react-native-reanimated';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import * as haptics from '@/a11y/haptics';
import { PressableScale } from '@/components/ui/PressableScale';
import { Reveal } from '@/components/ui/Reveal';
import { DEMO_ALERT, DEMO_TRIP, setPendingNotice } from '@/proche/demo';
import { Notice } from '@/proche/Notice';
import { RouteMap } from '@/proche/RouteMap';
import { contactColors, fonts, motion, radius, spacing } from '@/proche/theme';
import { MIN_TOUCH } from '@/theme';

const alert = DEMO_ALERT;
const name = DEMO_TRIP.passengerName;
const driver = DEMO_TRIP.driverName;
const MAP_HEIGHT = 300;
const SHEET_OVERLAP = 44;

export default function ContactAlertScreen() {
  const insets = useSafeAreaInsets();
  const reduceMotion = useReducedMotion();
  const [notice, setNotice] = useState<string | null>(null);
  const hideNotice = useCallback(() => setNotice(null), []);

  useEffect(() => {
    // Une seule vibration à l'arrivée de l'alerte, et une annonce pour le lecteur d'écran (jamais de voix forcée).
    haptics.attention();
    if (Platform.OS !== 'web') AccessibilityInfo.announceForAccessibility(`Alerte. ${alert.title}.`);
  }, []);

  const simulate = (message: string) => {
    haptics.tap();
    setNotice(message);
  };

  const falseAlarm = () => {
    haptics.tap();
    setPendingNotice('Merci, c’est noté. Le trajet reste suivi.');
    if (router.canGoBack()) router.back();
    else router.replace('/proche');
  };

  const actual = alert.actual;

  return (
    <View style={styles.screen}>
      <View style={styles.mapLayer}>
        <RouteMap
          height={MAP_HEIGHT}
          lines={[
            { points: alert.planned, color: contactColors.textSecondary, spacing: 13, size: 5 },
            { points: actual, color: contactColors.alert, spacing: 5, size: 7 },
          ]}
          start={alert.planned[0]}
          end={alert.planned[alert.planned.length - 1]}
          car={actual[actual.length - 1]}
          carColor={contactColors.alert}
          label={`Carte : la voiture a quitté l'itinéraire prévu, ${alert.deviation.replace('≈', 'environ')}.`}>
          <View style={styles.legend}>
            <Text style={[styles.legendItem, styles.legendPlanned]}>· · · prévu</Text>
            <Text style={[styles.legendItem, styles.legendActual]}>— réel</Text>
          </View>
          <View style={styles.gapTag}>
            <Text style={styles.gapTagText}>{alert.deviation}</Text>
          </View>
        </RouteMap>
      </View>

      <ScrollView contentContainerStyle={{ paddingTop: MAP_HEIGHT - SHEET_OVERLAP }}>
        <View style={[styles.sheet, { paddingBottom: insets.bottom + spacing.md }]}>
          <Animated.View
            entering={
              reduceMotion
                ? undefined
                : FadeInDown.springify().damping(motion.spring.damping).stiffness(motion.spring.stiffness)
            }
            style={styles.head}
            accessible
            accessibilityRole="alert"
            accessibilityLabel={`Alerte, ${alert.since}. ${alert.title}.`}>
            <View style={styles.tagRow}>
              <View style={styles.tag}>
                <Text style={styles.tagText}>ALERTE</Text>
              </View>
              <Text style={styles.since}>{alert.since}</Text>
            </View>
            <Text style={styles.title}>{alert.title}</Text>
          </Animated.View>

          <Reveal index={1}>
            <View style={styles.chainCard}>
              <Text style={styles.chainLabel} accessibilityRole="header">
                QUI EST PRÉVENU
              </Text>
              <View style={styles.chain}>
                {alert.chain.map((c) => (
                  <View
                    key={c.id}
                    style={styles.chainItem}
                    accessible
                    accessibilityLabel={`${c.who} : ${c.status}`}>
                    <View style={[styles.node, NODE_STYLE[c.state]]}>
                      <Text style={[styles.nodeText, NODE_TEXT[c.state]]}>{c.step}</Text>
                    </View>
                    <Text style={styles.chainWho}>{c.who}</Text>
                    <Text style={[styles.chainStatus, c.state === 'current' && styles.chainStatusNow]}>{c.status}</Text>
                  </View>
                ))}
              </View>
            </View>
          </Reveal>

          <Reveal index={2} style={styles.facts}>
            {alert.facts.map((f) => (
              <View key={f.label} style={styles.fact} accessible accessibilityLabel={`${f.label} : ${f.value}`}>
                <Text style={styles.factLabel}>{f.label}</Text>
                <Text style={styles.factValue}>{f.value}</Text>
              </View>
            ))}
          </Reveal>

          <Reveal index={3} style={styles.actions}>
            <PressableScale
              onPress={() => simulate(`Démo : appel simulé vers ${name}.`)}
              accessibilityRole="button"
              accessibilityLabel={`Appeler ${name}`}
              style={styles.primary}>
              <Text style={styles.primaryText}>✆  Appeler {name}</Text>
            </PressableScale>
            <View style={styles.row}>
              <View style={styles.half}>
                <PressableScale
                  onPress={() => simulate(`Démo : appel simulé vers ${driver}, le chauffeur.`)}
                  accessibilityRole="button"
                  accessibilityLabel={`Appeler le chauffeur, ${driver}`}
                  style={styles.secondary}>
                  <Text style={styles.secondaryText}>Appeler {driver}</Text>
                </PressableScale>
              </View>
              <View style={styles.half}>
                <PressableScale
                  onPress={() => simulate('Démo : mise en relation simulée avec l’assistance Rafik.')}
                  accessibilityRole="button"
                  accessibilityLabel="Contacter l’assistance Rafik"
                  style={styles.secondary}>
                  <Text style={styles.secondaryText}>Assistance</Text>
                </PressableScale>
              </View>
            </View>
            <Pressable
              onPress={falseAlarm}
              accessibilityRole="button"
              accessibilityLabel="Tout va bien, c’est une fausse alerte"
              accessibilityHint="Revient au suivi du trajet"
              style={styles.falseAlarm}>
              <Text style={styles.falseAlarmText}>Tout va bien, c’est une fausse alerte</Text>
            </Pressable>
          </Reveal>
        </View>
      </ScrollView>

      {notice ? <Notice message={notice} onHide={hideNotice} /> : null}
    </View>
  );
}

const NODE_STYLE = StyleSheet.create({
  missed: { borderWidth: 2, borderColor: contactColors.alert },
  done: { backgroundColor: contactColors.ok },
  current: { backgroundColor: contactColors.alert, borderWidth: 5, borderColor: 'rgba(255, 122, 107, 0.3)' },
  watching: { borderWidth: 2, borderColor: contactColors.ice },
});
const NODE_TEXT = StyleSheet.create({
  missed: { color: contactColors.alert },
  done: { color: contactColors.onAccent },
  current: { color: contactColors.onAlert },
  watching: { color: contactColors.ice },
});

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: contactColors.alertBackground },
  mapLayer: { position: 'absolute', top: 0, left: 0, right: 0 },

  legend: { position: 'absolute', left: spacing.md, top: spacing.md, flexDirection: 'row', gap: spacing.sm },
  legendItem: {
    paddingVertical: 6,
    paddingHorizontal: 10,
    borderRadius: radius.pill,
    overflow: 'hidden',
    backgroundColor: contactColors.background,
    fontSize: 13,
    fontFamily: fonts.textBold,
  },
  legendPlanned: { color: contactColors.textSecondary },
  legendActual: { color: contactColors.alert },
  gapTag: {
    position: 'absolute',
    left: '40%',
    bottom: SHEET_OVERLAP + 14,
    paddingVertical: 6,
    paddingHorizontal: 10,
    borderRadius: 10,
    backgroundColor: contactColors.background,
  },
  gapTagText: { color: contactColors.text, fontSize: 14, fontFamily: fonts.textBold },

  sheet: {
    minHeight: 560,
    backgroundColor: contactColors.alertBackground,
    borderTopLeftRadius: 28,
    borderTopRightRadius: 28,
    paddingHorizontal: 20,
    paddingTop: 18,
    gap: 14,
  },
  head: { gap: spacing.sm },
  tagRow: { flexDirection: 'row', alignItems: 'center', gap: spacing.sm, flexWrap: 'wrap' },
  tag: { paddingVertical: 4, paddingHorizontal: 10, borderRadius: radius.pill, backgroundColor: contactColors.alert },
  tagText: { color: contactColors.onAlert, fontSize: 13, fontFamily: fonts.textBold, letterSpacing: 2 },
  since: { color: contactColors.ice, fontSize: 14, fontFamily: fonts.text },
  title: { color: contactColors.text, fontSize: 26, lineHeight: 30, fontFamily: fonts.display, letterSpacing: -0.5 },

  chainCard: { padding: 14, borderRadius: 18, backgroundColor: 'rgba(255, 255, 255, 0.06)', gap: 10 },
  chainLabel: { color: contactColors.ice, fontSize: 13, fontFamily: fonts.textBold, letterSpacing: 1.5 },
  chain: { flexDirection: 'row', gap: 6 },
  chainItem: { flex: 1, alignItems: 'center', gap: 4 },
  node: { width: 32, height: 32, borderRadius: 16, alignItems: 'center', justifyContent: 'center' },
  nodeText: { fontSize: 14, fontFamily: fonts.textBold },
  chainWho: { color: contactColors.text, fontSize: 14, fontFamily: fonts.textBold, textAlign: 'center' },
  chainStatus: { color: contactColors.ice, fontSize: 13, fontFamily: fonts.text, textAlign: 'center' },
  chainStatusNow: { color: contactColors.text, fontFamily: fonts.textBold },

  facts: { gap: 6 },
  fact: { flexDirection: 'row', justifyContent: 'space-between', gap: spacing.sm, flexWrap: 'wrap' },
  factLabel: { color: contactColors.ice, fontSize: 15, fontFamily: fonts.text },
  factValue: { color: contactColors.text, fontSize: 15, fontFamily: fonts.textBold, flexShrink: 1, textAlign: 'right' },

  actions: { gap: 10, marginTop: spacing.xs },
  row: { flexDirection: 'row', gap: 10 },
  half: { flex: 1 },
  primary: {
    minHeight: 68,
    borderRadius: 20,
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: contactColors.alert,
  },
  primaryText: { color: contactColors.onAlert, fontSize: 20, fontFamily: fonts.display },
  secondary: {
    minHeight: 56,
    borderRadius: 18,
    alignItems: 'center',
    justifyContent: 'center',
    borderWidth: 2,
    borderColor: contactColors.text,
  },
  secondaryText: { color: contactColors.text, fontSize: 15, fontFamily: fonts.display },
  falseAlarm: { minHeight: MIN_TOUCH, alignItems: 'center', justifyContent: 'center' },
  falseAlarmText: {
    color: contactColors.ice,
    fontSize: 16,
    fontFamily: fonts.textBold,
    textDecorationLine: 'underline',
  },
});
