/**
 * Identité du téléphone, gardée d'une ouverture de l'app à l'autre (lien permanent passager ↔ proche, A-14).
 *
 * - `deviceId` : identifiant fixe, tiré une seule fois. C'est le `user_id` du `join` (passager) et le `contact_id` du
 *   `POST /pairing` (proche) : le serveur s'en sert pour relier un proche à un passager d'une course à l'autre.
 * - `contactToken` : jeton remis au proche par le serveur quand il a saisi le code. Il l'envoie dans `join.pair_token`
 *   et dans l'en-tête `X-Contact-Token`. Il n'est JAMAIS journalisé ni affiché.
 *
 * Pas de comptes : ces identifiants ne sont pas authentifiés (limite assumée du prototype, voir shared/protocol.md §3 bis).
 * Stockage : même schéma que src/voice/settings.ts (petit fichier JSON via expo-file-system ; localStorage sur le web).
 * Un stockage en panne ne bloque rien : les valeurs restent en mémoire pour la session.
 */

import { File, Paths } from 'expo-file-system';
import { Platform } from 'react-native';

interface Identity {
  deviceId: string;
  contactToken: string | null;
}

const FILE_NAME = 'rafik-identite.json';
const ALPHABET = 'abcdefghijklmnopqrstuvwxyz0123456789';

/** `[A-Za-z0-9_-]{1,64}` comme l'exige le contrat. Math.random suffit : ce n'est pas un secret, juste un nom stable. */
function newDeviceId(): string {
  let id = 'd-';
  for (let i = 0; i < 14; i += 1) id += ALPHABET[Math.floor(Math.random() * ALPHABET.length)];
  return id;
}

function parse(raw: string | null): Identity {
  try {
    const data = raw ? (JSON.parse(raw) as Partial<Identity>) : {};
    const deviceId = typeof data.deviceId === 'string' && /^[A-Za-z0-9_-]{1,64}$/.test(data.deviceId) ? data.deviceId : newDeviceId();
    const contactToken = typeof data.contactToken === 'string' && data.contactToken.length >= 16 ? data.contactToken : null;
    return { deviceId, contactToken };
  } catch {
    return { deviceId: newDeviceId(), contactToken: null };
  }
}

function load(): Identity {
  try {
    if (Platform.OS === 'web') return parse(globalThis.localStorage?.getItem(FILE_NAME) ?? null);
    const file = new File(Paths.document, FILE_NAME);
    return parse(file.exists ? file.textSync() : null);
  } catch (e) {
    console.warn('[identité] lecture impossible, identité temporaire', e);
    return parse(null);
  }
}

function save(identity: Identity): void {
  const json = JSON.stringify(identity);
  try {
    if (Platform.OS === 'web') {
      globalThis.localStorage?.setItem(FILE_NAME, json);
      return;
    }
    const file = new File(Paths.document, FILE_NAME);
    if (!file.exists) file.create();
    file.write(json).catch((e: unknown) => console.warn('[identité] écriture impossible', e));
  } catch (e) {
    console.warn('[identité] écriture impossible', e);
  }
}

let current: Identity = load();
save(current); // fixe l'identifiant tiré au premier lancement

const listeners = new Set<() => void>();

export function getDeviceId(): string {
  return current.deviceId;
}

export function getContactToken(): string | null {
  return current.contactToken;
}

/** Garde (ou efface, avec null) le jeton du proche. */
export function setContactToken(token: string | null): void {
  current = { ...current, contactToken: token };
  save(current);
  listeners.forEach((l) => l());
}

export function onIdentityChange(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
