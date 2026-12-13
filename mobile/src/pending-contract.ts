/**
 * Messages DEMANDÉS à A mais pas encore dans shared/protocol.md. Ils vivent ici, pas dans protocol.ts
 * (fichier de A, à ne pas modifier). Le jour où A les ajoute au contrat, on déplace les types et on supprime
 * ce fichier.
 *
 * `last_meter` (serveur → passager seulement) : envoyé quand le chauffeur entre à moins de 50 m du point de prise
 * en charge, puis à chaque palier. Le serveur connaît tout : le chauffeur attribué (Driver.name/car/plate chez A),
 * la distance (ApproachTracker de A), le repère (outil reperes_proches de l'agent dernier mètre de B).
 * Le code sonore DOIT venir du serveur : le chauffeur et la passagère doivent entendre le même.
 *
 * {"type": "last_meter", "distance_m": 18, "driver": {"name": "Salma", "car": "Peugeot 208 blanche",
 *  "plate": "100 TUN 0002"}, "sound_code": "Jasmin", "landmark": "devant la pharmacie, à votre droite"}
 */

import type { LatLon } from '@/geo';

export interface DriverInfo {
  name: string;
  car: string;
  plate: string;
}

export interface LastMeter {
  type: 'last_meter';
  distance_m: number;
  driver: DriverInfo;
  sound_code: string;
  landmark?: string;
}

export type PendingServerMessage = LastMeter;

/** Reconnaît un message en attente de contrat ; null sinon (le client l'ignore alors comme avant). */
export function parsePendingMessage(raw: string): PendingServerMessage | null {
  try {
    const data = JSON.parse(raw) as Partial<LastMeter> | null;
    if (
      data?.type === 'last_meter' &&
      typeof data.distance_m === 'number' &&
      typeof data.sound_code === 'string' &&
      typeof data.driver?.name === 'string' &&
      typeof data.driver.car === 'string' &&
      typeof data.driver.plate === 'string'
    ) {
      return data as LastMeter;
    }
  } catch {
    // JSON invalide : déjà signalé par le client
  }
  return null;
}

/**
 * `distress` (passager → serveur) : DANS shared/protocol.md et dans backend/app/protocol.py, mais pas encore
 * dans mobile/src/protocol.ts (fichier de A). Même forme que le contrat : `lat` et `lon` ensemble ou pas du tout.
 * À déplacer dans protocol.ts quand A l'y ajoute.
 */
export type DistressMessage = { type: 'distress' } | { type: 'distress'; lat: number; lon: number };

/** Messages client du contrat absents de protocol.ts. */
export type PendingClientMessage = DistressMessage;

// ---------------------------------------------------------------------------
// Repli de démo, tant que `last_meter` n'existe pas côté serveur.
// Tout est marqué « (démo) » à l'écran, comme la flotte fictive de A (backend/app/core/dispatch.py).
// ---------------------------------------------------------------------------

/** d2 de la flotte de démo de A : le chauffeur AVEC label d'assistance le plus proche du départ de la démo. */
export const DEMO_DRIVER: DriverInfo = { name: 'Salma (démo)', car: 'Peugeot 208 blanche', plate: '100 TUN 0002' };
export const DEMO_SOUND_CODE = 'Jasmin';
/**
 * Point de prise en charge de la démo de A : premier point de backend/app/geo/data/route_normal.json,
 * vers lequel converge son scénario `approach`. COPIE de sa donnée : à garder synchronisée (ou à recevoir
 * du serveur dans `last_meter`).
 */
export const DEMO_PICKUP: LatLon = { lat: 36.8065, lon: 10.1815 };
