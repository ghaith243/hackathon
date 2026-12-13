/**
 * Gestes du passager, au même endroit pour toute l'app : compter des touches, et l'appui long d'urgence.
 *
 * Compter les touches : on attend TAP_WINDOW_MS après la dernière touche avant de décider. C'est ce qui
 * empêche de confondre « une touche = oui » avec le début de « trois touches = détresse » ; le prix est un
 * « oui » pris en compte 0,4 s plus tard.
 *
 * Avec TalkBack / VoiceOver, le lecteur d'écran garde les touches pour lui : les mêmes choix passent par ses
 * actions (voir les écrans). Ce module ne sert qu'aux gestes « nus ».
 */

import { useEffect, useRef } from 'react';

/** Délai après la dernière touche avant de compter (ms). Même valeur partout, pour que la main l'apprenne. */
export const TAP_WINDOW_MS = 380;

/** Nombre de touches du code de détresse, pendant le trajet. */
export const DISTRESS_TAPS = 3;

/** Bouton d'urgence : durée de l'appui (ms). Assez long pour ne pas partir par accident. */
export const EMERGENCY_HOLD_MS = 3000;

/**
 * Compte les touches rapprochées et appelle `onCount(n)` une fois la série finie.
 * Retourne `tap` (à appeler à chaque touche) et `reset` (une série interrompue, par exemple par un appui long).
 */
export function useTapCounter(onCount: (count: number) => void, windowMs = TAP_WINDOW_MS) {
  const count = useRef(0);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const latest = useRef(onCount);

  useEffect(() => {
    latest.current = onCount;
  }, [onCount]);

  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );

  const reset = () => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    count.current = 0;
  };

  const tap = () => {
    count.current += 1;
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      const n = count.current;
      reset();
      latest.current(n);
    }, windowMs);
  };

  return { tap, reset };
}
