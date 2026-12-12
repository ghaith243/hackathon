/**
 * Guidage de proximité du dernier mètre (D-04) : vibrations qui se rapprochent quand la voiture approche,
 * et paliers vocaux. Les fonctions de calcul sont pures (testables sans téléphone).
 *
 * Rythme (voir le commit « guidage du dernier mètre » pour la justification) :
 * - au-delà de 50 m : rien (trop tôt, la vibration deviendrait un bruit de fond qu'on ignore) ;
 * - de 50 m à 5 m : intervalle = 0,5 s × (d / 5)^0,6 → 2 s à 50 m, 1,1 s à 20 m, 0,75 s à 10 m, 0,5 s à 5 m.
 *   Principe du compteur Geiger : la courbe accélère surtout près du but, là où la différence compte ;
 * - sous 5 m : plancher à 0,5 s. Plus vite, les impulsions se fondent en bourdonnement qu'on ne compte plus,
 *   et le GPS d'un téléphone ne permet pas d'affiner honnêtement sous quelques mètres.
 * La force change aussi (légère > 20 m, moyenne 5–20 m, forte < 5 m) : un second indice si le rythme est mal perçu.
 * Ces valeurs sont des points de départ, à régler avec une utilisatrice.
 */

import { useEffect, useRef } from 'react';

import * as haptics from '@/a11y/haptics';

export const PROXIMITY_START_M = 50;
export const NEAR_FLOOR_M = 5;
export const ANNOUNCE_THRESHOLDS_M = [50, 20, 10, 5] as const;
/** Un palier n'est ré-annoncé que si la voiture est repassée au-delà de palier + marge (GPS qui oscille). */
export const REARM_MARGIN_M = 5;

const SLOWEST_MS = 2000;
const FASTEST_MS = 500;
/** Exposant tel que l'intervalle passe de 2 s (50 m) à 0,5 s (5 m) : log(4) / log(10). */
const EXPONENT = Math.log(SLOWEST_MS / FASTEST_MS) / Math.log(PROXIMITY_START_M / NEAR_FLOOR_M);

export type PulseLevel = 'light' | 'medium' | 'heavy';

/** Intervalle entre deux vibrations (ms), ou null si la voiture est trop loin pour vibrer. */
export function vibrationIntervalMs(distanceM: number): number | null {
  if (!Number.isFinite(distanceM) || distanceM > PROXIMITY_START_M) return null;
  const d = Math.max(distanceM, NEAR_FLOOR_M);
  return Math.round(FASTEST_MS * (d / NEAR_FLOOR_M) ** EXPONENT);
}

export function pulseLevel(distanceM: number): PulseLevel {
  if (distanceM > 20) return 'light';
  if (distanceM > NEAR_FLOOR_M) return 'medium';
  return 'heavy';
}

/** Arrondi pour la voix et l'affichage : au mètre sous 10 m, sinon aux 5 m (le GPS n'est pas plus précis). */
export function roundDistance(distanceM: number): number {
  return distanceM < 10 ? Math.max(1, Math.round(distanceM)) : Math.round(distanceM / 5) * 5;
}

/** Suit les paliers déjà annoncés. `update(d)` renvoie le palier franchi à annoncer, ou null. */
export class ThresholdTracker {
  private announced = new Set<number>();

  update(distanceM: number): number | null {
    // Ré-armement : la voiture s'est éloignée nettement au-delà d'un palier déjà dit.
    for (const t of [...this.announced]) {
      if (distanceM > t + REARM_MARGIN_M) this.announced.delete(t);
    }
    // Le plus proche des paliers franchis et pas encore dits (si on saute de 30 m à 8 m, on dit « 10 »).
    const crossed = ANNOUNCE_THRESHOLDS_M.filter((t) => distanceM <= t && !this.announced.has(t));
    if (crossed.length === 0) return null;
    crossed.forEach((t) => this.announced.add(t));
    return Math.min(...crossed);
  }

  reset(): void {
    this.announced.clear();
  }
}

/**
 * Boucle de vibrations tant que `active` et que la distance est ≤ 50 m. Lit toujours la DERNIÈRE distance
 * (le rythme s'adapte à chaque position reçue sans relancer la boucle). `onPulse` est appelé à chaque vibration :
 * l'écran s'en sert pour faire pulser le radar au même rythme.
 */
export function useProximityHaptics(distanceM: number | null, active: boolean, onPulse?: (level: PulseLevel) => void) {
  const latest = useRef(distanceM);
  const pulseCb = useRef(onPulse);
  useEffect(() => {
    latest.current = distanceM;
    pulseCb.current = onPulse;
  });

  useEffect(() => {
    if (!active) return;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let stopped = false;

    const tick = () => {
      if (stopped) return;
      const d = latest.current;
      const interval = d === null ? null : vibrationIntervalMs(d);
      if (d !== null && interval !== null) {
        const level = pulseLevel(d);
        haptics.proximity(level);
        pulseCb.current?.(level);
        timer = setTimeout(tick, interval);
      } else {
        timer = setTimeout(tick, 1000); // trop loin : on revérifie chaque seconde, sans vibrer
      }
    };
    tick();
    return () => {
      stopped = true;
      if (timer) clearTimeout(timer);
    };
  }, [active]);
}
