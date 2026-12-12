"""Tests du concierge : une demande devient une course commandée, JAMAIS sans le « oui » du passager.

Le pipeline de C (comprendre_demande) est remplacé par un faux scripté qui renvoie la forme promise par C-05.
Prix (estimate_price) et chauffeur (assign_driver) sont ceux, réels, de A (A-09).
"""

from __future__ import annotations

import asyncio
import string
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone

import pytest

from app.agents.concierge import Concierge
from app.agents.concierge_tools import (
    Candidate,
    ConciergeToolbox,
    ProposalMessage,
    QuestionMessage,
    StaticPlaces,
    StraightLineRoute,
    Understanding,
)
from app.agents.emergency import EmergencyRule
from app.agents.journal import DecisionJournal
from app.agents.llm.base import ToolCall
from app.agents.orchestrator import Job, Orchestrator
from app.agents.phrases import PHRASES, PhraseError, SpokenPhrase, format_minutes, format_price, render
from app.agents.tools import SENSITIVE_TOOLS, ToolContext, ToolRegistry
from app.agents.trace import TraceEmitter
from app.core.dispatch import Driver
from app.core.pricing import estimate_price
from app.protocol import PassengerAnswer, Place, RideConfirm, UserRequest

COURSE = "course-demo-1"
BOURGUIBA = Place(lat=36.8065, lon=10.1815, label="Avenue Habib Bourguiba")
PLACES = {
    "gare-tunis": Place(lat=36.7955, lon=10.1806, label="Gare de Tunis"),
    "aeroport-tunis-carthage": Place(lat=36.8510, lon=10.2272, label="Aéroport Tunis-Carthage"),
    "clinique-pasteur": Place(lat=36.8190, lon=10.1720, label="Clinique Pasteur"),
    "clinique-hannibal": Place(lat=36.8380, lon=10.2290, label="Clinique Hannibal"),
}


def understood(destination: str) -> Understanding:
    return Understanding(
        decision="propose",
        intention="book_ride",
        destination_id=destination,
        candidates=(Candidate(destination, PLACES[destination].label, "local", 0.032),),
        agreement="3/3",
        margin=0.012,
        reason="accord 3/3 et marge nette",
    )


AMBIGUOUS = Understanding(
    decision="clarify",
    intention="book_ride",
    destination_id=None,
    candidates=(
        Candidate("clinique-pasteur", "Clinique Pasteur", "local", 0.031),
        Candidate("clinique-hannibal", "Clinique Hannibal", "local", 0.030),
    ),
    agreement="2/3",
    margin=0.001,
    reason="les tirages hésitent entre deux cliniques",
)
NEGATION = Understanding("no_ride", "book_ride", None, (), "3/3", None, "négation détectée par les règles")
OFF_TOPIC = Understanding("reformulate", "other", None, (), "3/3", None, "question sans rapport avec une course")
CANCEL = Understanding("no_ride", "cancel", None, (), "3/3", None, "le passager veut annuler")


# --------------------------------------------------------------------------- #
# Faux du monde extérieur
# --------------------------------------------------------------------------- #


@dataclass
class FakeUnderstanding:
    answers: dict[str, Understanding | Exception]
    heard: list[str] = field(default_factory=list)

    async def understand(self, course_id: str, text: str) -> Understanding:
        self.heard.append(text)
        answer = self.answers[text]
        if isinstance(answer, Exception):
            raise answer
        return answer


@dataclass
class FakePositions:
    place: Place | None = field(default_factory=lambda: BOURGUIBA)

    async def pickup(self, course_id: str) -> Place | None:
        return self.place


@dataclass
class FakeBooking:
    created: list[ProposalMessage] = field(default_factory=list)
    cancelled: list[str] = field(default_factory=list)

    async def create(self, course_id: str, proposal: ProposalMessage, driver_id: str) -> str:
        self.created.append(proposal)
        return f"ride-{len(self.created)}"

    async def cancel(self, course_id: str, ride_id: str) -> None:
        self.cancelled.append(ride_id)


