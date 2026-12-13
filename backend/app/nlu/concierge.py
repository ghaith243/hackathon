"""Raccord du pipeline darija et des messages passager au concierge de B."""

from app.agents.concierge_tools import QUESTION_TTL_S, ProposalMessage, QuestionMessage
from app.agents.emergency import EmergencyRule, EmergencySignal
from app.agents.journal import DecisionJournal, utc_now
from app.agents.orchestrator import Orchestrator
from app.agents.phrases import SpokenPhrase
from app.agents.tools import ToolRegistry
from app.agents.trace import TraceEmitter
from app.agents.wiring import build_concierge
from app.core.events import DistressReceivedEvent, EventBus, RideStateChangedEvent
from app.core.ride import RideRegistry
from app.core.rooms import RoomManager
from app.platforms.simulator import SimulatorPlatform
from app.protocol import AgentTrace, Choice, GuardianQuestion, Place, Position, Role

from .pipeline import DarijaPipeline


class PassengerChannel:
    def __init__(self, rooms: RoomManager) -> None:
        self.rooms = rooms
        self._positions: dict[str, Position] = {}

    def update_position(self, course_id: str, position: Position) -> None:
        previous = self._positions.get(course_id)
        if previous is None or position.ts >= previous.ts:
            self._positions[course_id] = position

    def drop_position_if_disconnected(self, course_id: str) -> None:
        if not self.rooms.connections(course_id, Role.PASSENGER):
            self._positions.pop(course_id, None)

    async def pickup(self, course_id: str) -> Place | None:
        position = self._positions.get(course_id)
        return Place(lat=position.lat, lon=position.lon) if position is not None else None

    async def propose(self, course_id: str, proposal: ProposalMessage) -> None:
        await self.rooms.send_to_passenger(course_id, proposal.to_protocol())

    async def ask(self, course_id: str, question: QuestionMessage) -> None:
        message = GuardianQuestion(
            question_id=question.question_id,
            trigger="other",
            text=question.phrase.text,
            choices=[Choice(id=choice_id, label=label) for choice_id, label in question.choices],
            timeout_s=int(QUESTION_TTL_S),
        )
        # La question du concierge ne remplace pas une question de sûreté à rejouer.
        await self.rooms.send_to_role(course_id, Role.PASSENGER, message, remember=False)

    async def say(self, course_id: str, phrase: SpokenPhrase) -> None:
        message = AgentTrace(agent="concierge", action="say", result=phrase.text, ts=utc_now())
        await self.rooms.send_to_passenger(course_id, message)


def wire_concierge(
    pipeline: DarijaPipeline,
    passenger: PassengerChannel,
    platform: SimulatorPlatform,
    rides: RideRegistry,
    bus: EventBus,
    *,
    help_keywords: frozenset[str],
    journal: DecisionJournal | None = None,
) -> Orchestrator:
    trace = TraceEmitter(None)
    registry = ToolRegistry(journal=journal if journal is not None else DecisionJournal(), trace=trace)
    concierge = build_concierge(
        platform=platform, rides=rides, understanding=pipeline, places=pipeline.search,
        positions=passenger, outbox=passenger, registry=registry, trace=trace,
    )
    bus.subscribe(RideStateChangedEvent, concierge.toolbox.on_ride_state)

    async def on_emergency(signal: EmergencySignal) -> None:
        last = passenger.rooms.last_position(signal.course_id)
        await bus.publish(DistressReceivedEvent(
            ride_id=signal.course_id, lat=last.lat if last else None, lon=last.lon if last else None,
        ))

    return Orchestrator(
        workers={"concierge": concierge}, emergency=EmergencyRule(help_keywords),
        on_emergency=on_emergency, trace=trace,
    )
