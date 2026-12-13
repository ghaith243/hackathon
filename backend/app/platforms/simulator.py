"""Simulateur de course (A-13) : la plateforme du MVP. Tout est déterministe, rien ne quitte la machine.

`request_ride` :
  1. attribue le chauffeur avec label le plus proche (`assign_driver`, A-09), sauf si l'appelant en a déjà choisi un ;
  2. calcule l'itinéraire principal et jusqu'à 2 alternatives (`RoutePlanner`, A-12). Si le service d'itinéraire est
     injoignable ET qu'aucun plan n'est connu : itinéraire de SECOURS en ligne droite (`route_is_fallback`), la
     course et sa surveillance continuent ; la distance estimée sert alors au prix ;
  3. calcule le prix d'après `config/pricing_<pays>.json` (A-09) à partir de la distance et de la durée ;
  4. crée la course dans le registre (point de prise en charge renseigné ICI), puis la passe à `driver_assigned`.

Idempotent : redemander la même `ride_id` renvoie le même billet sans rien recréer (un « oui » répété ne commande
jamais deux fois). `cancel_ride` suit la machine à états : impossible une fois le passager dans la voiture.
Le simulateur n'invente aucun tarif : les valeurs viennent de la configuration (provisoires pour la Tunisie).
"""

from __future__ import annotations

import logging
import math
from collections.abc import Iterable

from ..core.dispatch import DEMO_DRIVERS, Driver, assign_driver
from ..core.pricing import estimate_price
from ..core.ride import DuplicateRide, RideError, RideRegistry, UnknownRide
from ..geo.providers.base import GeoProviderError
from ..geo.replay import haversine_m
from ..geo.routing import RoutePlanner
from ..protocol import RideState
from .base import PlatformError, RideRequest, RideStatus, RideTicket

logger = logging.getLogger("rafik.platform")

FALLBACK_SPEED_KMH = 30.0  # vitesse supposée pour estimer la durée d'un itinéraire de secours (PROVISOIRE)
FALLBACK_DETOUR_FACTOR = 1.3  # une route est plus longue que la ligne droite (PROVISOIRE, ordre de grandeur urbain)
DRIVER_SPEED_KMH = 25.0  # vitesse supposée du chauffeur vers le passager, pour l'estimation d'arrivée (PROVISOIRE)


class SimulatorPlatform:
    def __init__(
        self,
        rides: RideRegistry,
        *,
        planner: RoutePlanner | None = None,
        drivers: Iterable[Driver] | None = None,
        country: str = "tn",
    ) -> None:
        self._rides = rides
        self._planner = planner
        self._drivers = tuple(DEMO_DRIVERS if drivers is None else drivers)
        self._country = country
        self._tickets: dict[str, RideTicket] = {}

    async def request_ride(self, request: RideRequest) -> RideTicket:
        existing = self._tickets.get(request.ride_id)
        if existing is not None and self._rides.has(request.ride_id):
            if self._rides.get(request.ride_id).state not in (RideState.CANCELLED, RideState.ARRIVED):
                return existing  # idempotence
        driver = self._choose_driver(request)
        origin = (request.pickup.lat, request.pickup.lon)
        destination = (request.dropoff.lat, request.dropoff.lon)
        points, alternatives, distance_km, duration_min, fallback = await self._route(request, origin, destination)
        price = estimate_price(distance_km, duration_min, self._country)
        distance_to_pickup_km = haversine_m(driver.position, origin) / 1000
        eta_min = max(1, math.ceil(distance_to_pickup_km / DRIVER_SPEED_KMH * 60))
        try:
            self._rides.create(
                request.ride_id,
                passenger_id=request.passenger_id,
                destination=request.dropoff,
                price_millimes=price.price_millimes,
                planned_route=points,
                pickup=request.pickup,
                alternative_routes=alternatives,
                distance_km=distance_km,
                duration_min=duration_min,
            )
        except DuplicateRide as exc:
            raise PlatformError(f"la course {request.ride_id} existe déjà et n'est pas réutilisable") from exc
        await self._rides.transition(request.ride_id, RideState.DRIVER_ASSIGNED, reason="platform_assigned", driver_id=driver.id)
        ticket = RideTicket(
            ride_id=request.ride_id,
            driver=driver,
            price_millimes=price.price_millimes,
            assistance_premium_millimes=price.assistance_premium,
            eta_min=eta_min,
            distance_km=distance_km,
            duration_min=duration_min,
            route_is_fallback=fallback,
        )
        self._tickets[request.ride_id] = ticket
        return ticket

    async def cancel_ride(self, ride_id: str) -> None:
        try:
            await self._rides.transition(ride_id, RideState.CANCELLED, reason="cancelled_by_passenger")
        except UnknownRide as exc:
            raise PlatformError(f"course inconnue : {ride_id}") from exc
        except RideError as exc:  # transition interdite : le passager est déjà dans la voiture, ou course terminée
            raise PlatformError(f"annulation impossible : {exc}") from exc

    async def ride_status(self, ride_id: str) -> RideStatus:
        try:
            ride = self._rides.get(ride_id)
        except UnknownRide as exc:
            raise PlatformError(f"course inconnue : {ride_id}") from exc
        return RideStatus(ride_id=ride_id, state=ride.state, driver_id=ride.driver_id)

    # ------------------------------------------------------------------ interne

    def _choose_driver(self, request: RideRequest) -> Driver:
        if request.driver_id is not None:
            chosen = next((d for d in self._drivers if d.id == request.driver_id), None)
            if chosen is None:
                raise PlatformError(f"chauffeur inconnu : {request.driver_id}")
            return chosen
        return assign_driver(request.pickup, self._drivers).driver

    async def _route(self, request, origin, destination):
        if self._planner is not None:
            try:
                plan = await self._planner.plan(request.ride_id, origin, destination)
            except GeoProviderError:
                logger.warning("itinéraire indisponible ride=%s : trajet de secours en ligne droite", request.ride_id)
            else:
                return (
                    list(plan.primary.points),
                    [list(alt.points) for alt in plan.alternatives],
                    plan.primary.distance_km,
                    plan.primary.duration_min,
                    plan.fallback,
                )
        straight_km = haversine_m(origin, destination) / 1000
        distance_km = round(straight_km * FALLBACK_DETOUR_FACTOR, 3)
        duration_min = round(distance_km / FALLBACK_SPEED_KMH * 60, 1)
        return [origin, destination], [], distance_km, duration_min, True


class PlatformBooking:
    """Passerelle vers le `RideBooking` de l'agent concierge (B) : `commander` passe par `RidePlatform`.

    `proposal` : toute proposition portant `pickup`, `dropoff` (des `Place`). `course_id` sert d'identifiant de course."""

    def __init__(self, platform: SimulatorPlatform | object, passenger_id: str = "passenger") -> None:
        self._platform = platform
        self._passenger_id = passenger_id

    async def create(self, course_id: str, proposal, driver_id: str) -> str:
        ticket = await self._platform.request_ride(  # type: ignore[attr-defined]
            RideRequest(
                ride_id=course_id,
                passenger_id=self._passenger_id,
                pickup=proposal.pickup,
                dropoff=proposal.dropoff,
                driver_id=driver_id,
            )
        )
        return ticket.ride_id

    async def cancel(self, course_id: str, ride_id: str) -> None:
        await self._platform.cancel_ride(ride_id)  # type: ignore[attr-defined]
