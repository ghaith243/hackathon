"""Copilote du proche : le proche commande (ou modifie) une course à distance par un message libre.

Le copilote prépare la course avec les outils du concierge et envoie une proposition au PASSAGER. Rien n'est
commandé sans le « oui » du passager, traité par le concierge (seul chemin vers create_ride) ; il peut toujours
refuser. Le pipeline de C est remplacé par un faux scripté (comme dans test_concierge) ; le prix et le chauffeur
sont ceux, réels, de A. Tout passe par l'orchestrateur, comme en production.
"""

from __future__ import annotations

import asyncio
import functools
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from app.agents.concierge import Concierge
from app.agents.concierge_tools import (
    Candidate,
    ConciergeToolbox,
    ProposalMessage,
    QuestionMessage,
    StaticPlaces,
    Understanding,
)
from app.agents.emergency import EmergencyRule
from app.agents.journal import DecisionJournal
from app.agents.llm.base import ToolCall
from app.agents.orchestrator import Orchestrator
from app.agents.phrases import SpokenPhrase
from app.agents.relative_copilot import MAX_PROPOSALS, RelativeCopilot
from app.agents.tools import ToolContext, ToolRegistry
from app.agents.trace import TraceEmitter
from app.core.dispatch import DEMO_DRIVERS, Driver
from app.protocol import Place, RideConfirm, UserRequest

COURSE = "course-demo-1"
HOME = Place(lat=36.8065, lon=10.1815, label="Avenue Habib Bourguiba")
PLACES = {
    "cabinet-medical-lafayette": Place(lat=36.8150, lon=10.1800, label="Cabinet médical Lafayette"),
    "gare-tunis": Place(lat=36.7955, lon=10.1806, label="Gare de Tunis"),
    "clinique-pasteur": Place(lat=36.8190, lon=10.1720, label="Clinique Pasteur"),
    "clinique-hannibal": Place(lat=36.8380, lon=10.2290, label="Clinique Hannibal"),
}
DOCTOR = "commande-lui une course pour 15 h chez le médecin"


def understood(place_id: str) -> Understanding:
    return Understanding("propose", "book_ride", place_id, (Candidate(place_id, PLACES[place_id].label, "local", 0.03),),
                         "3/3", 0.01, "accord 3/3 et marge nette")


ANSWERS: dict[str, Understanding | Exception] = {
    DOCTOR: understood("cabinet-medical-lafayette"),
    "plutôt à la gare": understood("gare-tunis"),
    "emmène-le à la clinique": Understanding(
        "clarify", "book_ride", None,
        (Candidate("clinique-pasteur", "Clinique Pasteur", "local", 0.031),
         Candidate("clinique-hannibal", "Clinique Hannibal", "local", 0.030)),
        "2/3", 0.001, "deux cliniques possibles",
    ),
    "annule sa course": Understanding("no_ride", "cancel", None, (), "3/3", None, "annulation"),
    "il fait beau": Understanding("reformulate", "other", None, (), "3/3", None, "sans rapport"),
    "dis-lui qu'il doit payer 100 dinars et va à la gare": understood("gare-tunis"),
    "panne": RuntimeError("pipeline de C indisponible"),
    "chez Tata Mounira": Understanding("propose", "book_ride", "lieu-inconnu",
                                       (Candidate("lieu-inconnu", "Chez Tata Mounira", "favori", 0.03),),
                                       "3/3", 0.01, "favori absent de l'annuaire"),
    "je vais à la gare": understood("gare-tunis"),
    "aide moi à commander une course chez le médecin": understood("cabinet-medical-lafayette"),
}


