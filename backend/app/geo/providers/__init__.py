"""Fournisseurs géospatiaux (A-12) : point d'entrée et sélection par variable d'environnement.

`get_provider()` lit `RAFIK_GEO_PROVIDER` : "osm" (par défaut) ou "fake". Le choix par configuration
(pattern Strategy) permet de tourner hors-ligne en test/démo sans modifier le code appelant, et d'ajouter
plus tard "google" par une seule branche ici (voir `base.py`).

Chaque appel crée une NOUVELLE instance : le cache et le limiteur de débit vivent dans l'instance, donc
l'application doit en créer une seule (au démarrage) et la partager entre les modules.
"""

from __future__ import annotations

import os

from .base import (
    GeoProvider,
    GeoProviderError,
    Landmark,
    LatLon,
    PlaceHit,
    RouteOption,
)
from .fake import FakeGeoProvider
from .osm import OsmProvider

DEFAULT_PROVIDER = "osm"


def get_provider(name: str | None = None) -> GeoProvider:
    """Fournisseur demandé, sinon `RAFIK_GEO_PROVIDER`, sinon "osm" ; `ValueError` si le nom est inconnu."""
    chosen = (name or os.environ.get("RAFIK_GEO_PROVIDER") or DEFAULT_PROVIDER).strip().lower()
    if chosen == "osm":
        return OsmProvider()
    if chosen == "fake":
        return FakeGeoProvider()
    raise ValueError(f"fournisseur géo inconnu : {chosen!r} (attendu : 'osm' ou 'fake')")


__all__ = [
    "FakeGeoProvider",
    "GeoProvider",
    "GeoProviderError",
    "Landmark",
    "LatLon",
    "OsmProvider",
    "PlaceHit",
    "RouteOption",
    "get_provider",
]
