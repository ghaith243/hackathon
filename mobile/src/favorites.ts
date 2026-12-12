/**
 * Destinations favorites de démo (en dur : le contrat n'a pas encore de message pour les favoris).
 * Coordonnées approximatives, à remplacer par les lieux des maquettes.
 */

import type { Place } from '@/protocol';

export interface Favorite {
  id: string;
  /** Nom court affiché et lu. */
  name: string;
  /** Précision lue après le nom. */
  detail: string;
  place: Place;
}

export const FAVORITES: Favorite[] = [
  {
    id: 'home',
    name: 'Maison',
    detail: 'El Menzah',
    place: { lat: 36.8402, lon: 10.1771, label: 'Maison, El Menzah' },
  },
  {
    id: 'work',
    name: 'Travail',
    detail: 'Lac 2',
    place: { lat: 36.8466, lon: 10.2717, label: 'Travail, Lac 2' },
  },
  {
    id: 'pharmacy',
    name: 'Pharmacie',
    detail: 'Avenue Habib Bourguiba',
    place: { lat: 36.7999, lon: 10.1866, label: 'Pharmacie, avenue Habib Bourguiba' },
  },
];
