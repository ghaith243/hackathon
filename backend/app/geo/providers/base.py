"""Contrat des fournisseurs géospatiaux (A-12) : types, erreur commune, validation des entrées.

Patterns :
  - Strategy : le reste du backend (routage, outils de lecture des agents, rejeu) ne parle qu'à
    `GeoProvider`. Changer de fournisseur = changer UNE variable d'environnement (`RAFIK_GEO_PROVIDER`),
    sans toucher aux appelants.
  - Adapter : chaque implémentation (OSM, fake, plus tard Google) traduit le format de SON API
    (OSRM en GeoJSON [lon, lat], Nominatim en chaînes, Overpass en éléments) vers les types ci-dessous.

Pourquoi des fournisseurs gratuits (OSM) d'abord : le prototype doit tourner sans carte bancaire ni clé
d'API commitée, et les trois services OpenStreetMap (OSRM, Nominatim, Overpass) couvrent le besoin
(itinéraire, géocodage, repères proches). En contrepartie ils ont des conditions d'usage strictes
(voir `osm.py`) et aucune garantie de disponibilité : d'où le cache, le délai maximal et le repli.

Emplacement prévu d'une implémentation Google (NON écrite ici, volontairement) :
  `app/geo/providers/google.py` avec une classe `GoogleProvider` qui respecterait ce même protocole :
    - `route`            -> Routes API (`routes.googleapis.com/directions/v2:computeRoutes`,
                            `computeAlternativeRoutes: true`) ;
    - `search_place`     -> Places API (Text Search) ;
    - `reverse_geocode`  -> Geocoding API ;
    - `nearby_landmarks` -> Places API (Nearby Search).
  La clé viendrait d'une variable d'environnement (jamais du code), et `get_provider("google")` serait la
  seule ligne à ajouter dans `providers/__init__.py`. Les appelants n'auraient rien à changer.

Convention de coordonnées : `LatLon = (latitude, longitude)` en degrés WGS84, comme `app.geo.replay.Point`.
ATTENTION : GeoJSON et OSRM utilisent l'ordre inverse (longitude, latitude) ; la conversion est faite
dans l'adaptateur, jamais ailleurs.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

LatLon = tuple[float, float]  # (latitude, longitude), WGS84

EARTH_RADIUS_M = 6_371_000.0
MAX_TEXT_LENGTH = 200  # au-delà, ce n'est plus un nom de lieu (et on ne l'envoie pas à un tiers)


class GeoProviderError(Exception):
    """Échec du fournisseur : réseau, délai dépassé, réponse invalide ou service indisponible.

    C'est LA seule exception « métier » que les appelants doivent prévoir : ils décident du repli
    (dernier itinéraire connu, liste vide, mode dégradé). On ne renvoie jamais une valeur inventée.
    Le message ne contient ni texte de recherche ni coordonnées (il peut finir dans un journal).
    """


@dataclass(frozen=True)
class RouteOption:
    """Un itinéraire : tracé (lat, lon), distance en km, durée en minutes."""

    points: tuple[LatLon, ...]
    distance_km: float
    duration_min: float


@dataclass(frozen=True)
class PlaceHit:
    """Un lieu trouvé par une recherche textuelle."""

    name: str
    lat: float
    lon: float
    category: str | None = None


@dataclass(frozen=True)
class Landmark:
    """Un repère proche (pharmacie, café, arrêt de bus...) avec sa distance à la position demandée."""

    name: str
    category: str
    lat: float
    lon: float
    distance_m: float


@runtime_checkable
class GeoProvider(Protocol):
    """Interface commune des fournisseurs géo. Toutes les méthodes sont asynchrones.

    Toute implémentation doit : valider ses entrées (`ValueError`), lever `GeoProviderError` sur tout
    échec externe, et ne jamais effectuer d'appel externe en dehors d'un appel explicite d'une méthode.
    """

    async def route(
        self, origin: LatLon, destination: LatLon, *, alternatives: bool = True
    ) -> list[RouteOption]:
        """Itinéraires voiture de `origin` à `destination` ; l'élément [0] est le principal."""
        ...

    async def search_place(
        self, text: str, *, near: LatLon | None = None, radius_m: float = 30000
    ) -> list[PlaceHit]:
        """Lieux correspondant à `text`, de préférence dans `radius_m` mètres autour de `near`."""
        ...

    async def reverse_geocode(self, position: LatLon) -> str | None:
        """Adresse lisible de `position`, ou `None` si le service ne connaît rien à cet endroit."""
        ...

    async def nearby_landmarks(self, position: LatLon, radius_m: float = 150) -> list[Landmark]:
        """Repères dans `radius_m` mètres de `position`, triés du plus proche au plus éloigné."""
        ...


def distance_m(a: LatLon, b: LatLon) -> float:
    """Distance haversine en mètres entre deux points (même formule que `app.geo.replay.haversine_m`).

    Dupliquée ici (6 lignes) pour que les fournisseurs ne dépendent pas du module de rejeu, qui tire
    les salles WebSocket et le protocole : un service de géocodage n'a pas à les importer.
    """
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(h)))


# --------------------------------------------------------------------------- #
# Validation des entrées (partagée par toutes les implémentations)
# --------------------------------------------------------------------------- #


def validate_position(value: LatLon, name: str = "position") -> LatLon:
    """Vérifie qu'une coordonnée est finie et dans les bornes WGS84 ; `ValueError` sinon.

    Pourquoi : un NaN ou une latitude de 400 envoyé à un service externe donne au mieux une erreur
    opaque, au pire un résultat absurde qu'un agent pourrait annoncer à un passager.
    """
    try:
        lat, lon = value
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} : un couple (latitude, longitude) est attendu") from exc
    if not (math.isfinite(lat) and math.isfinite(lon)):
        raise ValueError(f"{name} : latitude et longitude doivent être finies")
    if not -90.0 <= lat <= 90.0:
        raise ValueError(f"{name} : latitude hors de [-90, 90]")
    if not -180.0 <= lon <= 180.0:
        raise ValueError(f"{name} : longitude hors de [-180, 180]")
    return (lat, lon)


def validate_text(text: str, name: str = "texte") -> str:
    """Texte de recherche non vide (après suppression des espaces) et d'au plus 200 caractères."""
    if not isinstance(text, str):
        raise ValueError(f"{name} : une chaîne de caractères est attendue")
    cleaned = text.strip()
    if not cleaned:
        raise ValueError(f"{name} : ne doit pas être vide")
    if len(cleaned) > MAX_TEXT_LENGTH:
        raise ValueError(f"{name} : au plus {MAX_TEXT_LENGTH} caractères")
    return cleaned


def validate_radius(radius_m: float, name: str = "rayon") -> float:
    """Rayon en mètres strictement positif et fini."""
    try:
        radius = float(radius_m)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} : un nombre est attendu") from exc
    if not math.isfinite(radius) or radius <= 0:
        raise ValueError(f"{name} : doit être un nombre fini strictement positif")
    return radius
