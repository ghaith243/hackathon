"""Outils du concierge (commande d'une course).

- `comprendre_demande` : pipeline darija de C (C-05). D'ici sa livraison, un faux de même forme (`Understanding`).
- `search_place`, `estimate_price`, `assign_driver` : lecture ; prix et chauffeur sont calculés par A (A-09).
- `ask_clarification`, `propose_ride` : parlent au passager, UNIQUEMENT avec des phrases du catalogue.
- `create_ride`, `cancel_ride` : outils SENSIBLES. Le registre les bloque sans une autorisation de type
  « confirmation » fabriquée par le code à partir du « oui » du passager (usage unique).

Le monde extérieur passe par des interfaces (positions, réservation, envoi au passager) : les tests les
remplacent par des faux, la passerelle de A les branche sur le registre des courses et les WebSockets.
"""

from __future__ import annotations

import asyncio
import math
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal, Protocol

from pydantic import Field, model_validator

from app.core.dispatch import Driver, NoDriverAvailable, assign_driver
from app.core.pricing import PriceEstimate, estimate_price
from app.core.events import RideStateChangedEvent
from app.geo.replay import haversine_m
from app.protocol import Place, RideProposal, RideState

from .journal import utc_now
from .orchestrator import CONCIERGE_QUESTION_PREFIX
from .phrases import CHOICE_LABELS, SpokenPhrase, format_minutes, format_price, render
from .tools import Tool, ToolArgs, ToolContext, ToolRegistry

COUNTRY = "tn"
PROPOSAL_TTL_S = 120.0  # au-delà, un « oui » ne vaut plus : le prix et le chauffeur ont pu changer
QUESTION_TTL_S = 60.0  # un « oui, annule » tardif ne doit pas annuler une course qui a évolué
CREATE_TIMEOUT_S = 10.0
MAX_CHOICE_LABEL = 80  # Choice.label du contrat
RESERVED_CHOICE_IDS = frozenset(CHOICE_LABELS)  # « none », « yes », « no » : jamais un identifiant de lieu
_TERMINAL_STATES = frozenset({RideState.ARRIVED, RideState.CANCELLED})
CONCIERGE = frozenset({"concierge"})
# Préparer et PROPOSER une course : le concierge et le copilote du proche. Commander et annuler : le concierge
# seul, sur le « oui » du passager (le copilote ne voit même pas ces outils).
PREPARERS = frozenset({"concierge", "trusted_copilot"})
COPILOT = "trusted_copilot"
PlaceId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]

Decision = Literal["propose", "clarify", "no_ride", "reformulate"]
Intention = Literal["book_ride", "cancel", "ask_info", "other"]


# --------------------------------------------------------------------------- #
# Ce que renvoie le pipeline de C (C-05)
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Candidate:
    place_id: str
    label: str
    source: str  # local, favori, nominatim
    rrf_score: float


@dataclass(frozen=True)
class Understanding:
    decision: Decision  # prise par la règle de décision de C, en code
    intention: Intention | None  # None en mode dégradé (pas de LLM)
    destination_id: str | None  # un place_id des candidats, ou None
    candidates: tuple[Candidate, ...]
    agreement: str | None  # ex. « 3/3 »
    margin: float | None  # marge RRF entre le premier et le deuxième
    reason: str
    degraded: bool = False
    extractions: tuple[Mapping[str, Any] | None, ...] = ()
    latency_ms: float | None = None


# --------------------------------------------------------------------------- #
# Interfaces avec le monde extérieur
# --------------------------------------------------------------------------- #


class RequestUnderstanding(Protocol):
    async def understand(self, course_id: str, text: str) -> Understanding: ...


class PlaceDirectory(Protocol):
    async def get(self, place_id: str) -> Place | None: ...


class PassengerPositions(Protocol):
    async def pickup(self, course_id: str) -> Place | None: ...


@dataclass(frozen=True)
class ProposalMessage:
    proposal_id: str
    pickup: Place
    dropoff: Place
    price_millimes: int
    eta_min: int
    expires_at: datetime
    phrase: SpokenPhrase
    requested_by: Literal["passenger", "trusted_contact"] = "passenger"  # qui a demandé la course

    def to_protocol(self) -> RideProposal:
        """Message `ride_proposal` du contrat actuel (phrase_id et slots : ajout demandé à A)."""
        return RideProposal(
            proposal_id=self.proposal_id,
            pickup=self.pickup,
            dropoff=self.dropoff,
            price_millimes=self.price_millimes,
            eta_min=self.eta_min,
            expires_at=self.expires_at,
            spoken_text=self.phrase.text,
        )


@dataclass(frozen=True)
class QuestionMessage:
    question_id: str
    phrase: SpokenPhrase
    choices: tuple[tuple[str, str], ...]  # (choice_id, libellé)


