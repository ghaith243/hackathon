/**
 * Espace du proche de confiance (lien permanent, ajout A-14).
 *
 * Trois états :
 *  1. pas encore lié : le proche saisit UNE fois le code que la personne accompagnée lui a donné ;
 *  2. lié, aucune course en cours : l'écran attend ; dès que le passager commence un trajet, l'application le rejoint
 *     TOUTE SEULE (sondage de `GET /links/active` toutes les 5 s) : la personne aveugle n'a plus rien à transmettre ;
 *  3. connecté à une course : état du trajet, alertes de sûreté, et de quoi COMMANDER UNE COURSE POUR LA PERSONNE
 *     (texte envoyé au copilote du proche ; il propose la course à la personne, qui doit dire oui : rien n'est
 *     commandé sans elle. Le texte n'est jamais montré à la personne ni au chauffeur).
 * « Quitter le lien » coupe le lien ; si le passager le retire, le serveur répond 401 et l'écran revient à l'état 1.
 * Écran provisoire de D (D-01) étendu pour l'appariement : E pourra l'habiller, la logique est dans src/ws/pairing.ts.
 */

import { useEffect, useRef, useState } from 'react';
import { ScrollView, StyleSheet, TextInput, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import { announce } from '@/a11y/announce';
import { AppText } from '@/components/ui/AppText';
import { BigButton } from '@/components/ui/BigButton';
import { getContactToken, onIdentityChange } from '@/identity';
import { RIDE_STATE_LABELS } from '@/labels';
import { ON_TRIP, useRideStore } from '@/store/rideStore';
import { colors, fonts, fontSize, MIN_TOUCH, radius, spacing } from '@/theme';
import { rideSocket } from '@/ws/client';
import { cleanCode, dropRevokedLink, fetchActiveRides, joinLinkedRide, leaveLink, pairWithCode } from '@/ws/pairing';

const POLL_MS = 5_000;
const REPLY_HINT_MS = 12_000; // sans réponse du copilote au bout de ce délai, on explique pourquoi ça peut être normal

export default function TrustedContactScreen() {
  const role = useRideStore((s) => s.role);
  const connection = useRideStore((s) => s.connection);
  const rideState = useRideStore((s) => s.rideState);
  const alerts = useRideStore((s) => s.alerts);
  const lastError = useRideStore((s) => s.lastError);
  const [input, setInput] = useState('');
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [token, setToken] = useState<string | null>(() => getContactToken());
  const [order, setOrder] = useState('');
  const [orderSentAt, setOrderSentAt] = useState<number | null>(null);
  const [orderProblem, setOrderProblem] = useState<string | null>(null);
  const [noReply, setNoReply] = useState(false);

  useEffect(() => onIdentityChange(() => setToken(getContactToken())), []);

  // Lié : on cherche la course du passager et on la rejoint toute seule. Une erreur réseau n'efface JAMAIS le lien.
  useEffect(() => {
    if (!token) return;
    let cancelled = false;
    const tick = async () => {
      const result = await fetchActiveRides();
      if (cancelled) return;
      if (result.status === 'revoked') {
        dropRevokedLink();
        announce('Votre lien avec le passager a été retiré.', { interrupt: true });
        return;
      }
      if (result.status !== 'ok' || result.rides.length === 0) return;
      const s = useRideStore.getState();
      const inRide =
        s.role === 'trusted_contact' &&
        result.rides.includes(s.courseId ?? '') &&
        (s.connection === 'connected' || s.connection === 'connecting' || s.connection === 'reconnecting');
      if (!inRide && joinLinkedRide(result.rides[0])) announce('Une course commence. Connexion au trajet.');
    };
    void tick();
    const timer = setInterval(() => void tick(), POLL_MS);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [token]);

  // Réponses du copilote (niveau « info ») : dites au lecteur d'écran à leur arrivée, séparées des alertes de sûreté.
  const copilotReplies = alerts.filter((a) => a.level === 'info');
  const safetyAlerts = alerts.filter((a) => a.level !== 'info');
  const lastReply = useRef(copilotReplies.length);
  const repliesAtSend = useRef(0);
  useEffect(() => {
    if (copilotReplies.length > lastReply.current) {
      const latest = copilotReplies[copilotReplies.length - 1];
      announce(`Rafik : ${latest.text}`, { interrupt: true });
      setNoReply(false);
    }
    lastReply.current = copilotReplies.length;
  }, [copilotReplies]);

  useEffect(() => {
    if (orderSentAt === null) return;
    const timer = setTimeout(() => {
      if (lastReply.current <= repliesAtSend.current) setNoReply(true); // aucune réponse depuis l'envoi
    }, REPLY_HINT_MS);
    return () => clearTimeout(timer);
  }, [orderSentAt]);

  const sendOrder = () => {
    const text = order.trim();
    if (!text) return;
    setOrderProblem(null);
    setNoReply(false);
    const sent = rideSocket.send({ type: 'user_request', modality: 'text', text });
    if (!sent) {
      const message = 'Pas de connexion à la course : votre demande n’est pas partie. Réessayez dans un instant.';
      setOrderProblem(message);
      announce(message, { interrupt: true });
      return;
    }
    setOrder('');
    repliesAtSend.current = lastReply.current;
    setOrderSentAt(Date.now());
    announce('Demande envoyée à Rafik.', { interrupt: true });
  };

  // Connecté = le jeton a été accepté par le serveur (le `joined` est arrivé).
  const joined = role === 'trusted_contact' && connection === 'connected';
  const refused = role === 'trusted_contact' && lastError?.code === 'forbidden';

  const submit = async () => {
    if (busy) return;
    setBusy(true);
    setProblem(null);
    const result = await pairWithCode(input);
    setBusy(false);
    if (!result.ok) {
      setProblem(result.message);
      announce(result.message, { interrupt: true });
    } else {
      announce('Code accepté. Vous êtes lié. Vous serez connecté à chacun de ses trajets.', { interrupt: true });
    }
  };

  const quit = () => {
    void leaveLink();
    announce('Vous avez quitté le lien avec le passager.', { interrupt: true });
  };
  const quitButton = (
    <BigButton
      variant="quiet"
      label="Quitter le lien"
      accessibilityHint="Vous ne suivrez plus les trajets de cette personne. Elle devra vous donner un nouveau code."
      onPress={quit}
    />
  );

  if (token && !joined) {
    return (
      <SafeAreaView style={styles.screen} edges={['bottom']}>
        <ScrollView contentContainerStyle={styles.content}>
          <AppText variant="title" accessibilityRole="header">
            Vous êtes lié au passager
          </AppText>
          <AppText variant="body" accessibilityLiveRegion="polite">
            {refused
              ? 'Le serveur refuse l’accès à cette course. Je vérifie votre lien.'
              : 'Aucune course en cours. Dès que la personne commence un trajet, vous êtes connecté automatiquement : gardez cette application ouverte.'}
          </AppText>
          {quitButton}
        </ScrollView>
      </SafeAreaView>
    );
  }

  if (joined && !refused) {
    return (
      <SafeAreaView style={styles.screen} edges={['bottom']}>
        <ScrollView contentContainerStyle={styles.content} keyboardShouldPersistTaps="handled">
          <AppText variant="title" accessibilityRole="header">
            Vous suivez le trajet
          </AppText>
          <AppText variant="body" accessibilityLiveRegion="polite">
            {rideState && ON_TRIP.has(rideState)
              ? 'EN ROUTE · Course en cours'
              : `Course : ${rideState ? RIDE_STATE_LABELS[rideState] : 'en attente'}`}
          </AppText>

          <AppText variant="bodyBold" accessibilityRole="header">
            Commander une course pour elle
          </AppText>
          <TextInput
            style={styles.orderInput}
            value={order}
            onChangeText={setOrder}
            placeholder="Ex. : commande-lui une course à la Clinique Pasteur"
            placeholderTextColor={colors.textSecondary}
            accessibilityLabel="Demande de course pour la personne que vous accompagnez"
            accessibilityHint="Rafik lui proposera la course. Rien n’est commandé sans son accord."
            returnKeyType="send"
            onSubmitEditing={sendOrder}
            maxLength={500}
          />
          {orderProblem && (
            <AppText style={styles.problem} accessibilityLiveRegion="assertive" accessibilityRole="alert">
              {orderProblem}
            </AppText>
          )}
          <BigButton
            variant="primary"
            label="Envoyer à Rafik"
            disabled={order.trim().length === 0}
            accessibilityHint="Envoie votre demande au copilote. La personne devra dire oui."
            onPress={sendOrder}
          />
          {copilotReplies
            .slice()
            .reverse()
            .map((reply, i) => (
              <View key={`${reply.ts}-${i}`} style={styles.reply} accessible accessibilityRole="text">
                <AppText variant="caption">Rafik</AppText>
                <AppText variant="bodyBold">{reply.text}</AppText>
              </View>
            ))}
          {noReply && (
            <AppText variant="caption" accessibilityLiveRegion="polite">
              Pas encore de réponse de Rafik. La personne a peut-être limité ce qu’elle partage avec vous.
            </AppText>
          )}

          <AppText variant="bodyBold" accessibilityRole="header">
            Alertes de sûreté
          </AppText>
          {safetyAlerts.length === 0 ? (
            <AppText variant="caption">Aucune alerte. Vous serez prévenu ici si quelque chose se passe.</AppText>
          ) : (
            safetyAlerts
              .slice()
              .reverse()
              .map((alert, i) => (
                <View key={`${alert.ts}-${i}`} style={styles.alert} accessible accessibilityRole="alert">
                  <AppText variant="bodyBold">{alert.text}</AppText>
                </View>
              ))
          )}
          {token && quitButton}
        </ScrollView>
      </SafeAreaView>
    );
  }

  const message = refused
    ? 'Le serveur a refusé l’accès à cette course. Demandez un nouveau code au passager.'
    : problem;

  return (
    <SafeAreaView style={styles.screen} edges={['bottom']}>
      <ScrollView contentContainerStyle={styles.content} keyboardShouldPersistTaps="handled">
        <AppText variant="title" accessibilityRole="header">
          Code du passager
        </AppText>
        <AppText variant="body">
          Entrez les six chiffres que la personne que vous accompagnez vous a donnés. Vous ne le ferez qu’une fois :
          ensuite, vous serez connecté automatiquement à chacun de ses trajets.
        </AppText>
        <TextInput
          style={styles.input}
          value={input}
          onChangeText={(text) => setInput(cleanCode(text).slice(0, 6))}
          keyboardType="number-pad"
          inputMode="numeric"
          maxLength={7}
          autoFocus
          placeholder="000000"
          placeholderTextColor={colors.textSecondary}
          accessibilityLabel="Code à six chiffres du passager"
          accessibilityHint="Saisissez les six chiffres puis validez."
          returnKeyType="done"
          onSubmitEditing={() => void submit()}
        />
        {message && (
          <AppText style={styles.problem} accessibilityLiveRegion="assertive" accessibilityRole="alert">
            {message}
          </AppText>
        )}
        <BigButton
          variant="primary"
          label={busy ? 'Vérification…' : 'Me lier à cette personne'}
          disabled={busy || cleanCode(input).length !== 6}
          accessibilityHint="Vérifie le code auprès du serveur."
          onPress={() => void submit()}
        />
      </ScrollView>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.background },
  content: { padding: spacing.lg, gap: spacing.lg },
  input: {
    minHeight: MIN_TOUCH + 24,
    borderRadius: radius.lg,
    borderWidth: 3,
    borderColor: colors.accent,
    backgroundColor: colors.surface,
    color: colors.text,
    fontFamily: fonts.display,
    fontSize: 44,
    letterSpacing: 8,
    textAlign: 'center',
    paddingHorizontal: spacing.md,
  },
  orderInput: {
    minHeight: MIN_TOUCH,
    borderRadius: radius.lg,
    borderWidth: 2,
    borderColor: colors.accent,
    backgroundColor: colors.surface,
    color: colors.text,
    fontFamily: fonts.text,
    fontSize: fontSize.body,
    paddingHorizontal: spacing.md,
  },
  reply: { backgroundColor: colors.surface, borderLeftWidth: 6, borderLeftColor: colors.accent, borderRadius: radius.md, padding: spacing.md },
  problem: { fontFamily: fonts.textBold, fontSize: fontSize.body, color: colors.danger },
  alert: { backgroundColor: colors.surface, borderLeftWidth: 6, borderLeftColor: colors.warning, borderRadius: radius.md, padding: spacing.md },
});