@dataclass
class FakeOutbox:
    proposals: list[ProposalMessage] = field(default_factory=list)
    questions: list[QuestionMessage] = field(default_factory=list)
    said: list[SpokenPhrase] = field(default_factory=list)

    async def propose(self, course_id: str, proposal: ProposalMessage) -> None:
        self.proposals.append(proposal)

    async def ask(self, course_id: str, question: QuestionMessage) -> None:
        self.questions.append(question)

    async def say(self, course_id: str, phrase: SpokenPhrase) -> None:
        self.said.append(phrase)

    def spoken(self) -> list[SpokenPhrase]:
        return [p.phrase for p in self.proposals] + [q.phrase for q in self.questions] + self.said


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 13, 9, 41, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now


class Sink:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def __call__(self, course_id: str, text: str) -> None:
        self.sent.append(text)


@dataclass
class World:
    concierge: Concierge
    understanding: FakeUnderstanding
    booking: FakeBooking
    outbox: FakeOutbox
    journal: DecisionJournal
    registry: ToolRegistry
    clock: Clock
    passenger: Sink


def build(answers: dict[str, Understanding | Exception], *, drivers: tuple[Driver, ...] | None = None) -> World:
    understanding, booking, outbox, clock = FakeUnderstanding(answers), FakeBooking(), FakeOutbox(), Clock()
    journal, room, passenger = DecisionJournal(), Sink(), Sink()
    trace = TraceEmitter(room, passenger_sink=passenger)
    registry = ToolRegistry(journal=journal, trace=trace)
    toolbox = ConciergeToolbox(
        understanding=understanding,
        places=StaticPlaces(PLACES),
        positions=FakePositions(),
        booking=booking,
        outbox=outbox,
        drivers=drivers,
        clock=clock,
    )
    toolbox.register(registry)
    concierge = Concierge(registry=registry, toolbox=toolbox, trace=trace)
    return World(concierge, understanding, booking, outbox, journal, registry, clock, passenger)


def ask(world: World, text: str) -> None:
    message = UserRequest(modality="text", text=text)
    asyncio.run(world.concierge.handle(Job(COURSE, "user_request", message, "passenger")))


def confirm(world: World, proposal_id: str, accepted: bool = True) -> None:
    message = RideConfirm(proposal_id=proposal_id, accepted=accepted)
    asyncio.run(world.concierge.handle(Job(COURSE, "ride_confirm", message, "passenger")))


def answer(world: World, question_id: str, choice_id: str) -> None:
    message = PassengerAnswer(question_id=question_id, choice_id=choice_id)
    asyncio.run(world.concierge.handle(Job(COURSE, "passenger_answer", message, "passenger")))


def statuses(world: World) -> list[tuple[str, str]]:
    return [(e.command.tool, e.status) for e in world.journal.entries()]


def last_said(world: World) -> str:
    return world.outbox.said[-1].phrase_id


# --------------------------------------------------------------------------- #
# Les trois tests demandés
# --------------------------------------------------------------------------- #


def test_clear_request_leads_to_a_proposal_then_a_ride_after_confirmation() -> None:
    world = build({"nheb nemchi lel gare": understood("gare-tunis")})

    ask(world, "nheb nemchi lel gare")

    [proposal] = world.outbox.proposals
    assert world.booking.created == []  # rien n'est commandé avant le « oui »
    assert proposal.dropoff == PLACES["gare-tunis"] and proposal.pickup == BOURGUIBA
    # Le prix est celui de A, calculé par le code sur l'estimation de trajet.
    km, minutes = StraightLineRoute().estimate(BOURGUIBA, PLACES["gare-tunis"])
    assert proposal.price_millimes == estimate_price(km, minutes, "tn").price
    assert proposal.phrase.slots["prix"] == format_price(proposal.price_millimes)

    confirm(world, proposal.proposal_id)

    assert world.booking.created == [proposal]  # ce qui est commandé = ce qui a été entendu
    assert last_said(world) == "ride_confirmed"
    assert ("create_ride", "ok") in statuses(world)


