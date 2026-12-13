"""Assemblage du concierge sur la plateforme de A (A-13) : toute commande passe par `PlatformBooking`.

`build_concierge(platform=app.state.platform, ...)` donne un concierge dont `create_ride` crée une VRAIE course chez A
(registre, itinéraire, chauffeur, état `driver_assigned`). Rien ne change à la règle : `create_ride` n'est appelé
qu'après le « oui » du passager (autorisation à usage unique, cf. concierge.py).

Prix : le passager a dit oui à un prix ANNONCÉ par le concierge (calcul de prix de A, trajet estimé à vol d'oiseau).
La plateforme recalcule le sien (itinéraire réel quand il est joignable). S'ils diffèrent, l'écart est journalisé
(`rafik.wiring`) et gardé dans `price_gaps` : il n'est jamais caché, et c'est à A de dire lequel fait foi.
"""

from __future__ import annotations

import logging

from ..core.ride import RideRegistry
from ..platforms.simulator import FALLBACK_DETOUR_FACTOR, FALLBACK_SPEED_KMH, PlatformBooking
from .concierge import Concierge
from .concierge_tools import (
    ConciergeToolbox,
    PassengerOutbox,
    PassengerPositions,
    PlaceDirectory,
    ProposalMessage,
    RequestUnderstanding,
    StraightLineRoute,
)
from .tools import ToolRegistry
from .trace import TraceEmitter

logger = logging.getLogger("rafik.wiring")

# Même hypothèse que l'itinéraire de secours de A : sans service d'itinéraire, prix annoncé = prix enregistré.
PLATFORM_ALIGNED_ROUTE = StraightLineRoute(detour_factor=FALLBACK_DETOUR_FACTOR, speed_kmh=FALLBACK_SPEED_KMH)


class PlatformRideBooking:
    """`RideBooking` du concierge : délègue à `PlatformBooking` (A), puis compare le prix enregistré au prix annoncé."""

    def __init__(self, booking: PlatformBooking, rides: RideRegistry) -> None:
        self._booking = booking
        self._rides = rides
        self.price_gaps: list[tuple[str, int, int]] = []  # (course, annoncé, enregistré), en millimes

    async def create(self, course_id: str, proposal: ProposalMessage, driver_id: str) -> str:
        ride_id = await self._booking.create(course_id, proposal, driver_id)
        charged = self._rides.get(ride_id).price_millimes
        if charged is not None and charged != proposal.price_millimes:
            self.price_gaps.append((course_id, proposal.price_millimes, charged))
            logger.warning(
                "écart de prix course=%s : annoncé %d, enregistré par la plateforme %d (millimes)",
                course_id, proposal.price_millimes, charged,
            )
        return ride_id

    async def cancel(self, course_id: str, ride_id: str) -> None:
        await self._booking.cancel(course_id, ride_id)


def build_concierge(
    *,
    platform: object,
    rides: RideRegistry,
    understanding: RequestUnderstanding,
    places: PlaceDirectory,
    positions: PassengerPositions,
    outbox: PassengerOutbox,
    registry: ToolRegistry,
    trace: TraceEmitter,
    passenger_id: str = "passenger",
) -> Concierge:
    """Concierge prêt à l'emploi, ses outils enregistrés, ses commandes envoyées à `platform` (`app.state.platform`)."""
    toolbox = ConciergeToolbox(
        understanding=understanding,
        places=places,
        positions=positions,
        booking=PlatformRideBooking(PlatformBooking(platform, passenger_id=passenger_id), rides),
        outbox=outbox,
        route=PLATFORM_ALIGNED_ROUTE,
    )
    toolbox.register(registry)
    return Concierge(registry=registry, toolbox=toolbox, trace=trace)
