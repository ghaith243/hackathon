"""Adaptateur de plateformes (A-13, pattern Adapter) : TOUTE commande de course passe par `RidePlatform`.

Le reste du système ne sait pas si la course est commandée chez un simulateur ou chez une plateforme VTC partenaire.
MVP : `SimulatorPlatform` (platforms/simulator.py). Plateformes futures (VTC, livraison, e-commerce) : une classe
de plus qui implémente ce Protocol, branchée sur une API OFFICIELLE avec accord du partenaire. JAMAIS de scraping.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ..core.dispatch import Driver
from ..protocol import Place, RideState


class PlatformError(Exception):
    """La plateforme refuse ou ne peut pas exécuter la demande (course inconnue, annulation impossible…)."""


@dataclass(frozen=True)
class RideRequest:
    ride_id: str  # clé d'idempotence : redemander la même course ne la commande pas deux fois
    passenger_id: str
    pickup: Place
    dropoff: Place
    driver_id: str | None = None  # chauffeur déjà choisi par l'appelant ; sinon la plateforme attribue


@dataclass(frozen=True)
class RideTicket:
    ride_id: str
    driver: Driver
    price_millimes: int  # ce que paie le passager ; la prime d'assistance n'y est JAMAIS ajoutée
    assistance_premium_millimes: int
    eta_min: int  # minutes avant l'arrivée du chauffeur
    distance_km: float | None
    duration_min: float | None
    route_is_fallback: bool  # True : itinéraire de secours (ligne droite), le service d'itinéraire n'a pas répondu


@dataclass(frozen=True)
class RideStatus:
    ride_id: str
    state: RideState
    driver_id: str | None


class RidePlatform(Protocol):
    async def request_ride(self, request: RideRequest) -> RideTicket: ...

    async def cancel_ride(self, ride_id: str) -> None: ...

    async def ride_status(self, ride_id: str) -> RideStatus: ...
