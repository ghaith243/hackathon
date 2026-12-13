"""Concierge vocal : transforme une demande du passager en course commandée, JAMAIS sans son « oui ».

Politique DÉTERMINISTE, sans LLM propre : l'intelligence est le pipeline darija de C (comprendre_demande),
qui fait le seul appel LLM logique de la demande et prend la décision en code (propose / clarify / no_ride /
reformulate). Le concierge applique cette décision avec ses outils, tous journalisés et tracés.

Trois règles de sûreté, tenues par le CODE :
1. `create_ride` exige une autorisation fabriquée ici, à partir d'un `ride_confirm` accepté qui correspond à
   la proposition EN ATTENTE, non expirée ; le registre la consomme (usage unique).
2. Toute nouvelle demande, tout refus, toute négation efface la proposition en attente : un « oui » ne vaut
   que pour la dernière proposition entendue.
3. Le passager n'entend que des phrases du catalogue (phrases.py) ; jamais de silence.
"""

from __future__ import annotations

import functools
import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from .concierge_tools import ConciergeToolbox, ProposalMessage, ProposalOutcome, Session
from .journal import Authorization
from .llm.base import ToolCall
from .orchestrator import Job
from .phrases import format_minutes, render
from .tools import ToolContext, ToolOutcome, ToolRegistry
from .trace import TraceEmitter

logger = logging.getLogger("rafik.concierge")

MAX_OPTIONS = 3
OFF_TOPIC_INTENTIONS = frozenset({"ask_info", "other"})

ToolCaller = Callable[..., Awaitable[ToolOutcome]]  # (outil, raison, **arguments) -> résultat


async def prepare_proposal(call: ToolCaller, session: Session, place_id: str) -> str | None:
    """Vérifie le lieu, le prix et le chauffeur, puis envoie la proposition au passager et attend son « oui ».

    Partagé par le concierge et le copilote du proche. Retourne None si la proposition est partie, sinon
    l'identifiant de la phrase (catalogue) qui dit pourquoi. Ne commande JAMAIS rien."""
    if session.ride_id is not None:
        return "ride_already_active"
    found = await call("search_place", "Vérifier le lieu choisi.", place_id=place_id)
    if not found.ok or not found.observation["result"]["trouve"]:
        return "reformulate"  # un lieu absent de l'annuaire n'est jamais proposé
    price = await call("estimate_price", "Prix calculé par A.", place_id=place_id)
    if not price.ok:
        return "service_unavailable"
    if not price.observation["result"]["localise"]:
        return "no_location"
    driver = await call("assign_driver", "Chauffeur avec label le plus proche (A).")
    if not driver.ok or not driver.observation["result"]["disponible"]:
        return "no_driver"
    proposal = await call("propose_ride", "Proposer et attendre le oui.", place_id=place_id)
    if not proposal.ok:
        return "service_unavailable"
    if not proposal.observation["result"]["propose"]:
        return proposal.observation["result"]["raison"]  # no_driver ou no_location
    return None