def test_ambiguous_request_leads_to_a_question_with_options() -> None:
    world = build({"nheb nemchi lel 3iyada": AMBIGUOUS})

    ask(world, "nheb nemchi lel 3iyada")

    [question] = world.outbox.questions
    options = [label for choice_id, label in question.choices if choice_id != "none"]
    assert options == ["Clinique Pasteur", "Clinique Hannibal"]  # libellés du catalogue, pas du LLM
    assert question.phrase.phrase_id == "clarify_2"
    assert world.outbox.proposals == [] and world.booking.created == []


def test_refusal_leads_to_nothing() -> None:
    world = build({"lel airport": understood("aeroport-tunis-carthage")})
    ask(world, "lel airport")
    [proposal] = world.outbox.proposals

    confirm(world, proposal.proposal_id, accepted=False)

    assert world.booking.created == []
    assert last_said(world) == "ride_declined"
    confirm(world, proposal.proposal_id, accepted=True)  # un « oui » tardif sur une proposition refusée
    assert world.booking.created == []
    assert last_said(world) == "proposal_expired"


# --------------------------------------------------------------------------- #
# Jamais de commande sans confirmation
# --------------------------------------------------------------------------- #


def test_create_ride_without_the_passengers_yes_is_blocked() -> None:
    world = build({"lel gare": understood("gare-tunis")})
    ask(world, "lel gare")
    proposal_id = world.outbox.proposals[0].proposal_id

    ctx = ToolContext(course_id=COURSE, agent="concierge")
    call = ToolCall(id="direct", name="create_ride", arguments={"proposal_id": proposal_id})
    outcome = asyncio.run(world.registry.execute(ctx, call, reason="tentative sans oui"))

    assert outcome.status == "blocked"
    assert world.booking.created == []
    assert {"create_ride", "cancel_ride"} <= SENSITIVE_TOOLS


def test_wrong_expired_or_repeated_confirmations_create_at_most_one_ride() -> None:
    world = build({"lel gare": understood("gare-tunis")})
    ask(world, "lel gare")
    proposal = world.outbox.proposals[0]

    confirm(world, "prop-inconnue")
    assert world.booking.created == []

    world.clock.now += timedelta(minutes=10)
    confirm(world, proposal.proposal_id)
    assert world.booking.created == [] and last_said(world) == "proposal_expired"

    ask(world, "lel gare")
    fresh = world.outbox.proposals[-1]
    confirm(world, fresh.proposal_id)
    confirm(world, fresh.proposal_id)
    assert world.booking.created == [fresh]


def test_a_new_request_replaces_the_pending_proposal() -> None:
    world = build({"lel gare": understood("gare-tunis"), "lel airport": understood("aeroport-tunis-carthage")})
    ask(world, "lel gare")
    old = world.outbox.proposals[0]
    ask(world, "lel airport")

    confirm(world, old.proposal_id)

    assert world.booking.created == []  # le « oui » ne vaut que pour la DERNIÈRE proposition entendue


def test_negation_orders_nothing_and_drops_the_pending_proposal() -> None:
    world = build({"lel gare": understood("gare-tunis"), "ma nhebch nemchi": NEGATION})
    ask(world, "lel gare")
    pending = world.outbox.proposals[0]

    ask(world, "ma nhebch nemchi")
    confirm(world, pending.proposal_id)

    assert world.booking.created == []
    assert world.outbox.said[0].phrase_id == "nothing_ordered"


def test_degraded_understanding_asks_and_never_orders() -> None:
    world = build({"lel 3iyada": replace(AMBIGUOUS, degraded=True, agreement=None)})

    ask(world, "lel 3iyada")

    assert len(world.outbox.questions) == 1 and world.booking.created == []


def test_unknown_destination_id_is_never_proposed() -> None:
    world = build({"lel blasa": replace(understood("gare-tunis"), destination_id="lieu-invente")})

    ask(world, "lel blasa")

    assert world.outbox.proposals == []
    assert last_said(world) == "reformulate"


# --------------------------------------------------------------------------- #
# Précision, hors sujet, annulation, pannes
# --------------------------------------------------------------------------- #


