"""Tests de la machine à états de la course (A-03).

Lancer depuis backend/ :  python -m pytest
"""

from __future__ import annotations

import asyncio

import pytest
from pydantic import ValidationError

from app.core.ride import (
    DuplicateRide,
    InvalidTransition,
    RideError,
    RideRegistry,
    RideStateChangedEvent,
    UnknownRide,
    state_for,
)
from app.core.rooms import Connection, RoomManager
from app.protocol import Place, Role, RideState, parse_server_message

S = RideState

# Le parcours normal, état par état.
NORMAL_PATH = [
    S.DRIVER_ASSIGNED,
    S.DRIVER_EN_ROUTE,
    S.DRIVER_ARRIVED,
    S.PICKED_UP,
    S.IN_PROGRESS,
    S.ARRIVED,
]


class FakeSocket:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send_text(self, data: str) -> None:
        self.sent.append(data)


class Setup:
    """Une course r1 avec ses trois téléphones, et la liste des événements publiés."""

    def __init__(self, publish=None) -> None:
        self.events: list[RideStateChangedEvent] = []
        self.rooms = RoomManager()
        self.sockets = {role: FakeSocket() for role in Role}
        for role, sock in self.sockets.items():
            self.rooms.join(Connection(ws=sock, ride_id="r1", role=role))
        self.registry = RideRegistry(self.rooms, publish or self._collect)
        self.ride = self.registry.create(
            "r1",
            passenger_id="u-passager",
            destination=Place(lat=36.851, lon=10.2272, label="Aéroport Tunis-Carthage"),
            price_millimes=14500,
            planned_route=[(36.8065, 10.1815), (36.851, 10.2272)],
        )

    async def _collect(self, event: RideStateChangedEvent) -> None:
        self.events.append(event)

    async def go(self, target: RideState, **kw) -> None:
        if target == S.DRIVER_ASSIGNED:
            kw.setdefault("driver_id", "d1")
        await self.registry.transition("r1", target, **kw)

    async def reach(self, target: RideState) -> None:
        """Amène la course dans l'état `target` par un chemin légal."""
        if target == S.REQUESTED:
            return
        if target == S.CANCELLED:
            return await self.go(S.CANCELLED)
        walk = NORMAL_PATH[: NORMAL_PATH.index(S.IN_PROGRESS) + 1] if target == S.REPLACEMENT_PENDING else NORMAL_PATH
        for step in walk:
            await self.go(step)
            if step == target:
                return
        if target == S.REPLACEMENT_PENDING:
            await self.go(S.REPLACEMENT_PENDING, reason="driver_breakdown")

    def messages(self, role: Role) -> list[dict]:
        return [parse_server_message(t).model_dump(mode="json") for t in self.sockets[role].sent]


# --------------------------------------------------------------------------- #
# Parcours normal
# --------------------------------------------------------------------------- #


def test_full_normal_path():
    async def scenario():
        s = Setup()
        assert s.ride.state == S.REQUESTED
        for step in NORMAL_PATH:
            await s.go(step)
            assert s.ride.state == step
        return s

    s = asyncio.run(scenario())

    assert s.ride.state == S.ARRIVED and s.ride.driver_id == "d1"
    # un événement ride_state_changed par transition, dans l'ordre
    assert [(e.previous, e.new) for e in s.events] == list(zip([S.REQUESTED] + NORMAL_PATH, NORMAL_PATH))
    assert {e.type for e in s.events} == {"ride_state_changed"}
    # toute la salle (passager, chauffeur, proche) a reçu les 6 messages ride_state, dans l'ordre
    for role in Role:
        msgs = s.messages(role)
        assert [m["type"] for m in msgs] == ["ride_state"] * 6
        assert [m["state"] for m in msgs] == [st.value for st in NORMAL_PATH]
        assert msgs[0]["previous_state"] == "requested"


def test_terminal_states_allow_nothing():
    assert state_for(S.ARRIVED).allowed == frozenset()
    assert state_for(S.CANCELLED).allowed == frozenset()


