/**
 * Données EN DUR de l'espace du proche (E-02) : aucune connexion au serveur à cette étape.
 * E-05 les remplacera par les messages du serveur (ride_state, vehicle_position, trusted_alert, escalation_update).
 * Toutes les valeurs sont FICTIVES (noms, plaque, heures, distances), choisies pour la démo.
 */

export const DEMO_TRIP = {
  passengerName: 'Amira',
  destination: 'Clinique Pasteur',
  arrivalTime: '14 h 24',
  driverName: 'Karim',
  car: 'Peugeot 301 grise',
  plate: '123 TU 4567',
  steps: [
    { id: 'ordered', label: 'Course commandée', time: '14 h 02', done: true },
    { id: 'boarded', label: 'Montée confirmée avec le code', time: '14 h 09', done: true },
    { id: 'arrival', label: 'Arrivée prévue', time: '14 h 24', done: false },
  ],
} as const;

export const DEMO_ALERT = {
  title: 'Le trajet d’Amira s’écarte de l’itinéraire',
  facts: [
    { label: 'Écart', value: 'environ 600 m de l’itinéraire prévu' },
    { label: 'Depuis', value: '14 h 16' },
    { label: 'Question de Rafik', value: 'posée à 14 h 17, sans réponse après 20 secondes' },
  ],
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
