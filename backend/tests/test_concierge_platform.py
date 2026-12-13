"""Concierge branché sur la plateforme de A (`PlatformBooking` -> `SimulatorPlatform`, A-13).

Le « oui » du passager crée une VRAIE course dans le registre de A (état driver_assigned, chauffeur annoncé). Un refus
ne crée rien. Le prix enregistré par la plateforme est comparé au prix annoncé : un écart est signalé.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

from app.agents.concierge_tools import Candidate, ProposalMessage, QuestionMessage, StaticPlaces, Understanding
from app.agents.journal import DecisionJournal
from app.agents.orchestrator import Job
from app.agents.phrases import SpokenPhrase
from app.agents.tools import ToolRegistry
from app.agents.trace import TraceEmitter
from app.agents.wiring import PlatformRideBooking, build_concierge
from app.core.ride import RideRegistry
from app.core.rooms import RoomManager
from app.geo.providers import FakeGeoProvider
from app.geo.routing import RoutePlanner
from app.platforms.simulator import SimulatorPlatform
from app.protocol import Place, RideConfirm, RideState, UserRequest

COURSE = "course-42"
HOME = Place(lat=36.8065, lon=10.1815, label="Avenue Habib Bourguiba")
AIRPORT = Place(lat=36.8510, lon=10.2272, label="Aéroport Tunis-Carthage")
UNDERSTOOD = Understanding("propose", "book_ride", "aeroport", (Candidate("aeroport", AIRPORT.label, "local", 0.03),),
                           "3/3", 0.01, "accord 3/3")


@dataclass
class FakeUnderstanding:
    async def understand(self, course_id: str, text: str) -> Understanding:
        return UNDERSTOOD


@dataclass
class FakePositions:
    async def pickup(self, course_id: str) -> Place | None:
        return HOME


@dataclass
class PassengerPhone:
    proposals: list[ProposalMessage] = field(default_factory=list)
    said: list[SpokenPhrase] = field(default_factory=list)

    async def propose(self, course_id: str, proposal: ProposalMessage) -> None:
        self.proposals.append(proposal)

    async def ask(self, course_id: str, question: QuestionMessage) -> None:
        raise AssertionError("aucune question attendue")

    async def say(self, course_id: str, phrase: SpokenPhrase) -> None:
        self.said.append(phrase)


class Env:
    def __init__(self, planner: RoutePlanner | None = None) -> None:
        self.rides = RideRegistry(RoomManager())
        self.platform = SimulatorPlatform(self.rides, planner=planner)  # sans planificateur : secours de A
        self.phone = PassengerPhone()
        trace = TraceEmitter(None)
        self.journal = DecisionJournal()
        registry = ToolRegistry(journal=self.journal, trace=trace)
        self.concierge = build_concierge(
            platform=self.platform, rides=self.rides, understanding=FakeUnderstanding(),
            places=StaticPlaces({"aeroport": AIRPORT}), positions=FakePositions(), outbox=self.phone,
            registry=registry, trace=trace,
        )

    def run(self, kind: str, message: object) -> None:
        asyncio.run(self.concierge.handle(Job(COURSE, kind, message, "passenger")))

    def ask(self) -> ProposalMessage:
        self.run("user_request", UserRequest(modality="text", text="l'aéroport"))
        return self.phone.proposals[-1]

    def answer(self, proposal: ProposalMessage, accepted: bool) -> None:
        self.run("ride_confirm", RideConfirm(proposal_id=proposal.proposal_id, accepted=accepted))


def test_the_passenger_yes_creates_a_real_ride_on_the_platform() -> None:
    env = Env()
    proposal = env.ask()

    env.answer(proposal, True)

    ride = env.rides.get(COURSE)
    assert ride.state == RideState.DRIVER_ASSIGNED
    assert ride.pickup == HOME and ride.destination == AIRPORT
    assert env.phone.said[-1].phrase_id == "ride_confirmed"


def test_a_refusal_creates_nothing_on_the_platform() -> None:
    env = Env()
    proposal = env.ask()

    env.answer(proposal, False)
    env.answer(proposal, True)  # un « oui » après le refus ne ressuscite rien

    assert not env.rides.has(COURSE)


def test_a_repeated_yes_never_orders_twice() -> None:
    env = Env()
    proposal = env.ask()

    env.answer(proposal, True)
    env.answer(proposal, True)

    assert env.rides.get(COURSE).state == RideState.DRIVER_ASSIGNED
    assert env.phone.said[-1].phrase_id == "ride_already_active"


def test_the_driver_announced_is_the_driver_assigned_by_the_platform() -> None:
    env = Env()
    proposal = env.ask()

    env.answer(proposal, True)

    [assigned] = [e for e in env.journal.entries() if e.command.tool == "assign_driver"]
    [created] = [e for e in env.journal.entries() if e.command.tool == "create_ride"]
    assert created.status == "ok" and created.result["course_creee"] == COURSE
    assert env.rides.get(COURSE).driver_id == assigned.result["chauffeur_id"]


def test_without_routing_the_price_recorded_differs_only_by_rounding() -> None:
    env = Env()  # même hypothèse de trajet que le secours de A ; A arrondit km (au mètre) et minutes (au dixième)
    proposal = env.ask()

    env.answer(proposal, True)

    assert abs(env.rides.get(COURSE).price_millimes - proposal.price_millimes) <= 10  # 10 millimes = 1 centime
    assert len(env.concierge.toolbox.booking.price_gaps) <= 1  # même un écart d'arrondi est signalé, jamais caché


def test_a_price_gap_between_the_announcement_and_the_platform_is_reported(caplog) -> None:
    env = Env(planner=RoutePlanner(FakeGeoProvider()))  # la plateforme suit un itinéraire, pas la ligne droite
    proposal = env.ask()

    with caplog.at_level(logging.WARNING, logger="rafik.wiring"):
        env.answer(proposal, True)

    charged = env.rides.get(COURSE).price_millimes
    booking = env.concierge.toolbox.booking
    assert isinstance(booking, PlatformRideBooking)
    assert booking.price_gaps == [(COURSE, proposal.price_millimes, charged)] and charged != proposal.price_millimes
    assert "écart de prix" in caplog.text
