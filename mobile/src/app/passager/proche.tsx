/**
 * Donner un code à son proche de confiance (ajout A-14). AUCUN bouton à chercher : tout l'écran sert de commande,
 * comme l'accueil (components/VoiceSurface.tsx).
 *
 * - à l'ouverture, Rafik demande le code au serveur et le LIT à voix haute, chiffre par chiffre ;
 * - UNE touche : le code est relu ; DEUX touches : le partage du système s'ouvre (SMS, WhatsApp…) avec un message prêt ;
 * - à la voix (maintenir l'écran) : « répète le code », « envoie le code », « nouveau code » ;
 * - avec TalkBack / VoiceOver : les actions « Répéter », « Envoyer le code », « Nouveau code » et « Retirer mon proche »
 *   du lecteur d'écran (retirer demande une confirmation : la même action, ou « oui » à la voix) ;
 * - le code ne sert qu'UNE fois : une fois le proche lié, il rejoint tout seul chacun des trajets suivants ;
 * - quand le proche est lié, le serveur le dit (`spoken` contact_paired) : la personne sait que ça a marché.
 * Le code s'affiche aussi en très grand pour une personne qui l'aide ou qui voit encore un peu.
 */

import { useEffect, useState } from 'react';
import { StyleSheet, View } from 'react-native';

import { announce } from '@/a11y/announce';
import { AppText } from '@/components/ui/AppText';
import { VoiceSurface } from '@/components/VoiceSurface';
import { useRideStore } from '@/store/rideStore';
import { colors, fonts, spacing } from '@/theme';
import { say } from '@/voice/answers';
import {
  askRevokeContact,
  codeToDisplay,
  confirmRevokeContact,
  repeatContactCode,
  requestContactCode,
  revokePending,
  shareContactCode,
} from '@/voice/contactCode';

const OPEN_DELAY_MS = 600; // laisse le lecteur d'écran lire le titre avant la voix de Rafik

/** Retirer ses proches : la première activation demande confirmation, la seconde (dans les 20 s) l'envoie. */
function revokeContact(): void {
  const reply = revokePending() ? confirmRevokeContact() : askRevokeContact();
  if (reply) say(reply);
}

export default function ContactCodeScreen() {
  const contactCode = useRideStore((s) => s.contactCode);
  const connection = useRideStore((s) => s.connection);
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    const timer = setTimeout(() => {
      announce('Je prépare le code pour votre proche.', { interrupt: true });
      requestContactCode(false); // même code s'il est encore valable, sinon un nouveau ; la réponse est lue par ws/sync.ts
    }, OPEN_DELAY_MS);
    return () => clearTimeout(timer);
  }, []);

  useEffect(() => {
    const tick = setInterval(() => setNow(Date.now()), 15_000);
    return () => clearInterval(tick);
  }, []);

  const valid = contactCode !== null && contactCode.expiresAt > now;
  const minutes = valid ? Math.max(1, Math.round((contactCode.expiresAt - now) / 60_000)) : 0;

  return (
    <VoiceSurface
      compact
      label={
        valid
          ? `Code pour votre proche : ${contactCode.code.split('').join(' ')}. Valable encore ${minutes} minutes.`
          : 'Code pour votre proche. Je le prépare.'
      }
      onRepeat={repeatContactCode}
      onDoubleTap={() => void shareContactCode()}
      actions={[
        { name: 'share_code', label: 'Envoyer le code à mon proche', run: () => void shareContactCode() },
        { name: 'new_code', label: 'Nouveau code', run: () => requestContactCode(true) },
        { name: 'revoke_contact', label: 'Retirer mon proche de confiance', run: revokeContact },
      ]}>
      <AppText variant="title" accessibilityRole="header">
        Code pour votre proche
      </AppText>
      {valid ? (
        <View style={styles.codeBox}>
          <AppText style={styles.code}>{codeToDisplay(contactCode.code)}</AppText>
          <AppText variant="caption" style={styles.codeNote}>
            Valable encore {minutes} min
          </AppText>
        </View>
      ) : (
        <AppText variant="body" accessibilityLiveRegion="polite">
          {connection === 'connected' ? 'Je prépare votre code…' : 'Connexion au serveur…'}
        </AppText>
      )}
      <AppText variant="caption">
        Ce code sert une seule fois : ensuite votre proche vous suit tout seul.
      </AppText>
      <AppText variant="caption">1 touche : relire · 2 touches : envoyer par message · maintenir : parler</AppText>
    </VoiceSurface>
  );
}

const styles = StyleSheet.create({
  codeBox: { backgroundColor: colors.ice, borderRadius: 24, padding: spacing.lg, alignItems: 'center', gap: spacing.xs },
  code: { fontFamily: fonts.display, fontSize: 64, letterSpacing: 6, color: colors.onAccent },
  codeNote: { color: colors.onAccent },
});