# --------------------------------------------------------------------------- #
# Transitions interdites
# --------------------------------------------------------------------------- #

FORBIDDEN = [
    (S.REQUESTED, S.ARRIVED),  # le cas cité dans le brief
    (S.REQUESTED, S.IN_PROGRESS),
    (S.REQUESTED, S.REQUESTED),  # même état : pas de faux changement
    (S.DRIVER_ARRIVED, S.IN_PROGRESS),  # on saute la prise en charge
    (S.PICKED_UP, S.CANCELLED),  # le passager est dans la voiture
    (S.IN_PROGRESS, S.CANCELLED),
    (S.REPLACEMENT_PENDING, S.IN_PROGRESS),  # il faut d'abord un nouveau chauffeur
    (S.ARRIVED, S.DRIVER_ASSIGNED),  # états terminaux
    (S.ARRIVED, S.REPLACEMENT_PENDING),
    (S.CANCELLED, S.REQUESTED),
    (S.CANCELLED, S.DRIVER_ASSIGNED),
]


@pytest.mark.parametrize("current, target", FORBIDDEN)
def test_forbidden_transition_is_refused_and_changes_nothing(current, target):
    async def scenario():
        s = Setup()
        await s.reach(current)
        assert s.ride.state == current
        events_before = len(s.events)
        sent_before = {r: len(sock.sent) for r, sock in s.sockets.items()}
        driver_before = s.ride.driver_id

        with pytest.raises(InvalidTransition) as err:
            await s.go(target, driver_id="d2") if target == S.DRIVER_ASSIGNED else await s.go(target)

        # rien n'a bougé : ni l'état, ni le chauffeur, ni événement, ni message
        assert s.ride.state == current
        assert s.ride.driver_id == driver_before
        assert len(s.events) == events_before
        assert {r: len(sock.sent) for r, sock in s.sockets.items()} == sent_before
        return err.value

    error = asyncio.run(scenario())
    # le message d'erreur est clair : course, état courant, état demandé, transitions autorisées
    text = str(error)
    assert "r1" in text and current.value in text and target.value in text and "→" in text
    assert error.current == current and error.target == target


def test_error_message_lists_allowed_transitions():
    async def scenario():
        s = Setup()
        with pytest.raises(InvalidTransition) as err:
            await s.go(S.ARRIVED)
        return str(err.value)

    assert asyncio.run(scenario()) == (
        "Transition interdite pour la course r1 : requested → arrived (autorisées : cancelled, driver_assigned)"
    )


def test_transition_table_is_the_agreed_one():
    """Verrou : toute modification des règles doit être volontaire (et sera visible dans ce test)."""
    expected = {
        S.REQUESTED: {S.DRIVER_ASSIGNED, S.CANCELLED},
        S.DRIVER_ASSIGNED: {S.DRIVER_EN_ROUTE, S.CANCELLED, S.REPLACEMENT_PENDING},
        S.DRIVER_EN_ROUTE: {S.DRIVER_ARRIVED, S.CANCELLED, S.REPLACEMENT_PENDING},
        S.DRIVER_ARRIVED: {S.PICKED_UP, S.CANCELLED, S.REPLACEMENT_PENDING},
        S.PICKED_UP: {S.IN_PROGRESS, S.REPLACEMENT_PENDING},
        S.IN_PROGRESS: {S.ARRIVED, S.REPLACEMENT_PENDING},
        S.REPLACEMENT_PENDING: {S.DRIVER_ASSIGNED, S.CANCELLED},
        S.ARRIVED: set(),
        S.CANCELLED: set(),
    }
    assert set(expected) == set(RideState)  # chaque état du contrat a son objet State
    for state, targets in expected.items():
        assert state_for(state).allowed == targets, state


