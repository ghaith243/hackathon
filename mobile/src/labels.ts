/**
 * Libellés français lus à voix haute, partagés par les écrans de D et de E.
 * `Record<RideState, …>` : si le contrat ajoute un état, TypeScript signale ici le libellé manquant.
 */

import type { ConnectionStatus } from '@/ws/client';
import type { RideState, Role } from '@/protocol';

export const ROLE_LABELS: Record<Role, string> = {
  passenger: 'Passager',
  driver: 'Chauffeur',
  trusted_contact: 'Proche',
};

export const RIDE_STATE_LABELS: Record<RideState, string> = {
  requested: 'Course demandée',
  driver_assigned: 'Chauffeur attribué',
  driver_en_route: 'Chauffeur en route',
  driver_arrived: 'Chauffeur arrivé au point de départ',
  picked_up: 'Passager à bord',
  in_progress: 'Trajet en cours',
  arrived: 'Arrivé à destination',
  cancelled: 'Course annulée',
  replacement_pending: 'Remplacement du véhicule en cours',
};

/** Texte court affiché, et phrase annoncée au lecteur d'écran quand l'état change. */
export const CONNECTION_LABELS: Record<ConnectionStatus, { short: string; spoken: string }> = {
  idle: { short: 'Hors course', spoken: 'Déconnecté de la course.' },
  connecting: { short: 'Connexion…', spoken: 'Connexion au serveur en cours.' },
  connected: { short: 'Connecté', spoken: 'Connecté au serveur.' },
  reconnecting: { short: 'Reconnexion…', spoken: 'Connexion perdue. Reconnexion en cours.' },
  failed: { short: 'Version refusée', spoken: "Le serveur refuse cette version de l'application." },
};
