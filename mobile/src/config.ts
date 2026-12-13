/**
 * Configuration de connexion au backend.
 *
 * Ordre de priorité pour l'adresse du WebSocket :
 *   1. EXPO_PUBLIC_BACKEND_URL (fichier mobile/.env, jamais commité ; voir .env.example).
 *      Ex. ws://192.168.1.12:8000/ws (wifi) ou wss://xxxx.trycloudflare.com/ws (tunnel).
 *   2. Déduite de l'adresse du serveur Expo (Constants.expoConfig.hostUri, présent uniquement
 *      en développement) : même IP que l'ordinateur, port 8000. Ne marche pas avec `--tunnel`.
 *
 * Jamais localhost : sur le téléphone, « localhost » désigne le téléphone lui-même.
 * Les variables EXPO_PUBLIC_* sont copiées dans le code de l'app : n'y mettez aucun secret.
 */

import Constants from 'expo-constants';

export const BACKEND_PORT = 8000;
export const WS_PATH = '/ws';

/** Course de démo partagée par les trois téléphones (passager, chauffeur, proche). */
export const DEMO_COURSE_ID: string = process.env.EXPO_PUBLIC_COURSE_ID || 'course-demo-1';

/**
 * Numéro appelé par « Appeler le chauffeur » (dernier mètre), le téléphone de la personne qui joue le chauffeur
 * en démo. Le contrat n'a pas encore d'appel intégré : on ouvre le composeur du téléphone (tel:).
 * Vide : le bouton annonce que l'appel n'est pas disponible (jamais de silence).
 */
export const DRIVER_PHONE: string = (process.env.EXPO_PUBLIC_DRIVER_PHONE ?? '').replace(/[^\d+]/g, '');

export type BackendUrlResult =
  | { ok: true; url: string; source: 'env' | 'expo_host' }
  | { ok: false; problem: string };

const LOCAL_HOST = /^(localhost|127\.\d+\.\d+\.\d+|0\.0\.0\.0|\[?::1\]?)$/i;

/** Extrait l'hôte d'une adresse « hôte:port » ou « ws://hôte:port/chemin » (sans URL(), incomplet sous React Native). */
function hostOf(address: string): string {
  const withoutScheme = address.replace(/^[a-z]+:\/\//i, '');
  const hostPort = withoutScheme.split('/')[0];
  if (hostPort.startsWith('[')) return hostPort.slice(0, hostPort.indexOf(']') + 1); // IPv6
  return hostPort.split(':')[0];
}

/** Complète le chemin /ws s'il manque et retire la barre finale. */
function withWsPath(url: string): string {
  const trimmed = url.replace(/\/+$/, '');
  const hasPath = /^[a-z]+:\/\/[^/]+\/./i.test(trimmed);
  return hasPath ? trimmed : trimmed + WS_PATH;
}

/**
 * Adresse HTTP du même serveur, déduite de l'adresse WebSocket (ws→http, wss→https, sans /ws).
 * Sert à la route voix `POST /rides/{course}/voice` (transcription de C, shared/protocol.md et app/nlu/README.md).
 */
export function httpBaseFromWs(wsUrl: string): string {
  const http = wsUrl.replace(/^ws(s?):\/\//i, (_m, s: string) => `http${s}://`);
  return http.replace(/\/ws\/?$/i, '').replace(/\/+$/, '');
}

/**
 * Position de démo envoyée si le GPS est refusé ou indisponible (aperçu web, salle sans signal) :
 * premier point du trajet de démo de A. Annoncée comme telle dans les journaux, jamais présentée comme réelle.
 */
export const USE_DEMO_POSITION: boolean = process.env.EXPO_PUBLIC_USE_DEMO_POSITION === '1';

export function resolveBackendUrl(): BackendUrlResult {
  const fromEnv = process.env.EXPO_PUBLIC_BACKEND_URL?.trim();
  if (fromEnv) {
    if (!/^wss?:\/\//i.test(fromEnv)) {
      return { ok: false, problem: "EXPO_PUBLIC_BACKEND_URL doit commencer par ws:// ou wss://" };
    }
    if (LOCAL_HOST.test(hostOf(fromEnv))) {
      return { ok: false, problem: "localhost désigne le téléphone : mettez l'IP wifi de l'ordinateur" };
    }
    return { ok: true, url: withWsPath(fromEnv), source: 'env' };
  }

  const expoHost = Constants.expoConfig?.hostUri; // ex. "192.168.1.12:8081", absent hors développement
  if (expoHost) {
    const host = hostOf(expoHost);
    // Avec --tunnel, hostUri pointe vers le tunnel Expo (port 80/443), pas vers le backend.
    if (!LOCAL_HOST.test(host) && !host.endsWith('.exp.direct')) {
      return { ok: true, url: `ws://${host}:${BACKEND_PORT}${WS_PATH}`, source: 'expo_host' };
    }
  }

  return {
    ok: false,
    problem: "Adresse du serveur inconnue : renseignez EXPO_PUBLIC_BACKEND_URL dans mobile/.env",
  };
}
