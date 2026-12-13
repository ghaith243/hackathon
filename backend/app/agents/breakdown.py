"""Remplacement après une panne : le gardien ne se contente pas d'alerter, il RÉSOUT le problème.

Répartition des rôles (« règles d'abord, IA ensuite ») :
- A juge la panne : déclarée par le chauffeur ET voiture à l'arrêt -> la course passe en `replacement_pending`
  (superviseur de sûreté). Une seule source de vérité : le gardien ne refait pas ce jugement.
- B (ce module) résout : nouveau chauffeur labellisé (attribution de A), `driver_assigned` puis
  `driver_en_route`, point de prise en charge déplacé sur le lieu de la panne si le passager était à bord
  (le dernier mètre vise alors ce point), facture du trajet en panne à zéro, message au proche.

Deux outils SENSIBLES, `replace_driver` et `inform_relative` : ils ne s'exécutent qu'avec une autorisation de
règle fabriquée par le gardien quand la course est réellement en `replacement_pending`. Le LLM ne peut pas
commander de remplacement : sa demande serait refusée (« blocked »).

Aucun LLM ici : un remplacement ne doit pas dépendre de la disponibilité du LLM.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol

from app.core.dispatch import DEMO_DRIVERS, Driver, assign_driver
from app.core.pricing import estimate_price
from app.core.ride import RideRegistry
from app.geo.monitor import MonitorConfig
from app.protocol import Place, RideState, Role, TrustedAlert

from .concierge_tools import COUNTRY, StraightLineRoute
from .phrases import format_minutes
from .tools import Tool, ToolArgs, ToolContext, ToolRegistry

logger = logging.getLogger("rafik.breakdown")

BREAKDOWN_REASON = "driver_breakdown"  # raison posée par le superviseur de A sur `replacement_pending`
REPLACEMENT_REASON = "driver_breakdown_replacement"
ON_BOARD_STATES = frozenset({RideState.PICKED_UP, RideState.IN_PROGRESS})  # le passager était dans la voiture
STOP_SPEED_MPS = MonitorConfig().stop_speed_mps  # même seuil d'arrêt que le moniteur et le superviseur de A
GUARDIAN = frozenset({"guardian"})


class NoArgs(ToolArgs):
    pass


def spoken_name(driver: Driver | None) -> str:
    """Nom prononcé : sans la mention « (démo) » de la flotte fictive."""
    return driver.name.removesuffix(" (démo)") if driver is not None else "Le chauffeur"


@dataclass(frozen=True)
class Fare:
    """Ce que paie le passager. Le trajet fait avec la voiture en panne vaut toujours 0."""

    quoted_millimes: int  # prix annoncé et accepté au départ
    broken_leg_millimes: int
    charged_millimes: int  # jamais plus que le prix annoncé
    basis: str


@dataclass(frozen=True)
class Replacement:
    old_driver: Driver | None
    new_driver: Driver
    minutes: int
    pickup: Place
    on_board: bool
    fare: Fare
    at: datetime  # instant de l'affectation (horloge du serveur)


class _Room(Protocol):
    def last_position(self, ride_id: str) -> Any: ...

    async def send_to_role(self, ride_id: str, role: Role, message: Any) -> int: ...


class BreakdownDesk:
    def __init__(
        self,
        *,
        rides: RideRegistry,
        rooms: _Room,
        fleet: Iterable[Driver] | None = None,
        route: StraightLineRoute | None = None,
        country: str = COUNTRY,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self._rides = rides
        self._rooms = rooms
        self._fleet = tuple(DEMO_DRIVERS if fleet is None else fleet)
        self._route = route or StraightLineRoute()
        self._country = country
        self._clock = clock
        self._drivers_of: dict[str, str] = {}  # dernier chauffeur affecté (effacé par A en replacement_pending)
        self._on_board: dict[str, bool] = {}
        self._replacements: dict[str, Replacement] = {}
        self._informed: set[str] = set()

    # ------------------------------------------------------------------ #
    # Mémoire de la course
    # ------------------------------------------------------------------ #

    def remember_driver(self, ride_id: str) -> None:
        if self._rides.has(ride_id) and (driver_id := self._rides.get(ride_id).driver_id):
            self._drivers_of[ride_id] = driver_id

    def note_breakdown(self, ride_id: str, previous: RideState) -> None:
        self._on_board[ride_id] = previous in ON_BOARD_STATES

    def forget(self, ride_id: str) -> None:
        for memory in (self._drivers_of, self._on_board, self._replacements):
            memory.pop(ride_id, None)
        self._informed.discard(ride_id)

    def broken_driver(self, ride_id: str) -> Driver | None:
        return self._driver(self._drivers_of.get(ride_id))

    def ride_state(self, ride_id: str) -> RideState | None:
        return self._rides.get(ride_id).state if self._rides.has(ride_id) else None

    def vehicle_speed_mps(self, ride_id: str) -> float | None:
        last = self._rooms.last_position(ride_id)
        return None if last is None else last.speed_mps

    def can_replace(self, ride_id: str) -> bool:
        return self.ride_state(ride_id) == RideState.REPLACEMENT_PENDING

    def can_inform(self, ride_id: str) -> bool:
        return ride_id in self._replacements and ride_id not in self._informed

    def replacement(self, ride_id: str) -> Replacement | None:
        return self._replacements.get(ride_id)

    def replaced_since(self, ride_id: str, since: datetime | None) -> bool:
        """Un remplacement a-t-il eu lieu depuis cet instant (la déclaration de panne) ?"""
        r = self._replacements.get(ride_id)
        return r is not None and (since is None or r.at >= since)

    def fare(self, ride_id: str) -> Fare:
        return self._replacements[ride_id].fare

    # ------------------------------------------------------------------ #
    # Outils
    # ------------------------------------------------------------------ #

    def register(self, registry: ToolRegistry) -> None:
        registry.register(Tool(
            "replace_driver",
            "Remplace le chauffeur en panne par le chauffeur labellisé le plus proche du passager. Réservé aux "
            "règles : autorisé seulement quand la course est en attente de remplacement.",
            NoArgs, self._replace, GUARDIAN, sensitive=True,
        ))
        registry.register(Tool(
            "inform_relative",
            "Informe le proche (message factuel, niveau info) du remplacement effectué. Réservé aux règles.",
            NoArgs, self._inform_relative, GUARDIAN, sensitive=True,
        ))

    async def _replace(self, ctx: ToolContext, args: NoArgs) -> Mapping[str, Any]:
        course_id = ctx.course_id
        ride = self._rides.get(course_id)
        if ride.state != RideState.REPLACEMENT_PENDING:  # filet : l'autorisation l'a déjà vérifié
            raise RuntimeError(f"course en {ride.state.value} : pas de remplacement")
        on_board = self._on_board.get(course_id, False)
        spot = self._vehicle_place(course_id)
        # Passager à bord : il attend là où la voiture est tombée en panne. Sinon : toujours au point de départ.
        pickup = spot if on_board and spot is not None else ride.pickup
        if pickup is None:
            raise RuntimeError("lieu où attend le passager inconnu")
        old = self.broken_driver(course_id)
        if old is None:
            # Sans savoir qui est en panne, la voiture en panne (à 0 m du passager) serait choisie : on refuse.
            raise RuntimeError("chauffeur en panne inconnu : remplacement automatique impossible")
        assignment = assign_driver(pickup, self._fleet, exclude={old.id})  # NoDriverAvailable -> erreur
        new = assignment.driver
        fare = self._settle(ride.price_millimes, spot, ride.destination, on_board)
        minutes = self._route.minutes_for(assignment.distance_m)

        if pickup != ride.pickup:
            await self._rides.relocate_pickup(course_id, pickup, reason=BREAKDOWN_REASON)
        await self._rides.transition(course_id, RideState.DRIVER_ASSIGNED, driver_id=new.id, reason=REPLACEMENT_REASON)
        # Le chauffeur est affecté : c'est un fait, enregistré AVANT l'étape suivante (qui peut échouer).
        self._drivers_of[course_id] = new.id
        self._replacements[course_id] = Replacement(old, new, minutes, pickup, on_board, fare, self._clock())
        logger.info("ride=%s remplacement %s -> %s", course_id, old.id, new.id)
        try:
            await self._rides.transition(course_id, RideState.DRIVER_EN_ROUTE, reason=REPLACEMENT_REASON)
        except Exception:  # noqa: BLE001 — affectation faite ; « en route » sera repris par le chauffeur ou A
            logger.exception("ride=%s passage à driver_en_route impossible après remplacement", course_id)
        return {
            "nouveau_chauffeur": spoken_name(new),
            "voiture": new.car,
            "plaque": new.plate,
            "label_assistance": new.assistance_label,
            "arrivee_min": minutes,
            "prise_en_charge": "lieu de la panne" if on_board else "point de départ",
            "facture": {
                "prix_annonce_millimes": fare.quoted_millimes,
                "trajet_en_panne_millimes": fare.broken_leg_millimes,
                "a_payer_millimes": fare.charged_millimes,
                "base": fare.basis,
            },
        }

    async def _inform_relative(self, ctx: ToolContext, args: NoArgs) -> Mapping[str, Any]:
        r = self._replacements[ctx.course_id]
        new = r.new_driver
        where = "pendant le trajet" if r.on_board else "en venant chercher le passager"
        text = (
            f"La voiture de {spoken_name(r.old_driver)} est tombée en panne {where}, elle est à l'arrêt. "
            f"Une autre voiture a été commandée automatiquement : {spoken_name(new)}, {new.car}, plaque {new.plate}, "
            f"chauffeur formé à l'accompagnement, arrivée prévue dans {format_minutes(r.minutes)}. "
            "Le passager a été prévenu. Le trajet en panne ne lui est pas facturé. Position ci-jointe."
        )
        message = TrustedAlert(level="info", text=text, position=r.pickup, ts=self._clock())
        await self._rooms.send_to_role(ctx.course_id, Role.TRUSTED_CONTACT, message)
        self._informed.add(ctx.course_id)
        return {"proche": "informé", "niveau_message": "info"}

    # ------------------------------------------------------------------ #
    # Calculs déterministes
    # ------------------------------------------------------------------ #

    def _settle(self, quoted: int, spot: Place | None, destination: Place, on_board: bool) -> Fare:
        """Le trajet en panne n'est pas facturé ; le passager ne paie jamais plus que le prix annoncé."""
        if not on_board:
            return Fare(quoted, 0, quoted, "aucun trajet fait avec la voiture en panne : prix annoncé inchangé")
        if spot is None:
            return Fare(quoted, 0, 0, "lieu de la panne inconnu : rien n'est facturé automatiquement")
        try:
            km, minutes = self._route.estimate(spot, destination)
            remaining = estimate_price(km, minutes, self._country).price_millimes
        except ValueError:  # PricingError en hérite : tarif indisponible
            logger.exception("tarif du trajet restant indisponible")
            return Fare(quoted, 0, 0, "tarif indisponible : rien n'est facturé automatiquement")
        return Fare(quoted, 0, min(remaining, quoted), "seul le trajet restant est facturé, plafonné au prix annoncé")

    def _vehicle_place(self, ride_id: str) -> Place | None:
        last = self._rooms.last_position(ride_id)
        return Place(lat=last.lat, lon=last.lon) if last is not None else None

    def _driver(self, driver_id: str | None) -> Driver | None:
        return next((d for d in self._fleet if d.id == driver_id), None) or next(
            (d for d in DEMO_DRIVERS if d.id == driver_id), None
        )
