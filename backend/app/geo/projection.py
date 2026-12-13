"""Projection des coordonnées en mètres (A-12).

Shapely calcule en géométrie PLANE : il faut donc des mètres, pas des degrés (un degré de longitude à Tunis
vaut ≈ 89 km, un degré de latitude ≈ 111 km).

Choix : UTM zone 32 Nord (EPSG:32632), avec `pyproj`. Pourquoi :
  - la Tunisie (≈ 7,5° E à 11,6° E) est couverte par les fuseaux 32 (6°–12° E) et, pour l'extrême ouest, 31/32 ;
    Tunis (10,18° E) est à ≈ 1,2° du méridien central du fuseau 32 (9° E) ;
  - UTM est une projection conforme, standard, dont l'erreur d'échelle est bornée (facteur 0,9996 au méridien
    central, < 0,04 % de plus à 1,2° de celui-ci) : sur un seuil de 300 m, l'écart est de quelques centimètres ;
  - c'est la projection que tout le monde sait vérifier (pas de formule maison à défendre devant le jury).

Si `pyproj` n'est pas installé (poste de dev minimal), on retombe sur la projection locale équirectangulaire,
suffisante à l'échelle d'une ville : la sûreté ne dépend jamais d'une dépendance facultative.
"""

from __future__ import annotations

import math
from typing import Protocol

EARTH_RADIUS_M = 6_371_000.0
TUNISIA_UTM_EPSG = "EPSG:32632"


class Projection(Protocol):
    def to_xy(self, lat: float, lon: float) -> tuple[float, float]: ...


class LocalProjection:
    """Projection équirectangulaire centrée sur (lat0, lon0) : x vers l'est, y vers le nord, en mètres.

    x = R · cos(lat0) · Δlon     y = R · Δlat

    On corrige la convergence des méridiens avec cos(lat0) ; c'est suffisant à l'échelle d'une course en
    ville (quelques dizaines de kilomètres autour du centre).
    """

    def __init__(self, lat0: float, lon0: float) -> None:
        self.lat0, self.lon0 = lat0, lon0
        self._m_per_deg_lat = math.radians(1) * EARTH_RADIUS_M
        self._m_per_deg_lon = self._m_per_deg_lat * math.cos(math.radians(lat0))

    def to_xy(self, lat: float, lon: float) -> tuple[float, float]:
        return ((lon - self.lon0) * self._m_per_deg_lon, (lat - self.lat0) * self._m_per_deg_lat)


try:  # dépendance déclarée dans requirements.txt, mais jamais indispensable
    from pyproj import Transformer

    _TO_UTM = Transformer.from_crs("EPSG:4326", TUNISIA_UTM_EPSG, always_xy=True)
except Exception:  # noqa: BLE001 — pyproj absent ou base de projections illisible
    _TO_UTM = None


class UtmProjection:
    """UTM 32 N (EPSG:32632) via pyproj. Les mètres sont décalés d'une origine (lat0, lon0) pour garder des
    nombres petits (la précision flottante compte pour des seuils de l'ordre du mètre)."""

    def __init__(self, lat0: float, lon0: float) -> None:
        if _TO_UTM is None:
            raise RuntimeError("pyproj n'est pas disponible")
        self.lat0, self.lon0 = lat0, lon0
        self._x0, self._y0 = _TO_UTM.transform(lon0, lat0)

    def to_xy(self, lat: float, lon: float) -> tuple[float, float]:
        x, y = _TO_UTM.transform(lon, lat)
        return (x - self._x0, y - self._y0)


def utm_available() -> bool:
    return _TO_UTM is not None


def make_projection(lat0: float, lon0: float) -> Projection:
    """UTM 32 N si pyproj est là, sinon projection locale."""
    return UtmProjection(lat0, lon0) if _TO_UTM is not None else LocalProjection(lat0, lon0)