def test_answering_the_question_proposes_the_chosen_place() -> None:
    world = build({"lel 3iyada": AMBIGUOUS})
    ask(world, "lel 3iyada")
    question = world.outbox.questions[0]

    answer(world, question.question_id, "clinique-hannibal")
    [proposal] = world.outbox.proposals
    confirm(world, proposal.proposal_id)

    assert proposal.dropoff == PLACES["clinique-hannibal"]
    assert world.booking.created == [proposal]


def test_none_of_these_asks_to_repeat_and_a_stale_answer_is_ignored() -> None:
    world = build({"lel 3iyada": AMBIGUOUS})
    ask(world, "lel 3iyada")
    question = world.outbox.questions[0]

    answer(world, question.question_id, "none")
    assert last_said(world) == "reformulate"
    answer(world, question.question_id, "clinique-pasteur")  # question déjà close
    assert world.outbox.proposals == []


def test_off_topic_request_is_brought_back_to_the_ride() -> None:
    world = build({"chnowa el ta9s lyoum": OFF_TOPIC})

    ask(world, "chnowa el ta9s lyoum")

    assert last_said(world) == "off_topic"
    assert world.outbox.proposals == [] and world.outbox.questions == []


def test_cancelling_a_ride_needs_a_yes() -> None:
    world = build({"lel gare": understood("gare-tunis"), "annuli": CANCEL})
    ask(world, "lel gare")
    confirm(world, world.outbox.proposals[0].proposal_id)

    ask(world, "annuli")
    question = world.outbox.questions[-1]
    assert question.phrase.phrase_id == "cancel_question" and world.booking.cancelled == []
    answer(world, question.question_id, "no")
    assert world.booking.cancelled == [] and last_said(world) == "cancel_kept"

    ask(world, "annuli")
    answer(world, world.outbox.questions[-1].question_id, "yes")
    assert world.booking.cancelled == ["ride-1"] and last_said(world) == "ride_cancelled"


def test_cancel_without_a_ride_says_so() -> None:
    world = build({"annuli": CANCEL})

    ask(world, "annuli")

    assert last_said(world) == "nothing_to_cancel" and world.outbox.questions == []


def test_no_driver_with_the_assistance_label_means_no_proposal() -> None:
    world = build({"lel gare": understood("gare-tunis")}, drivers=())

    ask(world, "lel gare")

    assert world.outbox.proposals == [] and last_said(world) == "no_driver"


def test_understanding_failure_is_never_silent() -> None:
    world = build({"lel gare": RuntimeError("pipeline de C en panne")})

    ask(world, "lel gare")

    assert last_said(world) == "service_unavailable"
    assert world.booking.created == []


def test_voice_without_transcription_asks_to_repeat() -> None:
    world = build({})
    message = UserRequest(modality="voice", audio_b64="UklGRiQ=", audio_format="m4a")

    asyncio.run(world.concierge.handle(Job(COURSE, "user_request", message, "passenger")))

    assert last_said(world) == "reformulate"


# --------------------------------------------------------------------------- #
# Phrases : uniquement le catalogue, jamais de texte libre
# --------------------------------------------------------------------------- #


def test_everything_spoken_comes_from_the_phrase_catalogue() -> None:
    world = build({"lel 3iyada": AMBIGUOUS, "chnowa": OFF_TOPIC})
    ask(world, "lel 3iyada")
    answer(world, world.outbox.questions[0].question_id, "clinique-pasteur")
    confirm(world, world.outbox.proposals[0].proposal_id)
    ask(world, "chnowa")

    spoken = world.outbox.spoken()
    assert len(spoken) >= 4
    for phrase in spoken:
        assert phrase.phrase_id in PHRASES
        assert phrase.text == render(phrase.phrase_id, **phrase.slots).text
    assert world.passenger.sent == []  # aucune pensée d'agent lue au passager


def test_proposal_fits_the_current_contract() -> None:
    world = build({"lel gare": understood("gare-tunis")})
    ask(world, "lel gare")

    message = world.outbox.proposals[0].to_protocol()

    assert message.spoken_text == world.outbox.proposals[0].phrase.text
    assert message.expires_at > world.clock.now