# --------------------------------------------------------------------------- #
# Annulation, panne, données
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("current", [S.REQUESTED, S.DRIVER_ASSIGNED, S.DRIVER_EN_ROUTE, S.DRIVER_ARRIVED])
def test_cancel_allowed_before_pickup(current):
    async def scenario():
        s = Setup()
        await s.reach(current)
        await s.go(S.CANCELLED, reason="passenger_cancelled")
        return s

    s = asyncio.run(scenario())
    assert s.ride.state == S.CANCELLED
    assert s.events[-1].reason == "passenger_cancelled"
    assert s.messages(Role.TRUSTED_CONTACT)[-1]["reason"] == "passenger_cancelled"


def test_breakdown_then_replacement_driver_completes_the_ride():
    async def scenario():
        s = Setup()
        await s.reach(S.IN_PROGRESS)
        assert s.ride.driver_id == "d1"

        await s.go(S.REPLACEMENT_PENDING, reason="driver_breakdown")
        assert s.ride.state == S.REPLACEMENT_PENDING
        assert s.ride.driver_id is None  # le chauffeur défaillant est retiré

        await s.go(S.DRIVER_ASSIGNED, driver_id="d2")
        assert s.ride.driver_id == "d2"
        for step in NORMAL_PATH[1:]:  # driver_en_route … arrived
            await s.go(step)
        return s

    s = asyncio.run(scenario())
    assert s.ride.state == S.ARRIVED and s.ride.driver_id == "d2"
    assert (S.IN_PROGRESS, S.REPLACEMENT_PENDING) in [(e.previous, e.new) for e in s.events]


def test_driver_id_rules():
    async def scenario():
        s = Setup()
        with pytest.raises(RideError):  # driver_assigned sans chauffeur
            await s.registry.transition("r1", S.DRIVER_ASSIGNED)
        assert s.ride.state == S.REQUESTED and s.events == []

        await s.go(S.DRIVER_ASSIGNED)
        with pytest.raises(RideError):  # un chauffeur n'a de sens que pour driver_assigned
            await s.registry.transition("r1", S.DRIVER_EN_ROUTE, driver_id="d9")
        assert s.ride.state == S.DRIVER_ASSIGNED and s.ride.driver_id == "d1"

    asyncio.run(scenario())


def test_invalid_reason_changes_nothing():
    async def scenario():
        s = Setup()
        with pytest.raises(ValidationError):
            await s.go(S.DRIVER_ASSIGNED, reason="x" * 300)  # le contrat limite `reason` à 200
        assert s.ride.state == S.REQUESTED and s.ride.driver_id is None and s.events == []

    asyncio.run(scenario())


# --------------------------------------------------------------------------- #
# Concurrence et robustesse
# --------------------------------------------------------------------------- #


def test_two_simultaneous_transitions_only_one_wins():
    async def scenario():
        s = Setup()
        results = await asyncio.gather(
            s.registry.transition("r1", S.DRIVER_ASSIGNED, driver_id="d1"),
            s.registry.transition("r1", S.DRIVER_ASSIGNED, driver_id="d2"),
            return_exceptions=True,
        )
        return s, results

    s, results = asyncio.run(scenario())
    assert sum(isinstance(r, InvalidTransition) for r in results) == 1
    assert len(s.events) == 1 and len(s.messages(Role.PASSENGER)) == 1
    assert s.ride.driver_id == "d1"  # le premier arrivé gagne, le second est refusé


def test_slow_subscriber_does_not_reorder_events_and_messages():
    """Sans le verrou par course, la 2e transition passerait devant la 1re pendant que le bus est lent."""

    async def scenario():
        order: list[RideState] = []

        async def slow_first_publish(event):
            if event.new == S.DRIVER_ASSIGNED:
                await asyncio.sleep(0.05)  # abonné lent sur la première transition seulement
            order.append(event.new)

        s = Setup(publish=slow_first_publish)
        await asyncio.gather(
            s.registry.transition("r1", S.DRIVER_ASSIGNED, driver_id="d1"),
            s.registry.transition("r1", S.DRIVER_EN_ROUTE),
        )
        return s, order

    s, order = asyncio.run(scenario())
    assert order == [S.DRIVER_ASSIGNED, S.DRIVER_EN_ROUTE]
    assert [m["state"] for m in s.messages(Role.PASSENGER)] == ["driver_assigned", "driver_en_route"]


