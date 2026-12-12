"""Planification d'itinéraire et re-vérification (A-12), au-dessus d'un `GeoProvider`.

Principe « règles d'abord » et économie d'appels externes :
  - `plan` est appelé UNE fois, à la création de la course : on mémorise l'itinéraire principal et ses
    alternatives. La surveillance d'écart (Shapely, service géo existant) travaille ensuite sur ce tracé
    SANS réseau.
  - `recheck_route` n'est appelé que sur demande explicite (par exemple après un écart confirmé) : il
    demande au fournisseur l'itinéraire depuis la position actuelle et le compare à l'original.
  - Si le fournisseur public tombe, `plan` renvoie le dernier plan connu avec `fallback=True` : la sûreté
    ne dépend jamais de la disponibilité d'un service externe. Faute de plan connu, on lève
    `GeoProviderError` plutôt que d'inventer un itinéraire.

Pas de dépendance à pyproj/shapely ici : les distances sont en haversine et la distance point-polyligne
utilise une projection équirectangulaire LOCALE (centrée sur le point testé). À l'échelle d'une ville
(quelques km) l'erreur est négligeable devant la tolérance de 100 m ; ce n'est pas adapté à des tracés
de milliers de km.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace

from .providers.base import (
    EARTH_RADIUS_M,
    GeoProvider,
    GeoProviderError,
    LatLon,
    RouteOption,
    distance_m,
    validate_position,
)

DEFAULT_ALTERNATIVE_TOLERANCE_M = 100.0  # « sur une alternative » = à moins de 100 m d'un de ses segments


# --------------------------------------------------------------------------- #
# Géométrie : point le plus proche d'une polyligne
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class PolylineProjection:
    """Projection d'un point sur une polyligne.

    distance_m  : distance du point à la polyligne (au point le plus proche).
    along_m     : distance parcourue sur la polyligne depuis son début jusqu'au point projeté.
    remaining_m : distance restante sur la polyligne depuis le point projeté jusqu'à sa fin.
    total_m     : longueur totale de la polyligne (haversine segment par segment).
    """

    distance_m: float
    along_m: float
    remaining_m: float
    total_m: float


def _to_local_xy(point: LatLon, origin: LatLon) -> tuple[float, float]:
    """Projection équirectangulaire locale (mètres), centrée sur `origin` : x vers l'est, y vers le nord."""
    x = math.radians(point[1] - origin[1]) * math.cos(math.radians(origin[0])) * EARTH_RADIUS_M
    y = math.radians(point[0] - origin[0]) * EARTH_RADIUS_M
    return x, y


def project_on_polyline(point: LatLon, polyline: Sequence[LatLon]) -> PolylineProjection:
    """Point de la polyligne le plus proche de `point` (segments, pas seulement sommets).

    Pourquoi les segments : OSRM renvoie un tracé dense mais pas infini ; mesurer seulement aux sommets
    ferait croire à un écart de plusieurs dizaines de mètres entre deux sommets éloignés.
    """
    if not polyline:
        raise ValueError("polyligne vide")
    segment_lengths = [distance_m(a, b) for a, b in zip(polyline, polyline[1:])]
    total = sum(segment_lengths)
    if len(polyline) == 1:
        d = distance_m(point, polyline[0])
        return PolylineProjection(d, 0.0, 0.0, 0.0)

    best_dist = math.inf
    best_along = 0.0
    walked = 0.0
    for (a, b), length in zip(zip(polyline, polyline[1:]), segment_lengths):
        ax, ay = _to_local_xy(a, point)  # le point testé est l'origine (0, 0)
        bx, by = _to_local_xy(b, point)
        dx, dy = bx - ax, by - ay
        seg_sq = dx * dx + dy * dy
        t = 0.0 if seg_sq == 0 else min(1.0, max(0.0, -(ax * dx + ay * dy) / seg_sq))
        dist = math.hypot(ax + t * dx, ay + t * dy)
        if dist < best_dist:
            best_dist = dist
            best_along = walked + t * length
        walked += length
    return PolylineProjection(best_dist, best_along, max(total - best_along, 0.0), total)


def distance_to_polyline_m(point: LatLon, polyline: Sequence[LatLon]) -> float:
    """Distance en mètres du point à la polyligne."""
    return project_on_polyline(point, polyline).distance_m


# --------------------------------------------------------------------------- #
# Planificateur
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class PlannedRoutes:
    """Résultat de `plan`. `fallback=True` : dernier itinéraire connu réutilisé (le fournisseur a échoué)."""

    primary: RouteOption
    alternatives: tuple[RouteOption, ...]
    fallback: bool


