"""Cycle de vie d'une course : machine à états (pattern State) et registre en mémoire.

Règle d'or : une course ne peut passer que par des états cohérents. Chaque état est un objet qui
sait quelles transitions il autorise ; toute autre transition lève `InvalidTransition`.
Code 100 % déterministe : aucun LLM ici.

    requested → driver_assigned → driver_en_route → driver_arrived → picked_up → in_progress → arrived
    annulation (cancelled) : possible tant que le passager n'est pas dans la voiture
    panne (replacement_pending) : depuis driver_assigned jusqu'à in_progress, puis un nouveau chauffeur
                                  reprend à driver_assigned (ou annulation)
    arrived et cancelled sont terminaux
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import ClassVar

from ..protocol import Place, RideState
from ..protocol import RideStateChanged as RideStateMessage
from .events import RideStateChangedEvent  # défini dans events.py, réexporté ici
from .rooms import RoomManager
from .store import NullStore, RideEventRecord, RideRecord, Store

logger = logging.getLogger("rafik.ride")

# --------------------------------------------------------------------------- #
# Erreurs
# --------------------------------------------------------------------------- #


class RideError(Exception):
    """Base des erreurs du cycle de vie."""


class InvalidTransition(RideError):
    """La course n'a pas le droit de passer de son état courant à l'état demandé."""

    def __init__(
        self, ride_id: str, current: RideState, target: RideState, allowed: frozenset[RideState]
    ) -> None:
        self.ride_id, self.current, self.target, self.allowed = ride_id, current, target, allowed
        autorisees = ", ".join(sorted(s.value for s in allowed)) or "aucune, état terminal"
        super().__init__(
            f"Transition interdite pour la course {ride_id} : {current.value} → {target.value} "
            f"(autorisées : {autorisees})"
        )


class UnknownRide(RideError):
    pass


class DuplicateRide(RideError):
    pass


# --------------------------------------------------------------------------- #
# Pattern State : un objet par état, qui connaît ses transitions
# --------------------------------------------------------------------------- #


class State:
    """Un état de la course. Sans donnée propre : ces objets sont partagés par toutes les courses."""

    name: ClassVar[RideState]
    allowed: ClassVar[frozenset[RideState]] = frozenset()

    def check(self, ride: Ride, target: RideState) -> None:
        if target not in self.allowed:
            raise InvalidTransition(ride.ride_id, self.name, target, self.allowed)

    def validate_entry(self, driver_id: str | None) -> None:
        """Contrôle des données exigées pour ENTRER dans cet état (avant tout changement)."""
        if driver_id is not None:
            raise RideError(f"driver_id n'a de sens que pour {RideState.DRIVER_ASSIGNED.value}")

    def on_enter(self, ride: Ride, driver_id: str | None) -> None:
        """Effet propre à l'état, exécuté juste après l'entrée."""


class Requested(State):
    name = RideState.REQUESTED
    allowed = frozenset({RideState.DRIVER_ASSIGNED, RideState.CANCELLED})


class DriverAssigned(State):
    name = RideState.DRIVER_ASSIGNED
    allowed = frozenset(
        {RideState.DRIVER_EN_ROUTE, RideState.CANCELLED, RideState.REPLACEMENT_PENDING}
    )

    def validate_entry(self, driver_id: str | None) -> None:
        if not driver_id:
            raise RideError(f"driver_id est obligatoire pour entrer dans {self.name.value}")

    def on_enter(self, ride: Ride, driver_id: str | None) -> None:
        ride.driver_id = driver_id


class DriverEnRoute(State):
    name = RideState.DRIVER_EN_ROUTE
    allowed = frozenset(
        {RideState.DRIVER_ARRIVED, RideState.CANCELLED, RideState.REPLACEMENT_PENDING}
    )


class DriverArrived(State):
    name = RideState.DRIVER_ARRIVED
    allowed = frozenset({RideState.PICKED_UP, RideState.CANCELLED, RideState.REPLACEMENT_PENDING})


class PickedUp(State):
    # Pas d'annulation : le passager est dans la voiture, la course finit par `arrived` ou une panne.
    name = RideState.PICKED_UP
    allowed = frozenset({RideState.IN_PROGRESS, RideState.REPLACEMENT_PENDING})


class InProgress(State):
    name = RideState.IN_PROGRESS
    allowed = frozenset({RideState.ARRIVED, RideState.REPLACEMENT_PENDING})


class Arrived(State):
    name = RideState.ARRIVED  # terminal


class Cancelled(State):
    name = RideState.CANCELLED  # terminal


class ReplacementPending(State):
    name = RideState.REPLACEMENT_PENDING
    allowed = frozenset({RideState.DRIVER_ASSIGNED, RideState.CANCELLED})

    def on_enter(self, ride: Ride, driver_id: str | None) -> None:
        ride.driver_id = None  # le chauffeur défaillant n'est plus affecté


_STATES: dict[RideState, State] = {
    s.name: s
    for s in (
        Requested(),
        DriverAssigned(),
        DriverEnRoute(),
        DriverArrived(),
        PickedUp(),
        InProgress(),
        Arrived(),
        Cancelled(),
        ReplacementPending(),
    )
}


def state_for(name: RideState) -> State:
    return _STATES[name]


# --------------------------------------------------------------------------- #
# Course
# --------------------------------------------------------------------------- #


@dataclass
class Ride:
    ride_id: str
    passenger_id: str
    destination: Place
    price_millimes: int  # entier : 1 TND = 1000 millimes (cf. contrat)
    planned_route: list[tuple[float, float]] = field(default_factory=list)  # (lat, lon) ; geo en tirera la géométrie
    driver_id: str | None = None
    pickup: Place | None = None  # point de prise en charge, renseigné À LA CRÉATION (None : inconnu)
    # Itinéraires alternatifs (A-12) : rouler sur l'un d'eux n'est pas un écart. Distance et durée de l'itinéraire
    # principal (None : inconnues) : elles alimentent le calcul du prix.
    alternative_routes: list[list[tuple[float, float]]] = field(default_factory=list)
    distance_km: float | None = None
    duration_min: float | None = None
    # Sérialise les transitions d'une même course (cf. RideRegistry.transition).
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False, repr=False)
    _state: State = field(default_factory=lambda: _STATES[RideState.REQUESTED], init=False, repr=False)
    # Dernier message `ride_state` émis pour cette course : rejoué à un client qui se reconnecte (A-10).
    # None tant qu'aucune transition n'a eu lieu (le `joined` porte déjà l'état de départ).
    last_change: RideStateMessage | None = field(default=None, init=False, repr=False)

    @property
    def state(self) -> RideState:
        return self._state.name

    @property
    def allowed_transitions(self) -> frozenset[RideState]:
        return self._state.allowed

    def change_state(self, target: RideState, driver_id: str | None = None) -> RideState:
        """Applique une transition (synchrone) et retourne l'état précédent.

        Tout est contrôlé AVANT de modifier quoi que ce soit : en cas d'erreur, la course est intacte.
        """
        previous = self._state
        previous.check(self, target)
        new_state = _STATES[target]
        new_state.validate_entry(driver_id)
        self._state = new_state
        new_state.on_enter(self, driver_id)
        return previous.name


# --------------------------------------------------------------------------- #
# Registre des courses
# --------------------------------------------------------------------------- #


Publisher = Callable[[RideStateChangedEvent], Awaitable[None]]

# Après ces états, plus d'alerte ni de question à rejouer à une reconnexion.
_TERMINAL_STATES = frozenset({RideState.ARRIVED, RideState.CANCELLED})


async def _publish_nowhere(event: RideStateChangedEvent) -> None:
    """Point d'accroche par défaut : personne n'écoute. `create_app` y branche `bus.publish`."""


class RideRegistry:
    """Registre des courses + effets des changements d'état.

    Les courses vivent en mémoire (c'est là que la boucle asyncio les lit). Chaque création, transition ou remise à
    zéro est AUSSI écrite dans le `Store` (écriture asynchrone, jamais bloquante) ; `restore()` les recharge au
    démarrage. Sans `Store` (défaut), le comportement est celui d'avant : tout est perdu au redémarrage."""

    def __init__(self, rooms: RoomManager, publish: Publisher | None = None, store: Store | None = None) -> None:
        self._rooms = rooms
        self._publish = publish or _publish_nowhere
        self._store: Store = store if store is not None else NullStore()
        self._rides: dict[str, Ride] = {}

    # ------------------------------------------------------------------ persistance

    @staticmethod
    def _record(ride: Ride) -> RideRecord:
        return RideRecord(
            ride_id=ride.ride_id,
            passenger_id=ride.passenger_id,
            state=ride.state.value,
            driver_id=ride.driver_id,
            destination=ride.destination.model_dump(exclude_none=True),
            pickup=None if ride.pickup is None else ride.pickup.model_dump(exclude_none=True),
            price_millimes=ride.price_millimes,
            planned_route=[[lat, lon] for lat, lon in ride.planned_route],
            alternative_routes=[[[lat, lon] for lat, lon in alt] for alt in ride.alternative_routes],
            distance_km=ride.distance_km,
            duration_min=ride.duration_min,
        )

    def _persist(self, ride: Ride, *, reason: str | None = None, event_at: datetime | None = None) -> None:
        """Écrit la course (et, si `event_at`, une ligne d'historique). Ne lève jamais : la base n'est pas critique."""
        try:
            self._store.save_ride(self._record(ride))
            if event_at is not None:
                self._store.append_ride_event(
                    RideEventRecord(ride.ride_id, ride.state.value, reason, ride.driver_id, event_at)
                )
        except Exception:  # noqa: BLE001
            logger.exception("persistance de la course en échec (ride=%s)", ride.ride_id)

    def restore(self) -> int:
        """Recharge les courses du `Store` au démarrage. Retourne le nombre de courses restaurées.

        Une course déjà présente en mémoire n'est jamais écrasée. La base injoignable ne bloque pas le démarrage :
        l'erreur est journalisée et le registre reste vide. Les salles, questions et alertes en cours ne sont pas
        restaurées (elles sont liées à des téléphones connectés) ; le `joined` d'un client qui se reconnecte
        porte l'état restauré de la course."""
        try:
            records = self._store.load_rides()
        except Exception as exc:  # noqa: BLE001
            logger.error("restauration des courses impossible (%s) : registre vide", type(exc).__name__)
            return 0
        restored = 0
        for rec in records:
            if rec.ride_id in self._rides:
                continue
            try:
                ride = Ride(
                    ride_id=rec.ride_id,
                    passenger_id=rec.passenger_id,
                    destination=Place.model_validate(rec.destination),
                    price_millimes=rec.price_millimes,
                    planned_route=[(lat, lon) for lat, lon in rec.planned_route],
                    driver_id=rec.driver_id,
                    pickup=None if rec.pickup is None else Place.model_validate(rec.pickup),
                    alternative_routes=[[(lat, lon) for lat, lon in alt] for alt in rec.alternative_routes],
                    distance_km=rec.distance_km,
                    duration_min=rec.duration_min,
                )
                ride._state = _STATES[RideState(rec.state)]  # sans `on_enter` : l'état est rétabli, pas rejoué
            except Exception:  # noqa: BLE001 — une ligne illisible n'empêche pas de restaurer les autres
                logger.exception("course illisible ignorée (ride=%s)", rec.ride_id)
                continue
            self._rides[rec.ride_id] = ride
            restored += 1
        if restored:
            logger.info("%d course(s) restaurée(s) depuis la base", restored)
        return restored

    # ------------------------------------------------------------------ registre

    def create(
        self,
        ride_id: str,
        *,
        passenger_id: str,
        destination: Place,
        price_millimes: int,
        planned_route: Iterable[tuple[float, float]] = (),
        pickup: Place | None = None,
        alternative_routes: Iterable[Iterable[tuple[float, float]]] = (),
        distance_km: float | None = None,
        duration_min: float | None = None,
    ) -> Ride:
        existing = self._rides.get(ride_id)
        # Une course TERMINÉE (arrivée, annulée) peut être remplacée par une nouvelle réservation du même identifiant
        # (course de démo à identifiant fixe : on recommande après l'arrivée). Une course active reste protégée.
        if existing is not None and existing.state not in _TERMINAL_STATES:
            raise DuplicateRide(f"La course {ride_id} existe déjà")
        ride = Ride(
            ride_id=ride_id,
            passenger_id=passenger_id,
            destination=destination,
            price_millimes=price_millimes,
            planned_route=list(planned_route),
            pickup=pickup,
            alternative_routes=[list(alt) for alt in alternative_routes],
            distance_km=distance_km,
            duration_min=duration_min,
        )
        self._rides[ride_id] = ride
        self._persist(ride)
        return ride

    def get(self, ride_id: str) -> Ride:
        try:
            return self._rides[ride_id]
        except KeyError:
            raise UnknownRide(f"Course inconnue : {ride_id}") from None

    def has(self, ride_id: str) -> bool:
        return ride_id in self._rides

    def last_change(self, ride_id: str) -> RideStateMessage | None:
        """Dernier `ride_state` de la course, pour la reprise. None si inconnue ou jamais changée."""
        ride = self._rides.get(ride_id)
        return None if ride is None else ride.last_change

    async def reset(self, ride_id: str, *, reason: str | None = None) -> Ride:
        """Remplace la course par une neuve à `requested` (mêmes données), pour rejouer une démo.

        Ce n'est PAS une transition : `requested` n'est atteignable depuis aucun état. On prévient quand même
        les abonnés du bus (`RideStateChangedEvent`) et la salle (`ride_state`) pour qu'ils repartent de zéro.
        """
        old = self.get(ride_id)
        async with old.lock:  # attend une éventuelle transition en cours sur l'ancienne course
            at = datetime.now(timezone.utc)
            previous = old.state
            fresh = Ride(
                ride_id=old.ride_id,
                passenger_id=old.passenger_id,
                destination=old.destination,
                price_millimes=old.price_millimes,
                planned_route=list(old.planned_route),
                pickup=old.pickup,
                alternative_routes=[list(alt) for alt in old.alternative_routes],
                distance_km=old.distance_km,
                duration_min=old.duration_min,
            )
            message = RideStateMessage(
                state=RideState.REQUESTED, previous_state=previous, reason=reason, ts=at
            )
            event = RideStateChangedEvent(
                ride_id=ride_id, previous=previous, new=RideState.REQUESTED, reason=reason, at=at
            )
            fresh.last_change = message
            self._rides[ride_id] = fresh
            self._persist(fresh, reason=reason, event_at=at)
            self._rooms.forget(ride_id)  # plus d'alerte, de question ni de position d'avant la remise à zéro
            logger.info("ride=%s remise à zéro (%s -> requested)", ride_id, previous.value)
            try:
                await self._publish(event)
            except Exception:  # noqa: BLE001
                logger.exception("publication de l'événement ride_state_changed en échec")
            await self._rooms.broadcast(ride_id, message)
        return fresh

    def all(self) -> list[Ride]:
        return list(self._rides.values())

    async def relocate_pickup(self, ride_id: str, place: Place, *, reason: str | None = None) -> Ride:
        """Nouveau point de prise en charge APRÈS UNE PANNE : là où le passager attend la voiture de remplacement.

        Seulement en `replacement_pending` (lève `RideError` sinon, sans rien modifier). Le chauffeur suivant
        est un nouveau chauffeur : le suivi d'approche (geo/approach.py) repart d'un moniteur neuf, qui vise ce point.
        Ajouté par B (remplacement après panne), avec l'accord de l'équipe.
        """
        ride = self.get(ride_id)
        async with ride.lock:  # pas de changement de point au milieu d'une transition
            if ride.state != RideState.REPLACEMENT_PENDING:
                raise RideError(
                    f"le point de prise en charge ne change qu'en {RideState.REPLACEMENT_PENDING.value} "
                    f"(course {ride_id} : {ride.state.value})"
                )
            ride.pickup = place.model_copy(deep=True)
            logger.info("ride=%s point de prise en charge déplacé (%s)", ride_id, reason or "sans raison")
        return ride

    # ------------------------------------------------------------------ transitions

    async def transition(
        self,
        ride_id: str,
        target: RideState,
        *,
        reason: str | None = None,
        driver_id: str | None = None,
    ) -> Ride:
        """Change l'état d'une course, puis publie l'événement et prévient toute la salle.

        Lève `InvalidTransition` (ou `RideError`) sans rien modifier ni envoyer si la demande est refusée.
        """
        ride = self.get(ride_id)
        # Contrôle + changement d'état sont synchrones donc atomiques : deux demandes simultanées ne peuvent
        # pas valider la même transition. Le verrou garantit autre chose : événements et messages `ride_state`
        # partent dans l'ordre des transitions, même si un abonné du bus est lent.
        async with ride.lock:
            at = datetime.now(timezone.utc)
            # Message construit avant le changement : une raison invalide ne laisse pas la course à moitié modifiée.
            message = RideStateMessage(
                state=target, previous_state=ride.state, reason=reason, ts=at
            )
            previous = ride.change_state(target, driver_id)
            ride.last_change = message  # synchrone avec le changement d'état : un join ne voit jamais un état périmé
            self._persist(ride, reason=reason, event_at=at)
            if target in _TERMINAL_STATES:
                self._rooms.end_of_ride(ride_id)
            event = RideStateChangedEvent(ride_id=ride_id, previous=previous, new=target, reason=reason, at=at)
            logger.info("ride=%s %s -> %s", ride_id, previous.value, target.value)

            try:
                await self._publish(event)
            except Exception:  # noqa: BLE001
                # L'état de la course fait foi : un abonné défaillant ne doit pas bloquer l'annonce.
                logger.exception("publication de l'événement ride_state_changed en échec")
            await self._rooms.broadcast(ride_id, message)
        return ride