def test_failing_subscriber_does_not_block_transition_or_message():
    async def broken_bus(event):
        raise RuntimeError("bus en panne")

    async def scenario():
        s = Setup(publish=broken_bus)
        await s.go(S.DRIVER_ASSIGNED)
        return s

    s = asyncio.run(scenario())
    assert s.ride.state == S.DRIVER_ASSIGNED
    assert s.messages(Role.TRUSTED_CONTACT)[0]["state"] == "driver_assigned"


# --------------------------------------------------------------------------- #
# Registre
# --------------------------------------------------------------------------- #


def test_registry_keeps_ride_data():
    s = Setup()
    ride = s.registry.get("r1")
    assert ride is s.ride
    assert ride.passenger_id == "u-passager" and ride.driver_id is None
    assert ride.destination.label == "Aéroport Tunis-Carthage"
    assert ride.price_millimes == 14500
    assert ride.planned_route == [(36.8065, 10.1815), (36.851, 10.2272)]
    assert s.registry.all() == [ride]


def test_registry_unknown_and_duplicate_rides():
    s = Setup()
    with pytest.raises(UnknownRide):
        s.registry.get("inconnue")
    with pytest.raises(UnknownRide):
        asyncio.run(s.registry.transition("inconnue", S.DRIVER_ASSIGNED, driver_id="d1"))
    with pytest.raises(DuplicateRide):
        s.registry.create(
            "r1", passenger_id="x", destination=Place(lat=0, lon=0), price_millimes=0
        )


# --------------------------------------------------------------------------- #
# Remise à zéro (démo, A-07)
# --------------------------------------------------------------------------- #


def test_reset_gives_a_fresh_requested_ride_and_tells_everyone():
    async def scenario():
        s = Setup()
        await s.reach(S.IN_PROGRESS)
        s.events.clear()
        old = s.ride
        fresh = await s.registry.reset("r1", reason="demo_reset")
        return s, old, fresh

    s, old, fresh = asyncio.run(scenario())
    assert fresh is not old and s.registry.get("r1") is fresh
    assert fresh.state == S.REQUESTED and fresh.driver_id is None  # le chauffeur n'est pas conservé
    # mêmes données de course
    assert (fresh.passenger_id, fresh.destination, fresh.price_millimes) == (old.passenger_id, old.destination, old.price_millimes)
    assert fresh.planned_route == old.planned_route and fresh.planned_route is not old.planned_route
    # bus : un événement, avec la raison
    assert [(e.previous, e.new, e.reason) for e in s.events] == [(S.IN_PROGRESS, S.REQUESTED, "demo_reset")]
    # salle : tout le monde reçoit le ride_state
    for role in Role:
        last = s.messages(role)[-1]
        assert (last["state"], last["previous_state"], last["reason"]) == ("requested", "in_progress", "demo_reset")


def test_a_reset_ride_can_run_the_whole_path_again():
    async def scenario():
        s = Setup()
        await s.reach(S.ARRIVED)  # état terminal
        await s.registry.reset("r1")
        await s.reach(S.ARRIVED)
        return s

    assert asyncio.run(scenario()).ride is not None


def test_reset_of_an_unknown_ride_is_refused_and_has_works():
    async def scenario():
        s = Setup()
        assert s.registry.has("r1") and not s.registry.has("nope")
        with pytest.raises(UnknownRide):
            await s.registry.reset("nope")

    asyncio.run(scenario())


def test_failing_subscriber_does_not_prevent_the_reset_announcement():
    async def scenario():
        async def broken(event):
            raise RuntimeError("abonné cassé")

        s = Setup(publish=broken)
        await s.registry.reset("r1")
        return s

    s = asyncio.run(scenario())
    assert s.messages(Role.PASSENGER)[-1]["state"] == "requested"
