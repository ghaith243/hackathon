/**
 * Itinéraire de la course de démo, lu sur le serveur (GET /salle/routes, le même que la salle de contrôle).
 * Affichage seulement : la surveillance de l'itinéraire reste au serveur.
 */

import { useEffect, useState } from 'react';

import { httpBaseFromWs, resolveBackendUrl } from '@/config';
import type { LatLon } from '@/geo';

export interface DemoRoute {
  planned: LatLon[];
  pickup: LatLon;
  destination: LatLon;
}

type Pair = [number, number];

const toLatLon = ([lat, lon]: Pair): LatLon => ({ lat, lon });

let cached: DemoRoute | null = null;

async function fetchRoute(): Promise<DemoRoute | null> {
  const backend = resolveBackendUrl();
  if (!backend.ok) return null;
  try {
    const response = await fetch(`${httpBaseFromWs(backend.url)}/salle/routes`);
    if (!response.ok) return null;
    const data = (await response.json()) as { planned: Pair[]; pickup: Pair; destination: Pair };
    return { planned: data.planned.map(toLatLon), pickup: toLatLon(data.pickup), destination: toLatLon(data.destination) };
  } catch (error) {
    console.warn('[chauffeur] itinéraire de démo indisponible', error);
    return null;
  }
}

/** L'itinéraire, ou null tant qu'il n'est pas arrivé (ou si le serveur ne le donne pas). */
export function useDemoRoute(): DemoRoute | null {
  const [route, setRoute] = useState<DemoRoute | null>(cached);
  useEffect(() => {
    if (cached) return;
    let alive = true;
    void fetchRoute().then((r) => {
      if (r) cached = r;
      if (alive) setRoute(r);
    });
    return () => {
      alive = false;
    };
  }, []);
  return route;
}
