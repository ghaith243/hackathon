/**
 * Surface vocale plein écran : TOUT l'écran sert à parler. Aucun bouton à chercher au toucher.
 *
 * Sans lecteur d'écran :
 * - maintenir n'importe où (≥ 0,25 s) : Rafik écoute ; relâcher : la phrase part ;
 * - une touche : Rafik répète sa dernière phrase ;
 * - deux touches : geste de secours de l'écran (ex. « oui » à une proposition si la voix ne marche pas) ;
 * - trois touches : saisie au clavier, CACHÉE, pour la démo seulement ;
 * - un écran peut prendre certaines séries pour lui (`onTaps`) : au trajet, trois touches = détresse, et la saisie
 *   passe à quatre touches.
 * Avec TalkBack / VoiceOver (maintenir est difficile) : la surface est UN seul élément.
 * - double-tap : parler, puis double-tap : envoyer ;
 * - « Magic Tap » d'iOS (double-tap à deux doigts) : pareil ;
 * - actions du lecteur d'écran (rotor / menu d'actions) : répéter, et les actions de l'écran (oui, non…).
 *
 * Ce composant ne décide rien : il transmet les gestes au moteur de parole (src/voice/talk.ts) et à l'écran.
 */

import { type ReactNode, useEffect, useRef, useState } from 'react';
import {
  type AccessibilityActionEvent,
  Pressable,
  StyleSheet,
  TextInput,
  View,
} from 'react-native';
import Animated, { FadeInDown } from 'react-native-reanimated';
import { SafeAreaView } from 'react-native-safe-area-context';

import { announce, isScreenReaderOn, stopSpeaking } from '@/a11y/announce';
import { useTapCounter } from '@/a11y/gestures';
import * as haptics from '@/a11y/haptics';
import { AppText } from '@/components/ui/AppText';
import { VoiceMic, type VoiceMode } from '@/components/VoiceMic';
import { useRideStore } from '@/store/rideStore';
import { colors, fonts, fontSize, MIN_TOUCH, radius, spacing } from '@/theme';
import { say } from '@/voice/answers';
import { isRafikSpeaking, onRafikSpeaking } from '@/voice/level';
import { playHeld } from '@/voice/speaker';
import { usePassengerTalk } from '@/voice/talk';

const HOLD_MS = 250;
const DEFAULT_HELP = 'Maintenir : parler · Toucher : répéter';

export interface SurfaceAction {
  /** Identifiant de l'action du lecteur d'écran. */
  name: string;
  /** Libellé lu par le lecteur d'écran (« Oui, je commande »). */
  label: string;
  run: () => void;
}

type Props = {
  /** Ce que dit l'élément au lecteur d'écran, avant le mode d'emploi. */
  label: string;
  /** Deux touches (sans lecteur d'écran). */
  onDoubleTap?: () => void;
  /** Une touche : répéter. Par défaut, la dernière phrase de Rafik. */
  onRepeat?: () => void;
  /** Actions supplémentaires pour le lecteur d'écran. */
  actions?: SurfaceAction[];
  /** Informations visuelles (pour les personnes malvoyantes et les proches) : texte très grand, en haut. */
  children?: ReactNode;
  /** Écran chargé d'informations (prix, radar, code) : orbe réduite, pour que les sous-titres restent visibles. */
  compact?: boolean;
  /**
   * Une série de touches (sans lecteur d'écran), AVANT le comportement par défaut : retourner true si l'écran
   * l'a prise. Sinon : 1 = répéter, 2 = `onDoubleTap`, 3 et plus = saisie au clavier.
   */
  onTaps?: (count: number) => boolean;
  /** Ligne d'aide sous le sous-titre (visible). Au trajet, elle ne dit PAS le code de détresse. */
  help?: string;
  /** Éléments affichés par-dessus la surface (gros boutons) : ils reçoivent leurs touches eux-mêmes. */
  overlay?: ReactNode;
};

