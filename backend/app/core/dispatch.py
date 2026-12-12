"""A-09 · Attribution du chauffeur : le plus proche parmi ceux qui ont le label d'assistance.

Règle d'attribution (déterministe, sans LLM) :
1. on retire les chauffeurs exclus (déjà pris, ou en panne dans le cas d'un remplacement) ;
2. on ne garde que ceux qui portent le label d'assistance ;
3. on prend le plus proche (distance grand cercle) ; à distance égale, le plus petit `id`,
   donc le résultat ne dépend pas de l'ordre de la liste.

La flotte ci-dessous est de la DONNÉE de démonstration (fictive), pas une règle : elle est
injectable via le paramètre `drivers`. Les chauffeurs ne sont pas encore reliés à `RideRegistry`.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass

from app.geo.replay import Point, haversine_m
from app.protocol import Place

LAT_LIMIT = 90.0
LON_LIMIT = 180.0


class NoDriverAvailable(LookupError):
    """Aucun chauffeur éligible (avec label, non exclu) pour cette position."""


def _check_point(name: str, lat: object, lon: object) -> Point:
    for label, value, limit in (("latitude", lat, LAT_LIMIT), ("longitude", lon, LON_LIMIT)):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{name} : {label} doit être un nombre, reçu {value!r}")
        if not math.isfinite(value) or abs(value) > limit:
            raise ValueError(f"{name} : {label} hors limites, reçu {value!r}")
    return (float(lat), float(lon))  # type: ignore[arg-type]


@dataclass(frozen=True, slots=True)
class Driver:
    """Chauffeur (fictif en démo). `assistance_label` : formé à l'accompagnement de passagers aveugles."""

    id: str
    name: str
    car: str
    plate: str
    position: Point
    assistance_label: bool

    def __post_init__(self) -> None:
        for field in ("id", "name", "car", "plate"):
            value = getattr(self, field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"Driver.{field} doit être une chaîne non vide, reçu {value!r}")
        if not isinstance(self.assistance_label, bool):
            raise ValueError(f"Driver.assistance_label doit être un booléen, reçu {self.assistance_label!r}")
        lat, lon = self.position
        object.__setattr__(self, "position", _check_point("Driver.position", lat, lon))


@dataclass(frozen=True, slots=True)
class Assignment:
    """Chauffeur retenu et distance (m) jusqu'au passager."""

    driver: Driver
    distance_m: float


# Flotte FICTIVE autour du centre de Tunis. Départ de la démo : (36.8065, 10.1815). Le plus proche du
# départ (d1) n'a PAS le label : il prouve que le filtre sert. Plaques et noms inventés.
DEMO_DRIVERS: tuple[Driver, ...] = (
    Driver("d1", "Karim (démo)", "Kia Picanto grise", "100 TUN 0001", (36.8070, 10.1830), False),
    Driver("d2", "Salma (démo)", "Peugeot 208 blanche", "100 TUN 0002", (36.8110, 10.1850), True),
    Driver("d3", "Mehdi (démo)", "Renault Symbol noire", "100 TUN 0003", (36.8000, 10.1700), True),
    Driver("d4", "Nour (démo)", "Dacia Logan bleue", "100 TUN 0004", (36.8200, 10.1600), True),
    Driver("d5", "Walid (démo)", "Hyundai i10 rouge", "100 TUN 0005", (36.7900, 10.1900), False),
    Driver("d6", "Ines (démo)", "Citroën C3 verte", "100 TUN 0006", (36.8300, 10.2000), False),
)


def _as_point(position: Place | tuple[float, float]) -> Point:
    if isinstance(position, Place):
        return _check_point("position_passager", position.lat, position.lon)
    if isinstance(position, tuple) and len(position) == len(("lat", "lon")):
        return _check_point("position_passager", position[0], position[1])
    raise ValueError(f"position_passager doit être un Place ou un couple (lat, lon), reçu {position!r}")


def assign_driver(
    position_passager: Place | tuple[float, float],
    drivers: Iterable[Driver] | None = None,
    *,
    exclude: Iterable[str] = (),
) -> Assignment:
    """Retourne le chauffeur avec label le plus proche du passager, hors `exclude` (ids).

    Lève `NoDriverAvailable` si personne n'est éligible, `ValueError` si la position est invalide.
    La liste fournie n'est jamais modifiée.
    """
    origin = _as_point(position_passager)
    excluded = set(exclude)
    fleet = DEMO_DRIVERS if drivers is None else tuple(drivers)
    candidates = [d for d in fleet if d.assistance_label and d.id not in excluded]
    if not candidates:
        raise NoDriverAvailable("aucun chauffeur avec le label d'assistance n'est disponible")
    scored = [(haversine_m(origin, d.position), d) for d in candidates]
    distance, best = min(scored, key=lambda pair: (pair[0], pair[1].id))
    return Assignment(driver=best, distance_m=distance)