ProposalOutcome = Literal["accepted", "declined", "expired", "failed", "superseded"]


class ProposalListener(Protocol):
    async def __call__(self, course_id: str, proposal: ProposalMessage, outcome: ProposalOutcome) -> None: ...


class RideBooking(Protocol):
    async def create(self, course_id: str, proposal: ProposalMessage, driver_id: str) -> str: ...

    async def cancel(self, course_id: str, ride_id: str) -> None: ...


class PassengerOutbox(Protocol):
    async def propose(self, course_id: str, proposal: ProposalMessage) -> None: ...

    async def ask(self, course_id: str, question: QuestionMessage) -> None: ...

    async def say(self, course_id: str, phrase: SpokenPhrase) -> None: ...


@dataclass(frozen=True)
class Quote:
    pickup: Place
    dropoff: Place
    km: float
    minutes: float
    estimate: PriceEstimate


class StaticPlaces:
    """Annuaire de lieux en mémoire (démo et tests), en attendant places.json et la recherche de C."""

    def __init__(self, places: Mapping[str, Place]) -> None:
        self._places = dict(places)

    async def get(self, place_id: str) -> Place | None:
        return self._places.get(place_id)


@dataclass(frozen=True)
class StraightLineRoute:
    """Estimation de trajet SANS routage : distance à vol d'oiseau × facteur de détour, vitesse moyenne.

    Hypothèses de démo, non mesurées, à remplacer par OSRM (A). Elles ne servent qu'à alimenter le calcul
    de prix de A ; le prix lui-même reste celui de A.
    """

    detour_factor: float = 1.3
    speed_kmh: float = 25.0

    def estimate(self, origin: Place, destination: Place) -> tuple[float, float]:
        km = haversine_m((origin.lat, origin.lon), (destination.lat, destination.lon)) * self.detour_factor / 1000
        return km, km / self.speed_kmh * 60

    def minutes_for(self, distance_m: float) -> int:
        return max(1, math.ceil(distance_m * self.detour_factor / 1000 / self.speed_kmh * 60))


def _fit_label(label: str) -> str:
    return label if len(label) <= MAX_CHOICE_LABEL else label[: MAX_CHOICE_LABEL - 1] + "…"


# --------------------------------------------------------------------------- #
# Arguments des outils
# --------------------------------------------------------------------------- #


class UnderstandArgs(ToolArgs):
    text: Annotated[str, Field(min_length=1, max_length=500)]


class PlaceArgs(ToolArgs):
    place_id: PlaceId


class NoArgs(ToolArgs):
    pass


class ClarifyArgs(ToolArgs):
    about: Literal["destination", "cancel"]
    place_ids: tuple[PlaceId, ...] = ()

    @model_validator(mode="after")
    def _options(self) -> ClarifyArgs:
        if self.about == "destination" and not 2 <= len(set(self.place_ids)) == len(self.place_ids) <= 3:
            raise ValueError("une question de destination propose 2 ou 3 lieux distincts")
        if self.about == "cancel" and self.place_ids:
            raise ValueError("une question d'annulation ne propose pas de lieu")
        if RESERVED_CHOICE_IDS & set(self.place_ids):
            raise ValueError("identifiant de lieu réservé à un choix fixe")
        return self


class ProposalArgs(ToolArgs):
    proposal_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]


# --------------------------------------------------------------------------- #
# Dossier de la course (côté code)
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class PendingQuestion:
    question_id: str
    about: Literal["destination", "cancel"]
    options: tuple[str, ...]
    expires_at: datetime


