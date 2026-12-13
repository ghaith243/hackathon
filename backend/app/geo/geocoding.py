"""Fonctions de géocodage « sans plantage » (A-12), destinées à être enregistrées comme OUTILS DE LECTURE.

Ces trois fonctions minces sont ce que la passerelle d'outils (B, C) expose aux agents : `chercher_lieu`,
`reperes_proches`, etc. Un outil de lecture ne doit jamais faire tomber l'agent : si le fournisseur
échoue (réseau, délai, réponse invalide), on renvoie un repli neutre (`[]` ou `None`) et l'agent dit
simplement qu'il n'a rien trouvé, au lieu de planter ou d'inventer un lieu.

Vie privée : l'avertissement journalisé ne contient NI le texte cherché (qui peut être une adresse de
domicile) NI les coordonnées exactes, seulement le nom de l'opération et le type d'erreur.

Les entrées invalides (texte vide, latitude absurde) lèvent toujours `ValueError` : c'est un bug de
l'appelant, pas une panne du fournisseur, et le masquer cacherait l'erreur.
"""

from __future__ import annotations

import logging

from .providers.base import GeoProvider, GeoProviderError, Landmark, LatLon, PlaceHit

logger = logging.getLogger("rafik.geo")


async def search_place(provider: GeoProvider, text: str, near: LatLon | None = None) -> list[PlaceHit]:
    """Lieux correspondant à `text` ; liste vide si le fournisseur échoue."""
    try:
        return await provider.search_place(text, near=near)
    except GeoProviderError as exc:
        logger.warning("géocodage : recherche de lieu indisponible (%s)", exc)
        return []


async def reverse_geocode(provider: GeoProvider, position: LatLon) -> str | None:
    """Adresse lisible de `position` ; `None` si inconnue ou si le fournisseur échoue."""
    try:
        return await provider.reverse_geocode(position)
    except GeoProviderError as exc:
        logger.warning("géocodage : adresse indisponible (%s)", exc)
        return None


async def nearby_landmarks(provider: GeoProvider, position: LatLon, radius_m: float = 150) -> list[Landmark]:
    """Repères proches triés par distance ; liste vide si le fournisseur échoue."""
    try:
        return await provider.nearby_landmarks(position, radius_m)
    except GeoProviderError as exc:
        logger.warning("géocodage : repères proches indisponibles (%s)", exc)
        return []
