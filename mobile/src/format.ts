/** Formats lus et affichés au passager (D-03). */

/** 14500 → « 14,500 DT » (affichage tunisien : 3 décimales, virgule). */
export function priceDisplay(millimes: number): string {
  return `${(millimes / 1000).toFixed(3).replace('.', ',')} DT`;
}

/** 14500 → « 14 dinars 500 » ; 14000 → « 14 dinars » (plus clair à l'oreille que « 14 virgule 500 »). */
export function priceSpoken(millimes: number): string {
  const dinars = Math.floor(millimes / 1000);
  const rest = millimes % 1000;
  const base = `${dinars} ${dinars > 1 ? 'dinars' : 'dinar'}`;
  return rest ? `${base} ${rest}` : base;
}

export function minutesSpoken(minutes: number): string {
  return minutes <= 1 ? '1 minute' : `${minutes} minutes`;
}