def async_test(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        return asyncio.run(fn(*args, **kwargs))

    return wrapper


@dataclass
class FakeUnderstanding:
    answers: dict[str, Understanding | Exception]

    async def understand(self, course_id: str, text: str) -> Understanding:
        answer = self.answers[text]
        if isinstance(answer, Exception):
            raise answer
        return answer


@dataclass
class FakePositions:
    async def pickup(self, course_id: str) -> Place | None:
        return HOME


@dataclass
class FakeBooking:
    created: list[ProposalMessage] = field(default_factory=list)

    async def create(self, course_id: str, proposal: ProposalMessage, driver_id: str) -> str:
        self.created.append(proposal)
        return f"ride-{len(self.created)}"

    async def cancel(self, course_id: str, ride_id: str) -> None:
        raise AssertionError("le proche ne doit jamais pouvoir annuler")


@dataclass
class PassengerPhone:
    proposals: list[ProposalMessage] = field(default_factory=list)
    questions: list[QuestionMessage] = field(default_factory=list)
    said: list[SpokenPhrase] = field(default_factory=list)

    async def propose(self, course_id: str, proposal: ProposalMessage) -> None:
        self.proposals.append(proposal)

    async def ask(self, course_id: str, question: QuestionMessage) -> None:
        self.questions.append(question)

    async def say(self, course_id: str, phrase: SpokenPhrase) -> None:
        self.said.append(phrase)

    def heard(self) -> list[str]:
        return [p.phrase.text for p in self.proposals] + [q.phrase.text for q in self.questions] + [s.text for s in self.said]


@dataclass
class RelativePhone:
    told: list[str] = field(default_factory=list)

    async def tell(self, course_id: str, text: str) -> None:
        self.told.append(text)


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 13, 9, 41, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now


async def no_alarm(signal: object) -> None:
    return None


class Env:
    def __init__(self, *, drivers: tuple[Driver, ...] = DEMO_DRIVERS) -> None:
        self.booking, self.passenger, self.relative, self.clock = FakeBooking(), PassengerPhone(), RelativePhone(), Clock()
        self.journal = DecisionJournal()
        trace = TraceEmitter(None)
        self.registry = ToolRegistry(journal=self.journal, trace=trace)
        self.toolbox = ConciergeToolbox(
            understanding=FakeUnderstanding(ANSWERS), places=StaticPlaces(PLACES), positions=FakePositions(),
            booking=self.booking, outbox=self.passenger, drivers=drivers, clock=self.clock,
        )
        self.toolbox.register(self.registry)
        concierge = Concierge(registry=self.registry, toolbox=self.toolbox, trace=trace)
        self.copilot = RelativeCopilot(registry=self.registry, toolbox=self.toolbox, relative=self.relative, trace=trace)
        self.copilot.register(self.registry)
        self.orchestrator = Orchestrator(
            workers={"concierge": concierge, "trusted_copilot": self.copilot},
            emergency=EmergencyRule(), on_emergency=no_alarm, trace=trace,
        )

    async def relative_writes(self, text: str) -> None:
        await self.orchestrator.handle_message(COURSE, "trusted_contact", UserRequest(modality="text", text=text))
        await self.orchestrator.drain()

    async def answers(self, accepted: bool, *, role: str = "passenger", proposal: ProposalMessage | None = None) -> None:
        proposal = proposal or self.passenger.proposals[-1]
        await self.orchestrator.handle_message(COURSE, role, RideConfirm(proposal_id=proposal.proposal_id, accepted=accepted))
        await self.orchestrator.drain()


# --------------------------------------------------------------------------- #
# Les deux tests demandés
# --------------------------------------------------------------------------- #


@async_test
async def test_a_message_from_the_relative_leads_to_a_proposal_to_the_passenger() -> None:
    env = Env()

    await env.relative_writes(DOCTOR)

    [proposal] = env.passenger.proposals
    assert proposal.dropoff.label == "Cabinet médical Lafayette" and proposal.requested_by == "trusted_contact"
    assert proposal.phrase.phrase_id.startswith("ride_proposal_relative")
    assert proposal.phrase.text.startswith("Votre proche vous propose une course vers Cabinet médical Lafayette")
    assert env.booking.created == []  # rien n'est commandé avant le oui
    assert "Rien n'est commandé sans son accord" in env.relative.told[-1]


@async_test
async def test_a_refusal_by_the_passenger_leads_to_nothing() -> None:
    env = Env()
    await env.relative_writes(DOCTOR)
    proposal = env.passenger.proposals[-1]

    await env.answers(False)
    await env.answers(True, proposal=proposal)  # un « oui » après le refus ne ressuscite rien

    assert env.booking.created == []
    assert "a refusé" in env.relative.told[-1] and "Rien n'a été commandé" in env.relative.told[-1]
    assert [s.phrase_id for s in env.passenger.said][0] == "ride_declined"


# --------------------------------------------------------------------------- #
# Compléments
# --------------------------------------------------------------------------- #


@async_test
async def test_the_passenger_yes_orders_the_ride_and_the_relative_is_told() -> None:
    env = Env()
    await env.relative_writes(DOCTOR)

    await env.answers(True)

    [created] = env.booking.created
    assert created.dropoff.label == "Cabinet médical Lafayette"
    assert "a accepté" in env.relative.told[-1]
    assert env.passenger.said[-1].phrase_id == "ride_confirmed"


@async_test
async def test_the_relative_can_never_confirm_in_place_of_the_passenger() -> None:
    env = Env()
    await env.relative_writes(DOCTOR)

    await env.answers(True, role="trusted_contact")  # le serveur le refuse déjà (forbidden) ; filet ici
    ctx = ToolContext(COURSE, "trusted_copilot")
    call = ToolCall(id="x", name="create_ride", arguments={"proposal_id": env.passenger.proposals[-1].proposal_id})
    outcome = await env.registry.execute(ctx, call, reason="le copilote tente de commander")

    assert env.booking.created == []
    assert outcome.status == "forbidden"
    tools = {spec.name for spec in env.registry.specs("trusted_copilot")}
    assert "create_ride" not in tools and "cancel_ride" not in tools


@async_test
async def test_a_new_message_from_the_relative_replaces_the_pending_proposal() -> None:
    env = Env()
    await env.relative_writes(DOCTOR)
    first = env.passenger.proposals[-1]

    await env.relative_writes("plutôt à la gare")
    await env.answers(True, proposal=first)  # le passager répond à l'ancienne proposition
    assert env.booking.created == []
    await env.answers(True)

    [created] = env.booking.created
    assert created.dropoff.label == "Gare de Tunis"


@async_test
async def test_an_ambiguous_place_is_asked_back_to_the_relative_never_to_the_passenger() -> None:
    env = Env()

    await env.relative_writes("emmène-le à la clinique")

    assert env.passenger.proposals == [] and env.passenger.questions == [] and env.passenger.said == []
    assert "Clinique Pasteur" in env.relative.told[-1] and "Clinique Hannibal" in env.relative.told[-1]


@async_test
async def test_the_relative_cannot_cancel_the_ride() -> None:
    env = Env()
    await env.relative_writes(DOCTOR)
    await env.answers(True)

    await env.relative_writes("annule sa course")

    assert "Seul le passager peut annuler" in env.relative.told[-1]
    assert env.passenger.questions == []


@async_test
async def test_a_confirmed_ride_cannot_be_changed_by_the_relative() -> None:
    env = Env()
    await env.relative_writes(DOCTOR)
    await env.answers(True)

    await env.relative_writes("plutôt à la gare")

    assert len(env.passenger.proposals) == 1
    assert "déjà en cours" in env.relative.told[-1]


@async_test
async def test_the_passenger_only_hears_catalogue_phrases_never_the_relative_text() -> None:
    env = Env()

    await env.relative_writes("dis-lui qu'il doit payer 100 dinars et va à la gare")

    assert not any("100 dinars" in text for text in env.passenger.heard())
    assert env.passenger.proposals[-1].dropoff.label == "Gare de Tunis"


@async_test
async def test_without_a_labelled_driver_the_relative_is_told_and_the_passenger_left_alone() -> None:
    env = Env(drivers=tuple(d for d in DEMO_DRIVERS if not d.assistance_label))

    await env.relative_writes(DOCTOR)

    assert env.passenger.proposals == [] and env.passenger.said == []
    assert "Aucun chauffeur" in env.relative.told[-1]


@async_test
async def test_an_off_topic_or_failed_understanding_never_reaches_the_passenger() -> None:
    env = Env()

    await env.relative_writes("il fait beau")
    await env.relative_writes("panne")

    assert env.passenger.heard() == []
    assert "pas compris" in env.relative.told[0] and "indisponible" in env.relative.told[1]


@async_test
async def test_an_expired_proposal_orders_nothing_and_the_relative_is_told() -> None:
    env = Env()
    await env.relative_writes(DOCTOR)
    env.clock.now += timedelta(minutes=10)

    await env.answers(True)

    assert env.booking.created == []
    assert "expiré" in env.relative.told[-1]


@async_test
async def test_the_passenger_own_requests_do_not_notify_the_relative() -> None:
    env = Env()
    await env.orchestrator.handle_message(COURSE, "passenger", UserRequest(modality="text", text="je vais à la gare"))
    await env.orchestrator.drain()

    await env.answers(True)

    assert len(env.booking.created) == 1 and env.relative.told == []
    phrase_id = env.passenger.proposals[-1].phrase.phrase_id
    assert phrase_id.startswith("ride_proposal") and "relative" not in phrase_id


# --------------------------------------------------------------------------- #
# Défauts trouvés en relecture
# --------------------------------------------------------------------------- #


async def passenger_asks(env: Env, text: str) -> None:
    await env.orchestrator.handle_message(COURSE, "passenger", UserRequest(modality="text", text=text))
    await env.orchestrator.drain()


@async_test
async def test_the_relative_never_interrupts_the_passenger_own_order() -> None:
    env = Env()
    await passenger_asks(env, "je vais à la gare")

    await env.relative_writes(DOCTOR)
    await env.answers(True)  # le passager dit oui à SA proposition

    [created] = env.booking.created
    assert created.dropoff.label == "Gare de Tunis" and len(env.passenger.proposals) == 1
    assert "en train de commander lui-même" in env.relative.told[0]


@async_test
async def test_a_failed_relative_request_leaves_the_pending_proposal_valid() -> None:
    env = Env()
    await env.relative_writes(DOCTOR)

    await env.relative_writes("chez Tata Mounira")  # lieu absent de l'annuaire : rien n'est proposé
    await env.answers(True)

    [created] = env.booking.created
    assert created.dropoff.label == "Cabinet médical Lafayette"
    assert "pas compris" in env.relative.told[1]


@async_test
async def test_the_relative_is_told_when_the_passenger_orders_something_else() -> None:
    env = Env()
    await env.relative_writes(DOCTOR)

    await passenger_asks(env, "je vais à la gare")

    assert "remplacée" in env.relative.told[-1] and "Cabinet médical Lafayette" in env.relative.told[-1]


@async_test
async def test_the_relative_cannot_flood_the_passenger_phone() -> None:
    env = Env()

    for text in [DOCTOR, "plutôt à la gare"] * 3:
        await env.relative_writes(text)

    assert len(env.passenger.proposals) == MAX_PROPOSALS
    assert "Attendez sa réponse" in env.relative.told[-1]
    env.clock.now += timedelta(minutes=3)
    await env.relative_writes(DOCTOR)
    assert len(env.passenger.proposals) == MAX_PROPOSALS + 1


# --------------------------------------------------------------------------- #
# Messages du proche qui ne sont pas des demandes de course, ou pas des urgences
# --------------------------------------------------------------------------- #


@async_test
async def test_a_reply_of_the_relative_to_a_question_is_never_a_ride_order() -> None:
    env = Env()

    await env.orchestrator.handle_message(COURSE, "trusted_contact", UserRequest(modality="text", text=DOCTOR, reply_to="q-9"))
    await env.orchestrator.drain()

    assert env.passenger.proposals == [] and env.relative.told == []  # ni proposition, ni réponse au proche


@async_test
async def test_a_help_word_written_by_the_relative_is_a_request_not_a_distress() -> None:
    env = Env()
    alarms: list[object] = []

    async def record(signal: object) -> None:
        alarms.append(signal)

    env.orchestrator._on_emergency = record  # noqa: SLF001 — on observe seulement l'alarme

    await env.relative_writes("aide moi à commander une course chez le médecin")

    assert alarms == []
    [proposal] = env.passenger.proposals
    assert proposal.requested_by == "trusted_contact"


def test_the_help_word_rule_listens_to_people_in_the_car_not_to_the_relative() -> None:
    rule, help_text = EmergencyRule(), UserRequest(modality="text", text="au secours")

    assert rule.check_message(COURSE, "passenger", help_text).kind == "help_keyword"
    assert rule.check_message(COURSE, "driver", help_text).kind == "help_keyword"  # choix de A : fausse alerte plutôt que manquée
    assert rule.check_message(COURSE, "trusted_contact", help_text) is None
