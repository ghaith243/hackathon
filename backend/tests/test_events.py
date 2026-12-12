"""Tests du bus d'événements (A-04).

Lancer depuis backend/ :  python -m pytest
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging

import pytest

from app.core.events import (
    ALL_EVENT_TYPES,
    DestinationMovingAwayEvent,
    DistressReceivedEvent,
    DriverApproachingEvent,
    DriverDeclaredEvent,
    Event,
    EventBus,
    PassengerAnsweredEvent,
    ProlongedStopEvent,
    RideStateChangedEvent,
    RouteDeviationEvent,
    ShockSuspectedEvent,
)
from app.core.ride import RideRegistry
from app.core.rooms import Connection, RoomManager
from app.main import create_app
from app.protocol import Place, Role, RideState, parse_server_message


def deviation(ride_id: str = "r1") -> RouteDeviationEvent:
    return RouteDeviationEvent(ride_id=ride_id, lat=36.8, lon=10.18, distance_m=250.0)


def shock(ride_id: str = "r1") -> ShockSuspectedEvent:
    return ShockSuspectedEvent(ride_id=ride_id, magnitude_g=4.7)


# --------------------------------------------------------------------------- #
# Le bus
# --------------------------------------------------------------------------- #


def test_two_subscribers_receive_the_same_event():
    async def scenario():
        bus, got_a, got_b = EventBus(), [], []

        async def a(e):
            got_a.append(e)

        async def b(e):
            got_b.append(e)

        bus.subscribe(RouteDeviationEvent, a)
        bus.subscribe(RouteDeviationEvent, b)
        event = deviation()
        await bus.publish(event)
        await bus.drain()
        return event, got_a, got_b

    event, got_a, got_b = asyncio.run(scenario())
    assert got_a == [event] and got_b == [event]
    assert got_a[0] is got_b[0]  # le même objet (immuable), pas une copie


def test_crashing_subscriber_does_not_block_the_other_and_is_logged(caplog):
    async def scenario():
        bus, received = EventBus(), []

        async def crashes(e):
            raise RuntimeError("abonné cassé")

        async def healthy(e):
            received.append(e)

        bus.subscribe(RouteDeviationEvent, crashes)  # abonné AVANT : le plus risqué pour l'autre
        bus.subscribe(RouteDeviationEvent, healthy)
        await bus.publish(deviation("r7"))  # ne lève pas non plus côté émetteur
        await bus.drain()
        return received

    with caplog.at_level(logging.ERROR, logger="rafik.events"):
        received = asyncio.run(scenario())

    assert len(received) == 1
    assert len(caplog.records) == 1
    log = caplog.records[0].getMessage()
    assert "crashes" in log and "route_deviation" in log and "r7" in log
    assert "250" not in log  # le contenu de l'événement n'est pas journalisé
    assert caplog.records[0].exc_info is not None  # la trace de l'exception est conservée


def test_subscribers_only_get_the_types_they_asked_for():
    async def scenario():
        bus, only_dev, everything = EventBus(), [], []

        async def on_dev(e):
            only_dev.append(e)

        async def on_all(e):
            everything.append(e)

        bus.subscribe(RouteDeviationEvent, on_dev)
        bus.subscribe(Event, on_all)  # la classe de base = tous les événements (journal, trace)
        d, s = deviation(), shock()
        await bus.publish(d)
        await bus.publish(s)
        await bus.drain()
        return d, s, only_dev, everything

    d, s, only_dev, everything = asyncio.run(scenario())
    assert only_dev == [d]
    assert everything == [d, s]


def test_unsubscribe_stops_delivery():
    async def scenario():
        bus, got = EventBus(), []

        async def cb(e):
            got.append(e)

        unsubscribe = bus.subscribe(RouteDeviationEvent, cb)
        await bus.publish(deviation())
        await bus.drain()
        unsubscribe()
        unsubscribe()  # idempotent
        await bus.publish(deviation())
        await bus.drain()
        return got

    assert len(asyncio.run(scenario())) == 1


def test_slow_subscriber_blocks_neither_publish_nor_the_others():
    async def scenario():
        bus, release, done = EventBus(), asyncio.Event(), []

        async def slow(e):  # ex. un agent qui attend la réponse d'un LLM
            await release.wait()
            done.append("slow")

        async def fast(e):
            done.append("fast")

        bus.subscribe(RouteDeviationEvent, slow)
        bus.subscribe(RouteDeviationEvent, fast)

        await asyncio.wait_for(bus.publish(deviation()), timeout=1)  # rend la main sans attendre `slow`
        for _ in range(3):
            await asyncio.sleep(0)
        during = list(done)
        release.set()
        await bus.drain()
        return during, done

    during, after = asyncio.run(scenario())
    assert during == ["fast"]  # `fast` a fini pendant que `slow` attendait encore
    assert after == ["fast", "slow"]


def test_publish_without_subscriber_is_a_noop():
    asyncio.run(EventBus().publish(deviation()))


def test_subscribe_rejects_sync_callback_and_non_event_class():
    bus = EventBus()
    with pytest.raises(TypeError):
        bus.subscribe(RouteDeviationEvent, lambda e: None)  # type: ignore[arg-type]  # pas async
    with pytest.raises(TypeError):

        async def cb(e): ...

        bus.subscribe("route_deviation", cb)  # type: ignore[arg-type]  # une classe, pas une chaîne


# --------------------------------------------------------------------------- #
# Les événements
# --------------------------------------------------------------------------- #


def test_the_nine_events_exist_with_the_agreed_names_and_are_immutable():
    assert sorted(t.type for t in ALL_EVENT_TYPES) == sorted(
        [
            "ride_state_changed",
            "route_deviation",
            "destination_moving_away",
            "prolonged_stop",
            "shock_suspected",
            "driver_declared",
            "passenger_answered",
            "distress_received",
            "driver_approaching",
        ]
    )
    samples = [
        RideStateChangedEvent(ride_id="r1", previous=RideState.REQUESTED, new=RideState.DRIVER_ASSIGNED),
        deviation(),
        DestinationMovingAwayEvent(ride_id="r1", lat=1, lon=1, distance_to_destination_m=900, delta_m=50),
        ProlongedStopEvent(ride_id="r1", lat=1, lon=1, stopped_for_s=130),
        shock(),
        DriverDeclaredEvent(ride_id="r1", kind="breakdown"),
        PassengerAnsweredEvent(ride_id="r1", question_id="q-1", choice_id="ok"),
        DistressReceivedEvent(ride_id="r1"),
        DriverApproachingEvent(ride_id="r1", lat=1, lon=1, distance_m=42.0),
    ]
    assert {type(e) for e in samples} == set(ALL_EVENT_TYPES)
    for event in samples:
        assert event.at.tzinfo is not None  # horodatage UTC rempli automatiquement
        with pytest.raises(dataclasses.FrozenInstanceError):
            event.ride_id = "autre"  # type: ignore[misc]


# --------------------------------------------------------------------------- #
# Branchement d'A-03 : chaque changement d'état publie ride_state_changed
# --------------------------------------------------------------------------- #


class FakeSocket:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send_text(self, data: str) -> None:
        self.sent.append(data)


def make_ride(registry: RideRegistry) -> None:
    registry.create(
        "r1", passenger_id="u-passager", destination=Place(lat=36.85, lon=10.22), price_millimes=14500
    )


def test_state_change_publishes_ride_state_changed_on_the_bus():
    async def scenario():
        bus, rooms, received = EventBus(), RoomManager(), []
        sock = FakeSocket()
        rooms.join(Connection(ws=sock, ride_id="r1", role=Role.TRUSTED_CONTACT))

        async def crashes(e):
            raise RuntimeError("abonné cassé")

        async def orchestrator(e):
            received.append(e)

        bus.subscribe(RideStateChangedEvent, crashes)
        bus.subscribe(RideStateChangedEvent, orchestrator)

        registry = RideRegistry(rooms, publish=bus.publish)
        make_ride(registry)
        await registry.transition("r1", RideState.DRIVER_ASSIGNED, driver_id="d1")
        await registry.transition("r1", RideState.DRIVER_EN_ROUTE)
        await bus.drain()
        return received, sock

    received, sock = asyncio.run(scenario())
    assert [(e.previous, e.new) for e in received] == [
        (RideState.REQUESTED, RideState.DRIVER_ASSIGNED),
        (RideState.DRIVER_ASSIGNED, RideState.DRIVER_EN_ROUTE),
    ]
    assert all(e.ride_id == "r1" for e in received)
    # l'abonné qui plante n'a pas empêché le message ride_state d'arriver à la salle
    assert [parse_server_message(t).state for t in sock.sent] == [
        RideState.DRIVER_ASSIGNED,
        RideState.DRIVER_EN_ROUTE,
    ]


def test_refused_transition_publishes_nothing():
    async def scenario():
        bus, received = EventBus(), []

        async def cb(e):
            received.append(e)

        bus.subscribe(Event, cb)
        registry = RideRegistry(RoomManager(), publish=bus.publish)
        make_ride(registry)
        with pytest.raises(Exception):
            await registry.transition("r1", RideState.ARRIVED)  # requested -> arrived : interdit
        await bus.drain()
        return received

    assert asyncio.run(scenario()) == []


def test_application_shares_one_bus_with_its_ride_registry():
    app = create_app()
    assert isinstance(app.state.bus, EventBus)

    async def scenario():
        received = []

        async def orchestrator(e):
            received.append(e)

        app.state.bus.subscribe(RideStateChangedEvent, orchestrator)  # on s'abonne au bus de l'application
        make_ride(app.state.rides)
        await app.state.rides.transition("r1", RideState.DRIVER_ASSIGNED, driver_id="d1")
        await app.state.bus.drain()
        return received

    received = asyncio.run(scenario())
    assert len(received) == 1 and received[0].new == RideState.DRIVER_ASSIGNED


def test_each_application_has_its_own_bus():
    assert create_app().state.bus is not create_app().state.bus  # pas d'état partagé entre tests
    shared = EventBus()
    assert create_app(bus=shared).state.bus is shared


def test_drain_does_not_spin_when_a_finished_task_has_not_been_cleaned_up_yet():
    """Régression : `gather` d'une tâche déjà terminée ne rend pas la main à la boucle.

    Juste après `sleep(0)`, le callback s'est terminé mais son nettoyage (retrait de `_tasks`) attend encore son
    tour : l'ancien `drain` tournait alors à vide pour toujours. Exécuté dans un sous-processus avec un délai
    pour qu'un retour du bogue fasse ÉCHOUER le test (le sous-processus est tué) au lieu de bloquer pytest.
    """
    import subprocess
    import sys

    code = """
import asyncio
from app.core.events import EventBus, RouteDeviationEvent

async def main():
    bus = EventBus()
    async def quick(event):
        return None
    bus.subscribe(RouteDeviationEvent, quick)
    for _ in range(50):
        await bus.publish(RouteDeviationEvent(ride_id="r1", lat=36.8, lon=10.18, distance_m=250.0))
        await asyncio.sleep(0)  # tâche terminée, nettoyage encore en file
        await bus.drain()
    assert not bus._tasks
    print("OK")

asyncio.run(main())
"""
    try:
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=15)
    except subprocess.TimeoutExpired:
        pytest.fail("drain() ne rend pas la main : boucle à vide")
    assert result.returncode == 0 and "OK" in result.stdout, result.stderr