def test_render_rejects_missing_extra_or_unknown_slots() -> None:
    assert render("ride_declined").text
    with pytest.raises(PhraseError):
        render("ride_proposal", lieu="Gare de Tunis")  # prix et minutes manquants
    with pytest.raises(PhraseError):
        render("ride_declined", lieu="Gare de Tunis")  # emplacement en trop
    with pytest.raises(PhraseError):
        render("phrase_inventee")


def test_prices_and_minutes_are_spoken_naturally() -> None:
    assert format_price(14500) == "14 dinars 500"
    assert format_price(14000) == "14 dinars"
    assert format_price(500) == "500 millimes"
    assert format_price(1000) == "1 dinar"
    assert format_minutes(1) == "1 minute"
    assert format_minutes(6) == "6 minutes"


def test_every_phrase_has_a_unique_id_and_declares_its_slots() -> None:
    for phrase_id, phrase in PHRASES.items():
        assert phrase.id == phrase_id
        used = {name for _, name, _, _ in string.Formatter().parse(phrase.fr) if name}
        assert used == phrase.slots


# --------------------------------------------------------------------------- #
# Branchement dans l'orchestrateur
# --------------------------------------------------------------------------- #


def test_orchestrator_routes_confirmations_and_answers_to_the_concierge() -> None:
    world = build({"lel 3iyada": AMBIGUOUS})

    async def nowhere(signal: object) -> None:
        return None

    async def flow() -> None:
        orchestrator = Orchestrator(
            workers={"concierge": world.concierge},
            emergency=EmergencyRule(),
            on_emergency=nowhere,
            trace=TraceEmitter(Sink()),
        )
        await orchestrator.handle_message(COURSE, "passenger", UserRequest(modality="text", text="lel 3iyada"))
        await orchestrator.drain()
        question = world.outbox.questions[0]
        reply = PassengerAnswer(question_id=question.question_id, choice_id="clinique-pasteur")
        await orchestrator.handle_message(COURSE, "passenger", reply)
        await orchestrator.drain()
        proposal = world.outbox.proposals[0]
        yes = RideConfirm(proposal_id=proposal.proposal_id, accepted=True)
        await orchestrator.handle_message(COURSE, "passenger", yes)
        await orchestrator.drain()
        # Une réponse à une question du GARDIEN n'arrive pas au concierge.
        await orchestrator.handle_message(COURSE, "passenger", PassengerAnswer(question_id="q-17", choice_id="yes"))
        await orchestrator.drain()

    asyncio.run(flow())

    assert len(world.booking.created) == 1
    assert world.understanding.heard == ["lel 3iyada"]


# --------------------------------------------------------------------------- #
# Défauts trouvés en relecture
# --------------------------------------------------------------------------- #


def test_a_spoken_answer_to_the_guardian_never_reaches_the_concierge() -> None:
    world = build({})

    async def nowhere(signal: object) -> None:
        return None

    async def flow() -> None:
        orchestrator = Orchestrator(
            workers={"concierge": world.concierge}, emergency=EmergencyRule(), on_emergency=nowhere,
            trace=TraceEmitter(Sink()),
        )
        spoken = UserRequest(modality="text", text="la voiture roule", reply_to="q-17")
        await orchestrator.handle_message(COURSE, "passenger", spoken)
        await orchestrator.drain()

    asyncio.run(flow())

    assert world.understanding.heard == [] and world.outbox.said == []


def test_a_failed_booking_is_never_retried_on_the_same_yes() -> None:
    class FlakyBooking(FakeBooking):
        attempts = 0

        async def create(self, course_id: str, proposal: ProposalMessage, driver_id: str) -> str:
            FlakyBooking.attempts += 1
            raise ConnectionError("registre des courses injoignable")

    world = build({"lel gare": understood("gare-tunis")})
    world.concierge.toolbox.booking = FlakyBooking()
    ask(world, "lel gare")
    proposal = world.outbox.proposals[0]

    confirm(world, proposal.proposal_id)
    assert last_said(world) == "service_unavailable"
    confirm(world, proposal.proposal_id)  # le passager redit « oui » : la course a peut-être été créée

    assert FlakyBooking.attempts == 1  # jamais deux commandes pour un même « oui »


