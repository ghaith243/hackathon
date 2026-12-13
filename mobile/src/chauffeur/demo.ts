/**
 * Données EN DUR de l'espace chauffeur (E-01) : aucune connexion au serveur à cette étape.
 * E-03 remplacera ces valeurs par les messages du serveur (proposition de course, position, mot code).
 *
 * Toutes les valeurs sont FICTIVES, choisies pour la démo :
 * - le prix de la course reprend l'estimation affichée au passager pour la clinique Pasteur ;
 * - la prime d'assistance N'EXISTE PAS encore dans le calcul de prix de A : montant à confirmer avec l'équipe.
 */

export interface DriverRequest {
  passengerName: string;
  /** Distance jusqu'au point de prise en charge, en mètres. */
  pickupDistanceM: number;
  pickupEtaMin: number;
  pickupLandmark: string;
  destination: string;
  /** Montants en dinars tunisiens (millimes : 3 décimales). */
  fareDt: number;
  assistanceBonusDt: number;
  /** Mot code que le chauffeur dit à voix haute pour que la passagère le reconnaisse. */
  codeWord: string;
  /** Distance restante quand le chauffeur est sur place (écran de prise en charge). */
  closeDistanceM: number;
  /** Côté où se trouve la passagère par rapport à la voiture. */
  side: 'gauche' | 'droite';
}

export const DEMO_REQUEST: DriverRequest = {
  passengerName: 'Amira',
  pickupDistanceM: 650,
  pickupEtaMin: 3,
  pickupLandmark: 'devant la pharmacie',
  destination: 'Clinique Pasteur',
  fareDt: 7.642,
  assistanceBonusDt: 1.5, // À CONFIRMER : pas encore dans le calcul de prix (A).
  codeWord: 'Jasmin',
  closeDistanceM: 8,
  side: 'droite',
};

/**
 * Point de prise en charge de la course de démo du serveur (premier point de backend/app/geo/data/route_normal.json,
 * vers lequel converge route_approach.json). Sert à afficher la distance réelle de la voiture rejouée.
 */
export const DEMO_PICKUP = { lat: 36.8065, lon: 10.1815 } as const;

/** Sous cette distance, la voiture est « sur place » (même seuil que le guidage du dernier mètre du serveur). */
export const ON_SITE_M = 50;

/** « 7,642 DT » : virgule décimale et millimes, comme sur un ticket tunisien. */
export function formatDt(amount: number): string {
  return `${amount.toFixed(3).replace('.', ',')} DT`;
}

/** Pour la voix : « 7 dinars 642 ». */
export function speakDt(amount: number): string {
  const dinars = Math.floor(amount);
  const millimes = Math.round((amount - dinars) * 1000);
  const unit = dinars > 1 ? 'dinars' : 'dinar';
  return millimes ? `${dinars} ${unit} ${millimes}` : `${dinars} ${unit}`;
}

export function formatDistance(meters: number): string {
  return meters >= 1000 ? `${(meters / 1000).toFixed(1).replace('.', ',')} km` : `${meters} m`;
}

/** Les 3 consignes à l'arrivée, dans l'ordre où le chauffeur les applique. */
export function arrivalSteps(request: DriverRequest): string[] {
  return [
    'Annoncez-vous à voix haute en arrivant.',
    `Dites le code sonore\u00a0: «\u00a0${request.codeWord}\u00a0».`,
    'Proposez votre bras et indiquez la portière.',
  ];
}