export function VoiceSurface({
  label,
  onDoubleTap,
  onRepeat,
  actions = [],
  children,
  compact = false,
  onTaps,
  help = DEFAULT_HELP,
  overlay,
}: Props) {
  const talk = usePassengerTalk();
  const caption = useRideStore((s) => s.caption);
  const [pressed, setPressed] = useState(false);
  const [writing, setWriting] = useState(false);
  const [draft, setDraft] = useState('');
  const holding = useRef(false);
  const [rafikSpeaking, setRafikSpeaking] = useState(isRafikSpeaking);
  useEffect(() => onRafikSpeaking(setRafikSpeaking), []);

  const repeat = () => {
    haptics.tap();
    if (playHeld()) return; // mode discret : des messages attendent, la touche les fait écouter
    if (onRepeat) onRepeat();
    else if (caption) say(caption.text);
    else say('Maintenez l’écran et parlez.');
  };

  const openWriting = () => {
    setWriting(true);
    announce('Saisie au clavier ouverte.', { interrupt: true });
  };

  const onTapsDone = (n: number) => {
    if (onTaps?.(n)) return;
    if (n === 1) repeat();
    else if (n === 2) {
      if (onDoubleTap) onDoubleTap();
      else repeat();
    } else if (n >= 3) openWriting();
  };

  // --- Sans lecteur d'écran ---
  const taps = useTapCounter(onTapsDone);
  const onPressIn = () => setPressed(true);
  const onLongPress = () => {
    if (isScreenReaderOn()) return;
    holding.current = true;
    taps.reset();
    // Le passager prend la parole : Rafik se tait. Pas avant : une touche (oui, détresse) ne coupe rien.
    stopSpeaking();
    void talk.start();
  };
  const onPressOut = () => {
    setPressed(false);
    if (holding.current) {
      holding.current = false;
      void talk.finish();
    }
  };
  const onPress = () => {
    // Avec lecteur d'écran, le double-tap du lecteur arrive ici : parler / envoyer.
    if (isScreenReaderOn()) {
      toggleTalk();
      return;
    }
    if (holding.current) return;
    taps.tap();
  };

  // --- Avec lecteur d'écran ---
  const toggleTalk = () => {
    if (talk.phase === 'recording') void talk.finish();
    else if (talk.phase === 'idle') void talk.start();
  };
  const onAccessibilityAction = (event: AccessibilityActionEvent) => {
    const name = event.nativeEvent.actionName;
    if (name === 'activate' || name === 'magicTap') toggleTalk();
    else if (name === 'repeat') repeat();
    else if (name === 'write') openWriting();
    else actions.find((a) => a.name === name)?.run();
  };

  const sendDraft = () => {
    const text = draft.trim();
    if (!text) {
      announce('Écrivez d’abord votre phrase.', { interrupt: true });
      return;
    }
    if (talk.sendText(text)) {
      setDraft('');
      setWriting(false);
    }
  };

  const recording = talk.phase === 'recording';
  const thinking = talk.waiting || talk.phase === 'sending';
  const mode: VoiceMode = recording ? 'listening' : thinking ? 'thinking' : rafikSpeaking ? 'speaking' : 'idle';
  const stateText = { listening: 'Je vous écoute', thinking: 'Je réfléchis', speaking: 'Rafik parle', idle: 'Rafik' }[mode];
  const howTo = recording
    ? 'Je vous écoute. Touchez deux fois pour envoyer.'
    : 'Touchez deux fois pour parler, puis encore deux fois pour envoyer.';

  return (
    <SafeAreaView edges={['bottom', 'left', 'right']} style={styles.screen}>
      <Pressable
        style={styles.surface}
        accessibilityRole="button"
        accessibilityLabel={`${label} ${howTo}`}
        accessibilityState={{ busy: mode === 'thinking' }}
        accessibilityActions={[
          { name: 'activate' },
          { name: 'magicTap' },
          { name: 'repeat', label: 'Répéter' },
          ...actions.map((a) => ({ name: a.name, label: a.label })),
          { name: 'write', label: 'Écrire au clavier' },
        ]}
        onAccessibilityAction={onAccessibilityAction}
        delayLongPress={HOLD_MS}
        onPressIn={onPressIn}
        onLongPress={onLongPress}
        onPressOut={onPressOut}
        onPress={onPress}>
        <View style={styles.top}>{children}</View>
        <View style={[styles.orbZone, compact && styles.orbZoneCompact]}>
          <View style={[styles.mic, compact && styles.micCompact]}>
            <VoiceMic mode={mode} text={stateText} pressed={pressed || recording} />
          </View>
        </View>
        <View style={styles.captionZone}>
          {/* Chaque nouvelle phrase arrive d'en bas : on voit qu'elle est nouvelle. */}
          <Animated.View key={recording ? 'rec' : (caption?.at ?? 0)} entering={FadeInDown.springify().damping(18).stiffness(180)}>
            <AppText style={[styles.caption, compact && styles.captionCompact]} numberOfLines={compact ? 4 : 6}>
              {recording ? '…' : (caption?.text ?? 'Maintenez l’écran et parlez.')}
            </AppText>
          </Animated.View>
          <AppText variant="caption" style={styles.help}>
            {help}
          </AppText>
        </View>
      </Pressable>
      {overlay}

      {writing && (
        <View style={styles.writing}>
          <TextInput
            accessibilityLabel="Votre phrase"
            autoFocus
            value={draft}
            onChangeText={setDraft}
            onSubmitEditing={sendDraft}
            returnKeyType="send"
            placeholder="Ex. : je veux aller à la gare"
            placeholderTextColor={colors.textSecondary}
            style={styles.input}
          />
          <Pressable
            accessibilityRole="button"
            accessibilityLabel="Envoyer"
            onPress={sendDraft}
            style={styles.send}>
            <AppText style={styles.sendText}>Envoyer</AppText>
          </Pressable>
          <Pressable
            accessibilityRole="button"
            accessibilityLabel="Fermer la saisie"
            onPress={() => setWriting(false)}
            style={styles.close}>
            <AppText style={styles.closeText}>✕</AppText>
          </Pressable>
        </View>
      )}
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.background },
  surface: { flex: 1, padding: spacing.lg, gap: spacing.md },
  top: { gap: spacing.md },
  orbZone: { flexGrow: 1, alignItems: 'center', justifyContent: 'center' },
  orbZoneCompact: { flexGrow: 1, minHeight: 150, overflow: 'visible' },
  mic: { width: '100%' },
  // Écran chargé : micro et vague réduits à 72 %, même animation, moins de place.
  micCompact: { transform: [{ scale: 0.72 }], marginVertical: -26 },
  captionZone: { gap: spacing.sm, paddingBottom: spacing.sm },
  caption: {
    fontFamily: fonts.textBold,
    fontSize: fontSize.large,
    lineHeight: 36,
    color: colors.ice,
    textAlign: 'center',
  },
  captionCompact: { fontSize: fontSize.body, lineHeight: 30 },
  help: { textAlign: 'center' },
  writing: {
    flexDirection: 'row',
    gap: spacing.sm,
    padding: spacing.md,
    borderTopWidth: 1,
    borderTopColor: colors.border,
    backgroundColor: colors.surface,
  },
  input: {
    flex: 1,
    minHeight: MIN_TOUCH,
    borderRadius: radius.md,
    borderWidth: 2,
    borderColor: colors.accent,
    color: colors.text,
    fontFamily: fonts.text,
    fontSize: fontSize.body,
    paddingHorizontal: spacing.md,
  },
  send: {
    minHeight: MIN_TOUCH,
    paddingHorizontal: spacing.md,
    borderRadius: radius.md,
    backgroundColor: colors.accent,
    justifyContent: 'center',
  },
  sendText: { fontFamily: fonts.textBold, fontSize: fontSize.body, color: colors.onAccent },
  close: { minWidth: MIN_TOUCH, minHeight: MIN_TOUCH, alignItems: 'center', justifyContent: 'center' },
  closeText: { fontSize: fontSize.title, color: colors.text },
});
