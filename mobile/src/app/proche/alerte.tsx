/**
 * Proche (E-02) : écran d'alerte, avec des données EN DUR (src/proche/demo.ts).
 *
 * Ton factuel, jamais alarmiste : un titre qui dit ce qui se passe, les faits (écart, heure, absence de réponse),
 * puis quoi faire, par ordre d'importance (appeler Amira, appeler le chauffeur, assistance). Le bandeau corail glisse
 * une seule fois, une seule vibration : pas de clignotement, pas de sirène. Le rappel qu'un opérateur suit aussi
 * la situation dit la vérité de la chaîne d'escalade (N4) et évite que le proche se sente seul.
 *
 * « C'est une fausse alerte » ramène au suivi. Pas de serveur à cette étape : rien n'est envoyé (escalation_ack en E-05).
 */

import { router } from "expo-router";
import { useCallback, useEffect, useState } from "react";
import {
  AccessibilityInfo,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from "react-native";
import Animated, {
  FadeInDown,
  useReducedMotion,
} from "react-native-reanimated";
import { useSafeAreaInsets } from "react-native-safe-area-context";

import * as haptics from "@/a11y/haptics";
import { PressableScale } from "@/components/ui/PressableScale";
import { Reveal } from "@/components/ui/Reveal";
import { DEMO_ALERT, DEMO_TRIP, setPendingNotice } from "@/proche/demo";
import { Notice } from "@/proche/Notice";
import {
  CONTACT_BUTTON_HEIGHT,
  contactColors,
  contactFont,
  fonts,
  motion,
  radius,
  spacing,
} from "@/proche/theme";
import { MIN_TOUCH } from "@/theme";

const alert = DEMO_ALERT;
const name = DEMO_TRIP.passengerName;

export default function ContactAlertScreen() {
  const insets = useSafeAreaInsets();
  const reduceMotion = useReducedMotion();
  const [notice, setNotice] = useState<string | null>(null);
  const hideNotice = useCallback(() => setNotice(null), []);

  useEffect(() => {
    // Une seule vibration à l'arrivée de l'alerte, et une annonce pour le lecteur d'écran (jamais de voix forcée).
    haptics.attention();
    if (Platform.OS !== "web")
      AccessibilityInfo.announceForAccessibility(`Alerte. ${alert.title}.`);
  }, []);

  const simulate = (message: string) => {
    haptics.tap();
    setNotice(message);
  };

  const falseAlarm = () => {
    haptics.tap();
    setPendingNotice("Merci, c’est noté. Le trajet reste suivi.");
    if (router.canGoBack()) router.back();
    else router.replace("/proche");
  };

  return (
    <View style={styles.screen}>
      {notice ? <Notice message={notice} onHide={hideNotice} /> : null}
      <ScrollView
        contentContainerStyle={[
          styles.content,
          { paddingBottom: insets.bottom + spacing.lg },
        ]}
      >
        <Animated.View
          entering={
            reduceMotion
              ? undefined
              : FadeInDown.springify()
                  .damping(motion.spring.damping)
                  .stiffness(motion.spring.stiffness)
          }
          style={styles.band}
          accessible
          accessibilityRole="alert"
          accessibilityLabel={`Alerte : ${alert.title}`}
        >
          <View style={styles.bandTag}>
            <Text style={styles.bandTagText}>ALERTE</Text>
          </View>
          <Text style={styles.title}>{alert.title}</Text>
        </Animated.View>

        <Reveal index={1}>
          <View style={styles.card}>
            <Text style={styles.cardLabel} accessibilityRole="header">
              Les faits
            </Text>
            {alert.facts.map((fact) => (
              <View
                key={fact.label}
                style={styles.fact}
                accessible
                accessibilityLabel={`${fact.label} : ${fact.value}`}
              >
                <Text style={styles.factLabel}>{fact.label}</Text>
                <Text style={styles.factValue}>{fact.value}</Text>
              </View>
            ))}
          </View>
        </Reveal>

        <Reveal index={2} style={styles.actions}>
          <PressableScale
            onPress={() => simulate(`Démo : appel simulé vers ${name}.`)}
            accessibilityRole="button"
            accessibilityLabel={`Appeler ${name}`}
            style={[styles.button, styles.primary]}
          >
            <Text style={[styles.buttonText, styles.primaryText]}>
              Appeler {name}
            </Text>
          </PressableScale>
          <View style={styles.row}>
            <View style={styles.half}>
              <PressableScale
                onPress={() =>
                  simulate(
                    `Démo : appel simulé vers ${DEMO_TRIP.driverName}, le chauffeur.`,
                  )
                }
                accessibilityRole="button"
                accessibilityLabel={`Appeler le chauffeur, ${DEMO_TRIP.driverName}`}
                style={[styles.button, styles.secondary]}
              >
                <Text style={[styles.buttonText, styles.secondaryText]}>
                  Appeler le chauffeur
                </Text>
              </PressableScale>
            </View>
            <View style={styles.half}>
              <PressableScale
                onPress={() =>
                  simulate(
                    "Démo : mise en relation simulée avec l’assistance Rafik.",
                  )
                }
                accessibilityRole="button"
                accessibilityLabel="Contacter l’assistance Rafik"
                style={[styles.button, styles.secondary]}
              >
                <Text style={[styles.buttonText, styles.secondaryText]}>
                  Assistance
                </Text>
              </PressableScale>
            </View>
          </View>
        </Reveal>

        <Reveal index={3}>
          <View
            style={styles.operator}
            accessible
            accessibilityLabel="Un opérateur Rafik suit aussi la situation."
          >
            <View style={styles.operatorDot} />
            <Text style={styles.operatorText}>
              Un opérateur Rafik suit aussi la situation.
            </Text>
          </View>
        </Reveal>

        <Reveal index={4}>
          <Pressable
            onPress={falseAlarm}
            accessibilityRole="button"
            accessibilityLabel="C’est une fausse alerte"
            accessibilityHint="Revient au suivi du trajet"
            style={styles.falseAlarm}
          >
            <Text style={styles.falseAlarmText}>C’est une fausse alerte</Text>
          </Pressable>
        </Reveal>
      </ScrollView>
    </View>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: contactColors.alertBackground },
  content: { padding: spacing.md, gap: spacing.md },

  band: {
    padding: spacing.md,
    borderRadius: radius.lg,
    borderLeftWidth: 8,
    borderLeftColor: contactColors.alert,
    backgroundColor: "rgba(255, 122, 107, 0.12)",
    gap: spacing.sm,
  },
  bandTag: {
    alignSelf: "flex-start",
    paddingVertical: spacing.xs,
    paddingHorizontal: spacing.sm,
    borderRadius: radius.pill,
    backgroundColor: contactColors.alert,
  },
  bandTagText: {
    color: contactColors.onAlert,
    fontSize: contactFont.label,
    fontFamily: fonts.textBold,
    letterSpacing: 2,
  },
  title: {
    color: contactColors.text,
    fontSize: contactFont.title,
    lineHeight: contactFont.title + 4,
    fontFamily: fonts.display,
    letterSpacing: -0.5,
  },

  card: {
    padding: spacing.md,
    borderRadius: radius.lg,
    backgroundColor: "rgba(255, 255, 255, 0.06)",
    gap: spacing.md,
  },
  cardLabel: {
    color: contactColors.textSecondary,
    fontSize: contactFont.label,
    fontFamily: fonts.textBold,
    letterSpacing: 1.2,
    textTransform: "uppercase",
  },
  fact: { gap: 2 },
  factLabel: {
    color: contactColors.alert,
    fontSize: contactFont.label,
    fontFamily: fonts.textBold,
  },
  factValue: {
    color: contactColors.text,
    fontSize: contactFont.body,
    fontFamily: fonts.text,
  },

  actions: { gap: spacing.sm },
  row: { flexDirection: "row", gap: spacing.sm },
  half: { flex: 1 },
  button: {
    minHeight: CONTACT_BUTTON_HEIGHT,
    borderRadius: radius.lg,
    alignItems: "center",
    justifyContent: "center",
    paddingHorizontal: spacing.md,
  },
  buttonText: {
    fontSize: contactFont.body,
    fontFamily: fonts.display,
    textAlign: "center",
  },
  primary: { minHeight: 88, backgroundColor: contactColors.alert },
  primaryText: { color: contactColors.onAlert, fontSize: contactFont.large },
  secondary: { borderWidth: 2, borderColor: contactColors.text },
  secondaryText: { color: contactColors.text },

  operator: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
    padding: spacing.md,
    borderRadius: radius.md,
    borderWidth: 1,
    borderColor: "rgba(255, 255, 255, 0.18)",
  },
  operatorDot: {
    width: 10,
    height: 10,
    borderRadius: 5,
    backgroundColor: contactColors.ok,
  },
  operatorText: {
    flex: 1,
    color: contactColors.text,
    fontSize: contactFont.small,
    fontFamily: fonts.text,
  },

  falseAlarm: {
    minHeight: MIN_TOUCH,
    alignItems: "center",
    justifyContent: "center",
  },
  falseAlarmText: {
    color: contactColors.textSecondary,
    fontSize: contactFont.body,
    fontFamily: fonts.textBold,
    textDecorationLine: "underline",
  },
});
