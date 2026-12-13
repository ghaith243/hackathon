/**
 * Données EN DUR de l'espace du proche (E-02) : aucune connexion au serveur à cette étape.
 * E-05 les remplacera par les messages du serveur (ride_state, vehicle_position, trusted_alert, escalation_update).
 * Toutes les valeurs sont FICTIVES (noms, plaque, heures, distances), choisies pour la démo.
 */

export type Point = { x: number; y: number };

export const DEMO_TRIP = {
  passengerName: 'Amira',
  destination: 'Clinique Pasteur',
  arrivalTime: '14:24',
  etaMin: 9,
  lastUpdate: 'il y a 4 s',
  /** Part du trajet déjà faite (0 → 1). */
  progress: 0.55,
  driverName: 'Karim',
  car: 'Peugeot 301 grise',
  plate: '123 TU 4567',
  steps: [
    { id: 'ordered', label: 'Commandée', time: '14:02' },
    { id: 'boarded', label: 'Montée · code ✓', time: '14:09' },
    { id: 'arrival', label: 'Arrivée', time: '14:24' },
  ],
  /** Trajet dessiné sur la carte, en fractions de la carte (0 → 1). */
  route: [
    { x: 0.15, y: 0.82 },
    { x: 0.34, y: 0.7 },
    { x: 0.51, y: 0.5 },
    { x: 0.7, y: 0.36 },
    { x: 0.82, y: 0.22 },
  ] as Point[],
  /** Index du point de la voiture dans `route`. */
  carAt: 2,
} as const;

export const DEMO_ALERT = {
  title: 'Le trajet d’Amira s’écarte de l’itinéraire',
  since: 'depuis 14:16 · il y a 2 min',
  deviation: '≈ 600 m d’écart',
  /** Chaîne d'escalade : qui a été prévenu et où elle en est. */
  chain: [
    { id: 'passenger', step: '1', who: 'Amira', status: 'pas de réponse', state: 'missed' },
    { id: 'driver', step: '✓', who: 'Karim', status: 'a répondu', state: 'done' },
    { id: 'contact', step: '3', who: 'Vous', status: 'maintenant', state: 'current' },
    { id: 'operator', step: '4', who: 'Opérateur', status: 'suit aussi', state: 'watching' },
  ] as const,
  facts: [
    { label: 'Question de Rafik', value: '14:17 · sans réponse en 20 s' },
    { label: 'Chauffeur', value: '« Route barrée, détour » · 14:18' },
  ],
  planned: [
    { x: 0.12, y: 0.76 },
    { x: 0.36, y: 0.68 },
    { x: 0.52, y: 0.5 },
    { x: 0.72, y: 0.34 },
    { x: 0.82, y: 0.2 },
  ] as Point[],
  actual: [
    { x: 0.12, y: 0.76 },
    { x: 0.3, y: 0.62 },
    { x: 0.44, y: 0.46 },
    { x: 0.4, y: 0.62 },
    { x: 0.28, y: 0.7 },
  ] as Point[],
} as const;

/**
 * Petit message à montrer en revenant sur le suivi (ex. après « C'est une fausse alerte »).
 * Module simple plutôt qu'un paramètre d'adresse : le message ne doit pas réapparaître si on recharge la page.
 */
let pendingNotice: string | null = null;

export function setPendingNotice(message: string): void {
  pendingNotice = message;
}

export function takePendingNotice(): string | null {
  const message = pendingNotice;
  pendingNotice = null;
  return message;
}
