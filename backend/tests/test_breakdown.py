"""Panne déclarée par le chauffeur : l'agent ne se contente pas d'alerter, il résout le problème.

Branché sur les vrais services de A : superviseur de sûreté (qui juge la panne cohérente), registre des courses
(machine à états), attribution du chauffeur (label d'assistance), suivi d'approche (déclencheur du dernier mètre).

- panne cohérente (voiture à l'arrêt) : passager prévenu, nouveau chauffeur labellisé, replacement_pending ->
  driver_assigned -> driver_en_route, trajet en panne non facturé, proche informé, dernier mètre ré-armé
  sur le lieu de la panne ;
- panne incohérente (la voiture roule) : pas de remplacement, surveillance renforcée.
"""

from __future__ import annotations

import asyncio
import functools
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone

import pytest

from app.agents.breakdown import REPLACEMENT_REASON, BreakdownDesk
from app.agents.emergency import EmergencyRule
from app.agents.guardian import Guardian
from app.agents.guardian_tools import GuardianToolbox, SensoryQuestion, SupervisorMonitor
from app.agents.journal import DecisionJournal
from app.agents.llm.base import ToolCall
from app.agents.llm.fake import FakeLLM, final_text
from app.agents.orchestrator import Job, Orchestrator
from app.agents.tools import ToolContext, ToolRegistry
from app.agents.trace import TraceEmitter, role_sink
from app.core.dispatch import DEMO_DRIVERS, Driver
from app.core.events import (
    DestinationMovingAwayEvent,
    DriverApproachingEvent,
    DriverDeclaredEvent,
    Event,
    EventBus,
)
from app.core.ride import RideError, RideRegistry
from app.core.rooms import Connection, RoomManager
from app.geo.approach import ApproachTracker
from app.protocol import Place, RideState, Role, VehiclePosition
from app.safety.supervisor import SafetySupervisor

RIDE = "course-demo-1"
PICKUP = Place(lat=36.8065, lon=10.1815, label="Avenue Habib Bourguiba")
AIRPORT = Place(lat=36.851, lon=10.2272, label="Aéroport Tunis-Carthage")
BREAKDOWN_SPOT = (36.8200, 10.1950)
QUOTED = 14500
KARIM = "d1"  # chauffeur de départ (démo), en panne


