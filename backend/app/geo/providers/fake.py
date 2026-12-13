"""Fournisseur géo factice, déterministe et hors-ligne (A-12), pour les autres modules et leurs tests.

Pourquoi : les tests des agents, du moniteur ou de la démo ne doivent JAMAIS dépendre d'un service public
(lent, limité, indisponible, non reproductible). Ce fournisseur respecte le même contrat que `OsmProvider`
(mêmes validations, mêmes types, mêmes erreurs), donc un module testé avec lui se comporte pareil en vrai.

  - route : ligne droite interpolée en `n_points` points ; distance haversine ; durée à `speed_kmh`
    (30 km/h par défaut). Des alternatives peuvent être injectées sous forme de tracés.
  - recherche : sous-chaîne insensible à la casse dans une liste de lieux fournie.
  - erreurs injectables : `set_error("route", GeoProviderError("..."), times=1)` pour tester le repli.
  - `calls` garde la liste des méthodes appelées (assertions du type « aucun appel réseau superflu »).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from .base import (
    GeoProviderError,
    Landmark,
    LatLon,
    PlaceHit,
    RouteOption,
    distance_m,
    validate_position,
    validate_radius,
    validate_text,
)

_METHODS = ("route", "search_place", "reverse_geocode", "nearby_landmarks")
REVERSE_MATCH_M = 200.0  # un lieu connu à moins de 200 m « nomme » la position


def polyline_length_m(points: Sequence[LatLon]) -> float:
    """Longueur d'un tracé en mètres (somme des distances haversine)."""
    return sum(distance_m(a, b) for a, b in zip(points, points[1:]))


class FakeGeoProvider:
    """Implémentation en mémoire de `GeoProvider`."""

    def __init__(
        self,
        places: Sequence[PlaceHit] = (),
        landmarks: Sequence[Landmark] = (),
        alternative_paths: Sequence[Sequence[LatLon]] = (),
        *,
        speed_kmh: float = 30.0,
        n_points: int = 20,
    ) -> None:
        if speed_kmh <= 0 or n_points < 2:
            raise ValueError("vitesse > 0 et au moins 2 points attendus")
        self.places = list(places)
        self.landmarks = list(landmarks)
        self.alternative_paths = [tuple(path) for path in alternative_paths]
        self.speed_kmh = speed_kmh
        self.n_points = n_points
        self.calls: list[str] = []
        self._errors: dict[str, tuple[GeoProviderError, int | None]] = {}

    # ------------------------------------------------------------------ #
    # Erreurs injectables
    # ------------------------------------------------------------------ #

    def set_error(self, method: str, error: GeoProviderError | None, times: int | None = None) -> None:
        """Fait échouer `method` avec `error` (`times` fois, ou en permanence si `None`) ; `error=None` l'annule."""
        if method not in _METHODS:
            raise ValueError(f"méthode inconnue : {method}")
        if error is None:
            self._errors.pop(method, None)
        else:
            self._errors[method] = (error, times)

    def _check(self, method: str) -> None:
        self.calls.append(method)
        entry = self._errors.get(method)
        if entry is None:
            return
        error, remaining = entry
        if remaining is not None:
            if remaining <= 1:
                del self._errors[method]
            else:
                self._errors[method] = (error, remaining - 1)
        raise error

    # ------------------------------------------------------------------ #
    # GeoProvider
    # ------------------------------------------------------------------ #

    def _option(self, points: Sequence[LatLon]) -> RouteOption:
        length = polyline_length_m(points)
        return RouteOption(
            points=tuple(points),
            distance_km=length / 1000.0,
            duration_min=length / 1000.0 / self.speed_kmh * 60.0,
        )

    async def route(
        self, origin: LatLon, destination: LatLon, *, alternatives: bool = True
    ) -> list[RouteOption]:
        o = validate_position(origin, "origine")
        d = validate_position(destination, "destination")
        self._check("route")
        steps = self.n_points - 1
        line = [
            (o[0] + (d[0] - o[0]) * i / steps, o[1] + (d[1] - o[1]) * i / steps) for i in range(self.n_points)
        ]
        options = [self._option(line)]
        if alternatives:
            options.extend(self._option(path) for path in self.alternative_paths)
        return options

    async def search_place(
        self, text: str, *, near: LatLon | None = None, radius_m: float = 30000
    ) -> list[PlaceHit]:
        query = validate_text(text, "texte de recherche").casefold()
        center = validate_position(near, "near") if near is not None else None
        radius = validate_radius(radius_m)
        self._check("search_place")
        hits = [place for place in self.places if query in place.name.casefold()]
        if center is not None:
            hits = [place for place in hits if distance_m(center, (place.lat, place.lon)) <= radius]
            hits.sort(key=lambda place: distance_m(center, (place.lat, place.lon)))
        return hits

    async def reverse_geocode(self, position: LatLon) -> str | None:
        pos = validate_position(position)
        self._check("reverse_geocode")
        best: tuple[float, PlaceHit] | None = None
        for place in self.places:
            dist = distance_m(pos, (place.lat, place.lon))
            if dist <= REVERSE_MATCH_M and (best is None or dist < best[0]):
                best = (dist, place)
        return best[1].name if best else None

    async def nearby_landmarks(self, position: LatLon, radius_m: float = 150) -> list[Landmark]:
        pos = validate_position(position)
        radius = validate_radius(radius_m)
        self._check("nearby_landmarks")
        found = [replace(lm, distance_m=distance_m(pos, (lm.lat, lm.lon))) for lm in self.landmarks]
        found = [lm for lm in found if lm.distance_m <= radius]
        found.sort(key=lambda lm: lm.distance_m)
        return found