def test_the_end_of_a_ride_frees_the_passenger_for_a_new_one() -> None:
    from app.core.events import RideStateChangedEvent
    from app.protocol import RideState

    world = build({"lel gare": understood("gare-tunis")})
    ask(world, "lel gare")
    confirm(world, world.outbox.proposals[0].proposal_id)

    ended = RideStateChangedEvent(ride_id=COURSE, previous=RideState.IN_PROGRESS, new=RideState.ARRIVED)
    asyncio.run(world.concierge.toolbox.on_ride_state(ended))
    ask(world, "lel gare")

    assert len(world.outbox.proposals) == 2 and last_said(world) != "ride_already_active"


def test_answering_a_closed_question_is_never_silent() -> None:
    world = build({"lel 3iyada": AMBIGUOUS})
    ask(world, "lel 3iyada")
    question = world.outbox.questions[0]
    answer(world, question.question_id, "none")

    answer(world, question.question_id, "clinique-pasteur")

    assert last_said(world) == "question_closed"


def test_a_second_yes_after_booking_says_the_ride_is_on() -> None:
    world = build({"lel gare": understood("gare-tunis")})
    ask(world, "lel gare")
    proposal = world.outbox.proposals[0]
    confirm(world, proposal.proposal_id)

    confirm(world, proposal.proposal_id)

    assert last_said(world) == "ride_already_active" and len(world.booking.created) == 1


def test_a_stale_confirmation_repeats_the_current_proposal() -> None:
    world = build({"lel gare": understood("gare-tunis")})
    ask(world, "lel gare")
    current = world.outbox.proposals[0]

    confirm(world, "prop-ancienne")

    assert world.outbox.proposals == [current, current]  # la proposition en cours est relue
    assert world.outbox.said == []


def test_a_late_yes_to_the_cancel_question_cancels_nothing() -> None:
    world = build({"lel gare": understood("gare-tunis"), "annuli": CANCEL})
    ask(world, "lel gare")
    confirm(world, world.outbox.proposals[0].proposal_id)
    ask(world, "annuli")
    question = world.outbox.questions[-1]

    world.clock.now += timedelta(minutes=5)
    answer(world, question.question_id, "yes")

    assert world.booking.cancelled == [] and last_said(world) == "question_closed"


def test_clarification_rejects_reserved_ids_and_fits_contract_labels() -> None:
    long_label = "Clinique " + "x" * 100
    places = {**PLACES, "none": Place(lat=36.8, lon=10.18, label="Piège"),
              "clinique-longue": Place(lat=36.81, lon=10.18, label=long_label)}
    world = build({"lel 3iyada": replace(AMBIGUOUS, candidates=(
        Candidate("clinique-longue", long_label, "local", 0.03), Candidate("clinique-pasteur", "x", "local", 0.02)))})
    world.concierge.toolbox.places = StaticPlaces(places)

    ask(world, "lel 3iyada")
    labels = [label for _, label in world.outbox.questions[0].choices]
    assert all(len(label) <= 80 for label in labels)

    ctx = ToolContext(course_id=COURSE, agent="concierge")
    call = ToolCall(id="c", name="ask_clarification",
                    arguments={"about": "destination", "place_ids": ["none", "gare-tunis"]})
    assert asyncio.run(world.registry.execute(ctx, call, reason="test")).status == "invalid_args"


def test_no_driver_at_proposal_time_says_no_driver() -> None:
    world = build({}, drivers=())

    ctx = ToolContext(course_id=COURSE, agent="concierge")
    call = ToolCall(id="p", name="propose_ride", arguments={"place_id": "gare-tunis"})
    outcome = asyncio.run(world.registry.execute(ctx, call, reason="test"))

    assert outcome.ok and outcome.observation["result"] == {"propose": False, "raison": "no_driver"}
    assert world.outbox.proposals == []


def test_a_broken_outbox_never_crashes_the_concierge() -> None:
    class DeadOutbox(FakeOutbox):
        async def say(self, course_id: str, phrase: SpokenPhrase) -> None:
            raise ConnectionError("WebSocket fermé")

    world = build({"lel gare": RuntimeError("panne")})
    world.concierge.toolbox.outbox = DeadOutbox()

    ask(world, "lel gare")  # ne lève pas