def async_test(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        return asyncio.run(fn(*args, **kwargs))

    return wrapper


class Sock:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_text(self, data: str) -> None:
        self.sent.append(json.loads(data))


@dataclass
class FakeLine:
    told: list[str] = field(default_factory=list)
    vibrations: list[str] = field(default_factory=list)

    async def ask(self, course_id: str, question: SensoryQuestion, trigger: str) -> str | None:
        return None

    async def tell(self, course_id: str, text: str) -> None:
        self.told.append(text)

    async def vibrate(self, course_id: str, pattern: str) -> None:
        self.vibrations.append(pattern)


@dataclass
class FakeResponders:
    operator: list[str] = field(default_factory=list)

    async def call_driver(self, course_id: str, text: str) -> None:
        return None

    async def alert_relative(self, course_id: str, level: str, text: str) -> None:
        return None

    async def alert_operator(self, course_id: str, reason: str, position: Place | None = None) -> None:
        self.operator.append(reason)


class LastMeter:
    name = "last_meter"

    def __init__(self) -> None:
        self.jobs: list[Job] = []

    async def handle(self, job: Job) -> None:
        self.jobs.append(job)


async def never(seconds: float) -> None:
    await asyncio.Event().wait()


async def instant_waiter(events, timeout: float) -> None:
    return None


class Env:
    def __init__(self, *, fleet: tuple[Driver, ...] = DEMO_DRIVERS) -> None:
        self.bus = EventBus()
        self.rooms = RoomManager()
        self.rides = RideRegistry(self.rooms, publish=self.bus.publish)
        self.socks = {role: Sock() for role in Role}
        for role, sock in self.socks.items():
            self.rooms.join(Connection(ws=sock, ride_id=RIDE, role=role))

        trace = TraceEmitter(role_sink(self.rooms, Role.TRUSTED_CONTACT))
        self.registry = ToolRegistry(journal=DecisionJournal(), trace=trace)
        self.line, self.responders = FakeLine(), FakeResponders()
        monitor = SupervisorMonitor(facts=lambda r: self.sup.facts(r), rooms=self.rooms, runs=lambda r: self.sup.runs(r))
        self.toolbox = GuardianToolbox(monitor=monitor, line=self.line, responders=self.responders,
                                       question_timeout_s=0.05, escalation=monitor)
        self.toolbox.register(self.registry)
        self.desk = BreakdownDesk(rides=self.rides, rooms=self.rooms, fleet=fleet)
        self.desk.register(self.registry)

        async def instant(seconds: float) -> None:
            await asyncio.sleep(0)

        self.guardian = Guardian(llm=FakeLLM([], default=final_text("fin")), registry=self.registry,
                                 toolbox=self.toolbox, trace=trace, sleep=instant, max_watch_checks=2,
                                 breakdown=self.desk)
        self.sup = SafetySupervisor(self.bus, self.rooms, self.rides, advisor=self.guardian, sleep=never,
                                    waiter=instant_waiter)
        self.sup.start()
        self.last_meter = LastMeter()
        self.orchestrator = Orchestrator(workers={"guardian": self.guardian, "last_meter": self.last_meter},
                                         emergency=EmergencyRule(), on_emergency=self.guardian.on_emergency,
                                         trace=TraceEmitter(None), alarm_trace=trace)
        self.orchestrator.attach(self.bus, Event)
        self.approach = ApproachTracker(self.rides, self.bus.publish)

    async def start_trip(self) -> None:
        """Karim a pris le passager en charge ; le trajet vers l'aéroport est en cours."""
        self.rides.create(RIDE, passenger_id="p1", destination=AIRPORT, price_millimes=QUOTED, pickup=PICKUP)
        await self.rides.transition(RIDE, RideState.DRIVER_ASSIGNED, driver_id=KARIM)
        for state in (RideState.DRIVER_EN_ROUTE, RideState.DRIVER_ARRIVED, RideState.PICKED_UP, RideState.IN_PROGRESS):
            await self.rides.transition(RIDE, state)
        await self.settle()

    async def car_at(self, lat: float, lon: float, speed_mps: float) -> None:
        position = VehiclePosition(lat=lat, lon=lon, speed_mps=speed_mps, ts=datetime.now(timezone.utc))
        await self.rooms.broadcast(RIDE, position)

    async def declare_breakdown(self) -> None:
        await self.bus.publish(DriverDeclaredEvent(ride_id=RIDE, kind="breakdown", details="moteur"))
        await self.settle()

    async def settle(self) -> None:
        for _ in range(5):
            for _ in range(30):
                await asyncio.sleep(0)
            await self.bus.drain()
            await self.orchestrator.drain()
            await self.guardian.drain()

    def states_seen_by(self, role: Role) -> list[str]:
        return [m["state"] for m in self.socks[role].sent if m["type"] == "ride_state"]

    def guardian_traces(self, action: str) -> list[str]:
        traces = [m for m in self.socks[Role.TRUSTED_CONTACT].sent if m["type"] == "agent_trace"]
        return [t.get("result") or "" for t in traces if t["agent"] == "guardian" and t["action"] == action]

    async def close(self) -> None:
        await self.guardian.aclose()
        await self.sup.shutdown()


# --------------------------------------------------------------------------- #
# Les deux tests demandés
# --------------------------------------------------------------------------- #


@async_test
async def test_a_coherent_breakdown_leads_to_a_replacement() -> None:
    env = Env()
    await env.start_trip()
    await env.car_at(*BREAKDOWN_SPOT, speed_mps=0.0)

    await env.declare_breakdown()

    ride = env.rides.get(RIDE)
    # replacement_pending -> driver_assigned -> driver_en_route, vu par toute la salle
    assert env.states_seen_by(Role.PASSENGER)[-3:] == ["replacement_pending", "driver_assigned", "driver_en_route"]
    assert ride.state == RideState.DRIVER_EN_ROUTE
    # nouveau chauffeur : labellisé, et pas celui qui est en panne
    new_driver = next(d for d in DEMO_DRIVERS if d.id == ride.driver_id)
    assert new_driver.assistance_label and new_driver.id != KARIM
    # passager prévenu, à voix haute
    assert env.line.told[0] == "Karim signale une panne, je vous commande une autre voiture."
    assert new_driver.name.removesuffix(" (démo)") in env.line.told[1]
    assert "Le trajet avec Karim ne vous sera pas facturé." in env.line.told[1]
    # trajet en panne non facturé ; jamais plus que le prix annoncé
    fare = env.desk.fare(RIDE)
    assert fare.broken_leg_millimes == 0 and 0 < fare.charged_millimes <= QUOTED
    # proche : message factuel et rassurant, niveau info, avec la position
    [alert] = [m for m in env.socks[Role.TRUSTED_CONTACT].sent if m["type"] == "trusted_alert"]
    assert alert["level"] == "info"
    assert new_driver.plate in alert["text"] and "prévenu" in alert["text"]
    assert alert["position"]["lat"] == BREAKDOWN_SPOT[0]
    # la trace montre que l'agent a résolu le problème seul
    assert env.guardian_traces("resolved")
    await env.close()


@async_test
async def test_an_incoherent_breakdown_does_not_trigger_a_replacement() -> None:
    env = Env()
    await env.start_trip()
    await env.car_at(*BREAKDOWN_SPOT, speed_mps=12.0)  # 43 km/h

    await env.declare_breakdown()

    ride = env.rides.get(RIDE)
    assert ride.state == RideState.IN_PROGRESS and ride.driver_id == KARIM
    assert "replacement_pending" not in env.states_seen_by(Role.PASSENGER)
    assert env.line.told == []
    [why] = env.guardian_traces("breakdown_incoherent")
    assert "43 km/h" in why and "pas de remplacement" in why
    assert any("surveillance renforcée" in t for t in env.guardian_traces("watch"))
    await env.close()


# --------------------------------------------------------------------------- #
# Compléments
# --------------------------------------------------------------------------- #


@async_test
async def test_the_last_meter_is_rearmed_for_the_new_car_at_the_breakdown_spot() -> None:
    env = Env()
    await env.start_trip()
    await env.car_at(*BREAKDOWN_SPOT, speed_mps=0.0)
    await env.declare_breakdown()

    assert env.rides.get(RIDE).pickup == Place(lat=BREAKDOWN_SPOT[0], lon=BREAKDOWN_SPOT[1])
    await env.approach.ingest(RIDE, BREAKDOWN_SPOT[0] + 0.0002, BREAKDOWN_SPOT[1])  # ≈ 22 m
    await env.settle()

    [job] = env.last_meter.jobs
    assert isinstance(job.payload, DriverApproachingEvent)
    await env.close()


@async_test
async def test_without_a_labelled_driver_the_agent_hands_over_and_never_cancels() -> None:
    env = Env(fleet=tuple(d for d in DEMO_DRIVERS if not d.assistance_label))
    await env.start_trip()
    await env.car_at(*BREAKDOWN_SPOT, speed_mps=0.0)

    await env.declare_breakdown()

    assert env.rides.get(RIDE).state == RideState.REPLACEMENT_PENDING
    assert env.line.told[-1].startswith("Aucun chauffeur formé")
    assert len(env.responders.operator) == 1 and "remplaçant" in env.responders.operator[0]
    await env.close()


@async_test
async def test_a_breakdown_before_pickup_keeps_the_original_pickup_and_the_full_price() -> None:
    env = Env()
    env.rides.create(RIDE, passenger_id="p1", destination=AIRPORT, price_millimes=QUOTED, pickup=PICKUP)
    await env.rides.transition(RIDE, RideState.DRIVER_ASSIGNED, driver_id=KARIM)
    await env.rides.transition(RIDE, RideState.DRIVER_EN_ROUTE)
    await env.settle()
    await env.car_at(*BREAKDOWN_SPOT, speed_mps=0.0)  # Karim tombe en panne en venant chercher le passager

    await env.declare_breakdown()

    assert env.rides.get(RIDE).state == RideState.DRIVER_EN_ROUTE
    assert env.rides.get(RIDE).pickup == PICKUP  # le passager attend toujours au point de départ
    assert env.desk.fare(RIDE).charged_millimes == QUOTED  # aucun trajet n'a encore été fait
    await env.close()


@async_test
async def test_the_llm_cannot_order_a_replacement_by_itself() -> None:
    env = Env()
    await env.start_trip()

    outcome = await env.guardian._execute(  # chemin exact d'un appel d'outil proposé par le LLM
        ToolContext(course_id=RIDE, agent="guardian"), ToolCall(id="x", name="replace_driver", arguments={}), "test"
    )

    assert outcome.status == "blocked"
    assert env.rides.get(RIDE).driver_id == KARIM
    await env.close()


@async_test
async def test_relocating_the_pickup_is_refused_outside_replacement() -> None:
    env = Env()
    await env.start_trip()

    with pytest.raises(RideError):
        await env.rides.relocate_pickup(RIDE, Place(lat=BREAKDOWN_SPOT[0], lon=BREAKDOWN_SPOT[1]))

    assert env.rides.get(RIDE).pickup == PICKUP
    await env.close()


# --------------------------------------------------------------------------- #
# Défauts trouvés en relecture
# --------------------------------------------------------------------------- #


@async_test
async def test_an_unknown_broken_driver_is_never_sent_back_to_the_passenger() -> None:
    env = Env()
    await env.start_trip()
    env.desk.forget(RIDE)  # le gardien n'a pas vu l'affectation de Karim (démarré trop tard)
    await env.car_at(*BREAKDOWN_SPOT, speed_mps=0.0)

    await env.declare_breakdown()

    ride = env.rides.get(RIDE)
    assert ride.state == RideState.REPLACEMENT_PENDING and ride.driver_id is None
    assert len(env.responders.operator) == 1
    await env.close()


@async_test
async def test_a_half_done_replacement_is_announced_as_done_not_as_impossible(monkeypatch) -> None:
    env = Env()
    await env.start_trip()
    await env.car_at(*BREAKDOWN_SPOT, speed_mps=0.0)
    real = env.rides.transition

    async def en_route_fails(ride_id, target, **kwargs):
        if target == RideState.DRIVER_EN_ROUTE and kwargs.get("reason") == REPLACEMENT_REASON:
            raise ConnectionError("panne au pire moment")
        return await real(ride_id, target, **kwargs)

    monkeypatch.setattr(env.rides, "transition", en_route_fails)
    await env.declare_breakdown()

    assert env.rides.get(RIDE).state == RideState.DRIVER_ASSIGNED
    assert "ne vous sera pas facturé" in env.line.told[1]
    assert not any(t.startswith("Aucun chauffeur") for t in env.line.told)
    assert env.responders.operator == []
    await env.close()


@async_test
async def test_the_new_car_driving_off_does_not_make_the_old_breakdown_incoherent() -> None:
    env = Env()
    await env.start_trip()
    await env.car_at(*BREAKDOWN_SPOT, speed_mps=0.0)
    declaration = DriverDeclaredEvent(ride_id=RIDE, kind="breakdown", details="moteur")
    await env.bus.publish(declaration)
    await env.settle()
    await env.car_at(36.83, 10.20, speed_mps=14.0)  # la nouvelle voiture roule vers le passager

    await env.guardian.handle(Job(RIDE, "driver_declared", declaration))  # vérification tardive

    assert env.guardian_traces("breakdown_incoherent") == []
    await env.close()


@async_test
async def test_during_an_alert_the_passenger_feels_the_replacement_instead_of_hearing_it() -> None:
    env = Env()
    await env.start_trip()
    await env.bus.publish(DestinationMovingAwayEvent(ride_id=RIDE, lat=BREAKDOWN_SPOT[0], lon=BREAKDOWN_SPOT[1],
                                                     distance_to_destination_m=6400.0, delta_m=900.0,
                                                     consecutive_positions=4))
    await env.settle()  # niveau alert : rien à voix haute
    await env.car_at(*BREAKDOWN_SPOT, speed_mps=0.0)

    await env.declare_breakdown()

    assert env.rides.get(RIDE).state == RideState.DRIVER_EN_ROUTE  # le remplacement a bien lieu
    assert env.line.told == [] and "help_coming" in env.line.vibrations  # jamais de silence
    await env.close()