@dataclass(frozen=True)
class RouteCheck:
    """Résultat de `recheck_route`.

    current_to_destination : itinéraire depuis la position actuelle jusqu'à la destination.
    extra_distance_km / extra_duration_min : surcoût par rapport à ce qu'il restait de l'itinéraire
        original (valeurs brutes : négatives si le nouvel itinéraire est plus court ; l'appelant juge).
    on_alternative : la position est à moins de `alternative_tolerance_m` d'une alternative connue
        (donc un détour « légitime » plutôt qu'un écart inexpliqué). Remarque : près de l'origine,
        alternatives et principal se confondent ; ce booléen seul ne prouve pas qu'on a quitté le principal.
    """

    current_to_destination: RouteOption
    extra_distance_km: float
    extra_duration_min: float
    on_alternative: bool


class RoutePlanner:
    """Planifie l'itinéraire d'une course et le re-vérifie à la demande, avec repli sur le dernier plan."""

    def __init__(
        self,
        provider: GeoProvider,
        *,
        max_alternatives: int = 2,
        alternative_tolerance_m: float = DEFAULT_ALTERNATIVE_TOLERANCE_M,
    ) -> None:
        if max_alternatives < 0:
            raise ValueError("max_alternatives doit être positif ou nul")
        if alternative_tolerance_m <= 0:
            raise ValueError("alternative_tolerance_m doit être > 0")
        self._provider = provider
        self._max_alternatives = max_alternatives
        self._tolerance_m = alternative_tolerance_m
        self._plans: dict[str, PlannedRoutes] = {}  # dernier plan RÉUSSI par course

    def last_plan(self, ride_id: str) -> PlannedRoutes | None:
        """Dernier plan réussi mémorisé pour la course (sans appel externe)."""
        return self._plans.get(ride_id)

    def forget(self, ride_id: str) -> None:
        """Oublie le plan d'une course terminée (évite de garder des tracés en mémoire)."""
        self._plans.pop(ride_id, None)

    async def plan(self, ride_id: str, origin: LatLon, destination: LatLon) -> PlannedRoutes:
        """Calcule et mémorise l'itinéraire de la course ; à appeler UNE fois à sa création.

        Si le fournisseur échoue : dernier plan connu de cette course (`fallback=True`), sinon
        `GeoProviderError`. Les entrées invalides lèvent `ValueError` (bug de l'appelant, pas une panne).
        """
        o = validate_position(origin, "origine")
        d = validate_position(destination, "destination")
        try:
            options = await self._provider.route(o, d, alternatives=self._max_alternatives > 0)
            if not options:
                raise GeoProviderError("aucun itinéraire renvoyé")
        except GeoProviderError:
            known = self._plans.get(ride_id)
            if known is None:
                raise
            return replace(known, fallback=True)
        plan = PlannedRoutes(
            primary=options[0],
            alternatives=tuple(options[1 : 1 + self._max_alternatives]),
            fallback=False,
        )
        self._plans[ride_id] = plan
        return plan

    async def recheck_route(self, ride_id: str, position: LatLon, destination: LatLon) -> RouteCheck:
        """Itinéraire depuis `position`, comparé à ce qu'il restait de l'original.

        Distance restante de l'original = longueur du tracé principal à partir du point le plus proche
        de `position`. La durée restante est estimée au prorata de la distance (hypothèse : vitesse
        moyenne constante sur l'original) : c'est une estimation, pas une mesure.
        Échec du fournisseur ou course sans plan connu : `GeoProviderError` (pas de valeur inventée).
        """
        pos = validate_position(position)
        dest = validate_position(destination, "destination")
        plan = self._plans.get(ride_id)
        if plan is None:
            raise GeoProviderError("aucun itinéraire d'origine connu pour cette course")

        options = await self._provider.route(pos, dest, alternatives=False)
        if not options:
            raise GeoProviderError("aucun itinéraire renvoyé")
        current = options[0]

        projection = project_on_polyline(pos, plan.primary.points)
        fraction_left = projection.remaining_m / projection.total_m if projection.total_m > 0 else 0.0
        remaining_km = plan.primary.distance_km * fraction_left
        remaining_min = plan.primary.duration_min * fraction_left

        return RouteCheck(
            current_to_destination=current,
            extra_distance_km=current.distance_km - remaining_km,
            extra_duration_min=current.duration_min - remaining_min,
            on_alternative=self.is_on_alternative(pos, plan),
        )

    def is_on_alternative(self, position: LatLon, plan: PlannedRoutes) -> bool:
        """Vrai si la position est à moins de la tolérance (100 m par défaut) d'un segment d'une alternative."""
        pos = validate_position(position)
        return any(distance_to_polyline_m(pos, alt.points) <= self._tolerance_m for alt in plan.alternatives)