class Concierge:
    name = "concierge"

    def __init__(self, *, registry: ToolRegistry, toolbox: ConciergeToolbox, trace: TraceEmitter) -> None:
        self.toolbox = toolbox
        self._registry = registry
        self._trace = trace

    @property
    def registry(self) -> ToolRegistry:
        """Registre des outils du concierge. Le copilote du proche DOIT utiliser le même : il prépare la course avec
        ces outils (droits par agent : il n'a jamais `create_ride`), et ses propositions vivent dans la même session."""
        return self._registry

    async def handle(self, job: Job) -> None:
        ctx = ToolContext(course_id=job.course_id, agent="concierge")
        if job.sender_role != "passenger":
            await self._trace.decision(ctx.course_id, "concierge", "ignored", f"{job.kind} : pas le passager")
            return
        session = self.toolbox.session(ctx.course_id)
        # Un seul traitement à la fois par course : une confirmation ne croise jamais une nouvelle demande.
        async with session.lock:
            try:
                if job.kind == "user_request":
                    await self._on_request(ctx, session, job.payload)
                elif job.kind == "ride_confirm":
                    await self._on_confirm(ctx, session, job.payload)
                elif job.kind == "passenger_answer":
                    await self._on_answer(ctx, session, job.payload)
                else:
                    await self._trace.decision(ctx.course_id, "concierge", "ignored", job.kind)
            except Exception:
                logger.exception("concierge en échec (course %s, %s)", ctx.course_id, job.kind)
                await self._say_safely(ctx, "service_unavailable")

    # ------------------------------------------------------------------ #
    # Demande
    # ------------------------------------------------------------------ #

    async def _on_request(self, ctx: ToolContext, session: Session, message: Any) -> None:
        replaced = session.proposal
        session.proposal = session.driver = session.question = None  # une nouvelle demande remplace tout
        if replaced is not None:
            await self._notify(ctx, replaced, "superseded")  # le proche apprend que sa proposition ne vaut plus
        text = getattr(message, "text", None)
        if not text:
            await self._trace.decision(ctx.course_id, "concierge", "voice", "voix non transcrite (C-01 à brancher)")
            await self._say(ctx, "reformulate")
            return
        outcome = await self._call(ctx, "comprendre_demande", "Comprendre la demande (pipeline de C).", text=text)
        if not outcome.ok:
            await self._say(ctx, "service_unavailable")
            return
        u = outcome.observation["result"]
        await self._trace.decision(ctx.course_id, "concierge", "understood",
                                   f"décision {u['decision']}, intention {u['intention']} : {u['raison']}")
        await self._apply(ctx, session, u)

    async def _apply(self, ctx: ToolContext, session: Session, u: Mapping[str, Any]) -> None:
        """Applique la décision de C. L'intention prime : on n'annule ni ne bavarde sur une décision de lieu."""
        if u["intention"] == "cancel":
            await self._offer_cancel(ctx, session)
        elif u["intention"] in OFF_TOPIC_INTENTIONS:
            await self._say(ctx, "off_topic")
        elif u["decision"] == "no_ride":
            await self._say(ctx, "nothing_ordered")
        elif u["decision"] == "propose" and u["lieu_choisi"]:
            await self._propose(ctx, session, u["lieu_choisi"])
        elif u["decision"] == "clarify":
            await self._clarify(ctx, session, [c["place_id"] for c in u["candidats"]][:MAX_OPTIONS])
        else:
            await self._say(ctx, "reformulate")

    async def _clarify(self, ctx: ToolContext, session: Session, place_ids: list[str]) -> None:
        if len(place_ids) == 1:  # un seul candidat : la proposition elle-même demande le « oui »
            await self._propose(ctx, session, place_ids[0])
            return
        if not place_ids:
            await self._say(ctx, "reformulate")
            return
        outcome = await self._call(ctx, "ask_clarification", "Demande ambiguë : 2 ou 3 options.",
                                   about="destination", place_ids=place_ids)
        if not outcome.ok:
            await self._say(ctx, "reformulate")

    async def _propose(self, ctx: ToolContext, session: Session, place_id: str) -> None:
        reason = await prepare_proposal(functools.partial(self._call, ctx), session, place_id)
        if reason is not None:
            await self._say(ctx, reason)

    # ------------------------------------------------------------------ #
    # Confirmation : seul chemin vers create_ride
    # ------------------------------------------------------------------ #

    async def _on_confirm(self, ctx: ToolContext, session: Session, message: Any) -> None:
        proposal, driver = session.proposal, session.driver
        session.question = None  # le passager agit sur la proposition : une question ouverte ne vaut plus
        if proposal is None or driver is None:
            await self._trace.decision(ctx.course_id, "concierge", "confirm_refused", "aucune proposition en attente")
            await self._say(ctx, "ride_already_active" if session.ride_id else "proposal_expired")
            return
        if proposal.proposal_id != message.proposal_id:
            # « oui » à une ancienne proposition : on relit celle qui est en cours, sans rien commander.
            await self._trace.decision(ctx.course_id, "concierge", "confirm_refused", "ancienne proposition")
            await self.toolbox.outbox.propose(ctx.course_id, proposal)
            return
        if self.toolbox.clock() >= proposal.expires_at:
            session.proposal = session.driver = None
            await self._say(ctx, "proposal_expired")
            await self._notify(ctx, proposal, "expired")
            return
        if not message.accepted:
            session.proposal = session.driver = None
            await self._say(ctx, "ride_declined")
            await self._notify(ctx, proposal, "declined")
            return
        yes = Authorization.confirmation(
            course_id=ctx.course_id, tool="create_ride", by="passenger", reference=proposal.proposal_id
        )
        outcome = await self._call(ctx, "create_ride", "Le passager a dit oui à cette proposition.",
                                   authorization=yes, proposal_id=proposal.proposal_id)
        if not outcome.ok:
            await self._say(ctx, "service_unavailable")
            await self._notify(ctx, proposal, "failed")
            return
        await self._say(ctx, "ride_confirmed", chauffeur=driver.name, minutes=format_minutes(proposal.eta_min),
                        voiture=driver.car)
        await self._notify(ctx, proposal, "accepted")

    async def _notify(self, ctx: ToolContext, proposal: ProposalMessage, outcome: ProposalOutcome) -> None:
        """Réponse du passager à une proposition : prévient les abonnés (le copilote informe alors le proche).
        Après la parole au passager : un abonné lent ou en panne ne le fait jamais attendre."""
        for listener in list(self.toolbox.proposal_listeners):
            try:
                await listener(ctx.course_id, proposal, outcome)
            except Exception:
                logger.exception("abonné en échec (course %s, %s)", ctx.course_id, outcome)

    # ------------------------------------------------------------------ #
    # Réponses aux questions (précision, annulation)
    # ------------------------------------------------------------------ #

    async def _on_answer(self, ctx: ToolContext, session: Session, message: Any) -> None:
        question = session.question
        if question is None or question.question_id != message.question_id:
            await self._trace.decision(ctx.course_id, "concierge", "answer_refused", "question close")
            await self._say(ctx, "question_closed")
            return
        session.question = None  # une question ne reçoit qu'une réponse
        if self.toolbox.clock() >= question.expires_at:
            await self._say(ctx, "question_closed")
            return
        choice = message.choice_id
        if question.about == "cancel" and choice == "yes":
            await self._cancel(ctx, question.question_id)
        elif question.about == "cancel":
            await self._say(ctx, "cancel_kept")  # « non » ou réponse inattendue : on ne touche à rien
        elif choice in question.options:
            await self._propose(ctx, session, choice)
        else:
            await self._say(ctx, "reformulate")

    async def _offer_cancel(self, ctx: ToolContext, session: Session) -> None:
        if session.ride_id is None:
            await self._say(ctx, "nothing_to_cancel")
            return
        outcome = await self._call(ctx, "ask_clarification", "Le passager veut annuler : demander son oui.",
                                   about="cancel")
        if not outcome.ok:
            await self._say(ctx, "service_unavailable")

    async def _cancel(self, ctx: ToolContext, question_id: str) -> None:
        yes = Authorization.confirmation(
            course_id=ctx.course_id, tool="cancel_ride", by="passenger", reference=question_id
        )
        outcome = await self._call(ctx, "cancel_ride", "Le passager a confirmé l'annulation.", authorization=yes)
        await self._say(ctx, "ride_cancelled" if outcome.ok else "service_unavailable")

    # ------------------------------------------------------------------ #

    async def _call(
        self, ctx: ToolContext, tool: str, reason: str, *, authorization: Authorization | None = None, **args: Any
    ) -> ToolOutcome:
        call = ToolCall(id=f"{tool}-{uuid.uuid4().hex[:8]}", name=tool, arguments=args)
        return await self._registry.execute(
            ctx, call, reason=reason, authorization=authorization,
            speak_reason=False,  # au passager, seules les phrases du catalogue
        )

    async def _say_safely(self, ctx: ToolContext, phrase_id: str) -> None:
        """Dernier recours : si même l'envoi échoue, on le crie dans les journaux du serveur."""
        try:
            await self._say(ctx, phrase_id)
        except Exception:
            logger.critical("PASSAGER SANS RÉPONSE (course %s, %s)", ctx.course_id, phrase_id, exc_info=True)

    async def _say(self, ctx: ToolContext, phrase_id: str, **slots: str) -> None:
        phrase = render(phrase_id, **slots)
        await self.toolbox.outbox.say(ctx.course_id, phrase)
        await self._trace.decision(ctx.course_id, "concierge", "say", f"{phrase_id} : {phrase.text}")