@dataclass
class Session:
    proposal: ProposalMessage | None = None
    driver: Driver | None = None  # chauffeur annoncé dans la proposition en attente
    question: PendingQuestion | None = None
    ride_id: str | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class ConciergeToolbox:
    def __init__(
        self,
        *,
        understanding: RequestUnderstanding,
        places: PlaceDirectory,
        positions: PassengerPositions,
        booking: RideBooking,
        outbox: PassengerOutbox,
        drivers: Iterable[Driver] | None = None,
        route: StraightLineRoute | None = None,
        country: str = COUNTRY,
        clock: Callable[[], datetime] = utc_now,
        proposal_ttl_s: float = PROPOSAL_TTL_S,
    ) -> None:
        self.understanding = understanding
        self.places = places
        self.positions = positions
        self.booking = booking
        self.outbox = outbox
        self._drivers = None if drivers is None else tuple(drivers)
        self._route = route or StraightLineRoute()
        self._country = country
        self.clock = clock
        self._ttl = timedelta(seconds=proposal_ttl_s)
        self._question_ttl = timedelta(seconds=QUESTION_TTL_S)
        self._sessions: dict[str, Session] = {}
        # Prévenus quand le passager répond à une proposition (ex. le copilote, pour informer le proche).
        self.proposal_listeners: list[ProposalListener] = []

    def session(self, course_id: str) -> Session:
        return self._sessions.setdefault(course_id, Session())

    async def on_ride_state(self, event: RideStateChangedEvent) -> None:
        """À abonner au bus de A : une course terminée ou annulée libère le passager et sa session."""
        if event.new not in _TERMINAL_STATES:
            return
        session = self._sessions.get(event.ride_id)
        if session is None:
            return
        async with session.lock:
            session.proposal = session.driver = session.question = session.ride_id = None
        self._sessions.pop(event.ride_id, None)

    def register(self, registry: ToolRegistry) -> None:
        for tool in (
            Tool("comprendre_demande", "Pipeline darija de C : intention, lieux candidats, décision.",
                 UnderstandArgs, self._understand, PREPARERS, timeout_s=10.0),
            Tool("search_place", "Retrouve un lieu par son identifiant (libellé et position).",
                 PlaceArgs, self._search_place, PREPARERS),
            Tool("estimate_price", "Prix de la course vers ce lieu, calculé par A.",
                 PlaceArgs, self._estimate_price, PREPARERS),
            Tool("assign_driver", "Chauffeur avec le label d'assistance le plus proche (A).",
                 NoArgs, self._assign_driver, PREPARERS),
            Tool("ask_clarification", "Pose au passager une question fermée du catalogue.",
                 ClarifyArgs, self._ask_clarification, CONCIERGE),
            Tool("propose_ride", "Envoie la proposition de course (prix et chauffeur recalculés) et attend le oui.",
                 PlaceArgs, self._propose_ride, PREPARERS),
            Tool("create_ride", "Commande la course proposée. Exige le oui du passager.",
                 ProposalArgs, self._create_ride, CONCIERGE, timeout_s=CREATE_TIMEOUT_S, sensitive=True),
            Tool("cancel_ride", "Annule la course en cours. Exige le oui du passager.",
                 NoArgs, self._cancel_ride, CONCIERGE, sensitive=True),
        ):
            registry.register(tool)

    # ------------------------------------------------------------------ #
    # Lecture
    # ------------------------------------------------------------------ #

    async def _understand(self, ctx: ToolContext, args: UnderstandArgs) -> Mapping[str, Any]:
        u = await self.understanding.understand(ctx.course_id, args.text)
        return {
            "decision": u.decision,
            "intention": u.intention,
            "lieu_choisi": u.destination_id,  # clé sans « destination » : lisible dans la trace
            "candidats": [{"place_id": c.place_id, "libelle": c.label, "source": c.source,
                           "score_rrf": c.rrf_score} for c in u.candidates],
            "accord": u.agreement,
            "marge": u.margin,
            "raison": u.reason,
            "degrade": u.degraded,
            "tirages": u.extractions,
            "latence_ms": u.latency_ms,
        }

    async def _search_place(self, ctx: ToolContext, args: PlaceArgs) -> Mapping[str, Any]:
        place = await self.places.get(args.place_id)
        if place is None or not place.label:
            return {"trouve": False}
        return {"trouve": True, "libelle": place.label, "lat": place.lat, "lon": place.lon}

    async def _estimate_price(self, ctx: ToolContext, args: PlaceArgs) -> Mapping[str, Any]:
        quote = await self._quote(ctx.course_id, args.place_id)
        if quote is None:
            return {"localise": False}
        return {"localise": True, "prix_millimes": quote.estimate.price, "indicatif": not quote.estimate.confirmed,
                "distance_km": round(quote.km, 2), "duree_min": round(quote.minutes, 1)}

    async def _assign_driver(self, ctx: ToolContext, args: NoArgs) -> Mapping[str, Any]:
        pickup = await self.positions.pickup(ctx.course_id)
        if pickup is None:
            return {"disponible": False, "raison": "passager non localisé"}
        try:
            assignment = assign_driver(pickup, self._drivers)
        except NoDriverAvailable:
            return {"disponible": False, "raison": "aucun chauffeur avec le label d'assistance"}
        return {"disponible": True, "chauffeur_id": assignment.driver.id, "nom": assignment.driver.name,
                "voiture": assignment.driver.car, "attente_min": self._route.minutes_for(assignment.distance_m)}

    # ------------------------------------------------------------------ #
    # Parole au passager (catalogue uniquement)
    # ------------------------------------------------------------------ #

    async def _ask_clarification(self, ctx: ToolContext, args: ClarifyArgs) -> Mapping[str, Any]:
        question_id = f"{CONCIERGE_QUESTION_PREFIX}{uuid.uuid4().hex[:12]}"
        if args.about == "cancel":
            phrase = render("cancel_question")
            choices = (("yes", CHOICE_LABELS["yes"]), ("no", CHOICE_LABELS["no"]))
        else:
            labels = []
            for place_id in args.place_ids:
                place = await self.places.get(place_id)
                if place is None or not place.label:
                    raise ValueError(f"lieu inconnu : {place_id}")
                labels.append(place.label)
            slots = {f"option_{i}": label for i, label in enumerate(labels, start=1)}
            phrase = render(f"clarify_{len(labels)}", **slots)
            choices = (*zip(args.place_ids, map(_fit_label, labels)), ("none", CHOICE_LABELS["none"]))
        session = self.session(ctx.course_id)
        session.question = PendingQuestion(
            question_id, args.about, args.place_ids, self.clock() + self._question_ttl
        )
        await self.outbox.ask(ctx.course_id, QuestionMessage(question_id, phrase, tuple(choices)))
        return {"question_id": question_id, "phrase": phrase.phrase_id, "options": len(choices)}

    async def _propose_ride(self, ctx: ToolContext, args: PlaceArgs) -> Mapping[str, Any]:
        """Tout est recalculé ICI, par le code : le passager entend exactement ce qui sera commandé."""
        quote = await self._quote(ctx.course_id, args.place_id)
        if quote is None:
            return {"propose": False, "raison": "no_location"}
        pickup, dropoff, estimate = quote.pickup, quote.dropoff, quote.estimate
        try:
            assignment = assign_driver(pickup, self._drivers)
        except NoDriverAvailable:  # plus de chauffeur entre la vérification et la proposition
            return {"propose": False, "raison": "no_driver"}
        eta = self._route.minutes_for(assignment.distance_m)
        # Qui demande est fixé par le CODE (l'agent appelant), jamais par un argument : le passager sait toujours
        # si la course vient de lui ou de son proche.
        by_relative = ctx.agent == COPILOT
        base = "ride_proposal_relative" if by_relative else "ride_proposal"
        phrase = render(
            base if estimate.confirmed else f"{base}_indicative",
            lieu=dropoff.label or args.place_id,
            prix=format_price(estimate.price),
            minutes=format_minutes(eta),
        )
        proposal = ProposalMessage(
            proposal_id=f"prop-{uuid.uuid4().hex[:12]}",
            pickup=pickup,
            dropoff=dropoff,
            price_millimes=estimate.price,
            eta_min=eta,
            expires_at=self.clock() + self._ttl,
            phrase=phrase,
            requested_by="trusted_contact" if by_relative else "passenger",
        )
        session = self.session(ctx.course_id)
        session.proposal, session.driver = proposal, assignment.driver
        await self.outbox.propose(ctx.course_id, proposal)
        return {"propose": True, "proposal_id": proposal.proposal_id, "prix_millimes": proposal.price_millimes,
                "attente_min": eta, "phrase": phrase.phrase_id}

    # ------------------------------------------------------------------ #
    # Actions sensibles (le registre a déjà vérifié l'autorisation)
    # ------------------------------------------------------------------ #

    async def _create_ride(self, ctx: ToolContext, args: ProposalArgs) -> Mapping[str, Any]:
        session = self.session(ctx.course_id)
        proposal, driver = session.proposal, session.driver
        if proposal is None or driver is None or proposal.proposal_id != args.proposal_id:
            raise ValueError("aucune proposition en attente avec cet identifiant")
        if self.clock() >= proposal.expires_at:
            raise ValueError("proposition expirée")
        # La proposition est consommée AVANT l'appel : si la réservation échoue ou dépasse le délai, elle a
        # peut-être abouti chez A ; un nouveau « oui » ne doit jamais commander une seconde fois. Côté A,
        # `proposal.proposal_id` sert de clé d'idempotence.
        session.proposal = session.driver = None
        ride_id = await self.booking.create(ctx.course_id, proposal, driver.id)
        session.ride_id = ride_id
        return {"course_creee": ride_id, "chauffeur": driver.name, "prix_millimes": proposal.price_millimes}

    async def _cancel_ride(self, ctx: ToolContext, args: NoArgs) -> Mapping[str, Any]:
        session = self.session(ctx.course_id)
        if session.ride_id is None:
            raise ValueError("aucune course à annuler")
        await self.booking.cancel(ctx.course_id, session.ride_id)
        cancelled, session.ride_id = session.ride_id, None
        return {"course_annulee": cancelled}

    # ------------------------------------------------------------------ #

    async def _quote(self, course_id: str, place_id: str) -> Quote | None:
        pickup = await self.positions.pickup(course_id)
        dropoff = await self.places.get(place_id)
        if pickup is None or dropoff is None:
            return None
        km, minutes = self._route.estimate(pickup, dropoff)
        return Quote(pickup, dropoff, km, minutes, estimate_price(km, minutes, self._country))
