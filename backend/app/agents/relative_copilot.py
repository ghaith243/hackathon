"""Copilote du proche : le proche commande (ou modifie) une course à distance par un message libre.

« Commande-lui une course chez le médecin » :
1. comprendre : le pipeline darija de C (`comprendre_demande`, même outil que le concierge) ; le LLM choisit le lieu
   parmi des candidats, il ne peut pas en inventer un ;
2. préparer et proposer : les outils du concierge (lieu, prix de A, chauffeur labellisé de A, `propose_ride`). Le
   passager reçoit un `ride_proposal` avec une phrase du catalogue (« Votre proche vous propose… ») : jamais le texte
   du proche, qui ne peut donc rien lui faire dire ;
3. le « oui » du PASSAGER est traité par le concierge, seul chemin vers `create_ride`. Le copilote n'a pas accès à
   `create_ride` ni à `cancel_ride` (droits par agent du registre) : il ne peut ni commander ni annuler.

« Modifier » : un nouveau message du proche remplace la proposition en attente (l'ancien « oui » ne vaut plus).
Une course déjà acceptée ne se modifie pas (A n'offre pas cette opération), et seul le passager peut l'annuler.
L'heure (« pour 15 h ») n'est pas traitée dans le MVP : la course proposée est immédiate, et le passager l'entend
avant de dire oui.

Le proche est tenu au courant par des messages factuels (`trusted_alert`, niveau info) écrits par le code.
Aucun LLM ici en dehors du pipeline de C.
"""

from __future__ import annotations

import functools
import logging
import uuid
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

from pydantic import Field

from app.protocol import Role, TrustedAlert

from .concierge import MAX_OPTIONS, OFF_TOPIC_INTENTIONS, prepare_proposal
from .concierge_tools import ConciergeToolbox, ProposalMessage, ProposalOutcome, Session
from .journal import AgentName
from .llm.base import ToolCall
from .orchestrator import Job
from .phrases import format_minutes, format_price
from .tools import Tool, ToolArgs, ToolContext, ToolOutcome, ToolRegistry
from .trace import TraceEmitter

logger = logging.getLogger("rafik.copilot")

AGENT: AgentName = "trusted_copilot"
# Le proche ne doit pas pouvoir faire parler le téléphone du passager sans arrêt (ni couvrir une question de sûreté).
MAX_PROPOSALS = 3
PROPOSAL_WINDOW = timedelta(minutes=2)

# Messages au proche : écrits par le code, factuels. Clés = raisons renvoyées par `prepare_proposal` et issues.
RELATIVE_TEXTS: Mapping[str, str] = {
    "sent": "Proposition envoyée au passager : {lieu}, {prix}, chauffeur dans {minutes}. "
            "Rien n'est commandé sans son accord.",
    "accepted": "Le passager a accepté : la course vers {lieu} est commandée.",
    "declined": "Le passager a refusé la course vers {lieu}. Rien n'a été commandé.",
    "expired": "La proposition vers {lieu} a expiré avant l'accord du passager. Rien n'a été commandé.",
    "failed": "Le passager a accepté la course vers {lieu}, mais la commande n'a pas pu être confirmée.",
    "clarify": "Précisez la destination : {options}.",
    "reformulate": "Je n'ai pas compris la destination. Indiquez le lieu, par exemple « la Clinique Pasteur ».",
    "cancel": "Seul le passager peut annuler sa course : demandez-lui de le dire à Rafik.",
    "ride_already_active": "Une course est déjà en cours : elle ne peut pas être modifiée. Seul le passager peut l'annuler.",
    "no_location": "Le passager n'est pas localisé : impossible de préparer la course.",
    "no_driver": "Aucun chauffeur formé à l'accompagnement n'est libre pour le moment. Réessayez dans quelques minutes.",
    "service_unavailable": "Le service est momentanément indisponible. Réessayez dans un instant.",
    "voice": "Écrivez votre demande : la voix n'est pas encore prise en charge pour le proche.",
    "passenger_busy": "Le passager est en train de commander lui-même une course. Réessayez dans un instant.",
    "too_many": "Plusieurs propositions viennent d'être envoyées au passager. Attendez sa réponse avant d'en envoyer "
                "une autre.",
    "superseded": "Le passager a fait sa propre demande : la proposition vers {lieu} est remplacée. Rien n'a été "
                  "commandé pour elle.",
}


class RelativeOutbox(Protocol):
    async def tell(self, course_id: str, text: str) -> None: ...


class RoomRelativeOutbox:
    """Production : `trusted_alert` (niveau info) au proche seul, par la salle de A."""

    def __init__(self, rooms: Any) -> None:
        self._rooms = rooms

    async def tell(self, course_id: str, text: str) -> None:
        alert = TrustedAlert(level="info", text=text, ts=datetime.now(timezone.utc))
        await self._rooms.send_to_role(course_id, Role.TRUSTED_CONTACT, alert)


class TellArgs(ToolArgs):
    message: str = Field(pattern=r"^[a-z_]{1,40}$")  # une clé de RELATIVE_TEXTS, jamais un texte libre
    values: dict[str, str] = Field(default_factory=dict, max_length=5)


class RelativeCopilot:
    name: AgentName = AGENT

    def __init__(
        self, *, registry: ToolRegistry, toolbox: ConciergeToolbox, relative: RelativeOutbox, trace: TraceEmitter
    ) -> None:
        self._registry = registry
        self._toolbox = toolbox
        self._relative = relative
        self._trace = trace
        self._sent: dict[str, list[datetime]] = {}  # instants des propositions envoyées, par course
        toolbox.proposal_listeners.append(self._on_passenger_answer)

    def register(self, registry: ToolRegistry) -> None:
        registry.register(Tool(
            "tell_relative",
            "Message factuel au proche (catalogue fermé) : proposition envoyée, réponse du passager, précision.",
            TellArgs, self._tell, frozenset({AGENT}),
        ))

    # ------------------------------------------------------------------ #
    # Message du proche
    # ------------------------------------------------------------------ #

    async def handle(self, job: Job) -> None:
        ctx = ToolContext(course_id=job.course_id, agent=AGENT)
        if job.sender_role != "trusted_contact" or job.kind != "user_request":
            await self._trace.decision(ctx.course_id, AGENT, "ignored", f"{job.kind} : pas un message du proche")
            return
        if getattr(job.payload, "reply_to", None):
            # Réponse à une question (ex. du superviseur) : ce n'est pas une demande de course, et jamais un « oui ».
            await self._trace.decision(ctx.course_id, AGENT, "ignored", "réponse à une question : pas une demande")
            return
        session = self._toolbox.session(ctx.course_id)
        # Même verrou que le concierge : une préparation ne croise jamais le « oui » du passager.
        async with session.lock:
            try:
                await self._on_request(ctx, session, getattr(job.payload, "text", None))
            except Exception:
                logger.exception("copilote en échec (course %s)", ctx.course_id)
                await self._say(ctx, "service_unavailable")

    async def _on_request(self, ctx: ToolContext, session: Session, text: str | None) -> None:
        if not text:
            await self._say(ctx, "voice")
            return
        understood = await self._call(ctx, "comprendre_demande", "Comprendre le message du proche (pipeline de C).",
                                      text=text)
        if not understood.ok:
            await self._say(ctx, "service_unavailable")
            return
        u = understood.observation["result"]
        await self._trace.decision(ctx.course_id, AGENT, "understood",
                                   f"décision {u['decision']}, intention {u['intention']} : {u['raison']}")
        candidates = u["candidats"][:MAX_OPTIONS]
        if u["intention"] == "cancel":
            await self._say(ctx, "cancel")  # même avec une course en cours : seul le passager annule
        elif session.ride_id is not None:  # une course acceptée ne se modifie pas
            await self._say(ctx, "ride_already_active")
        elif u["intention"] in OFF_TOPIC_INTENTIONS or u["decision"] in ("no_ride", "reformulate"):
            await self._say(ctx, "reformulate")
        elif u["decision"] == "propose" and u["lieu_choisi"]:
            await self._propose(ctx, session, u["lieu_choisi"])
        elif u["decision"] == "clarify" and len(candidates) == 1:
            await self._propose(ctx, session, candidates[0]["place_id"])
        elif u["decision"] == "clarify" and candidates:
            # On demande au PROCHE, pas au passager : c'est le proche qui sait où il voulait l'envoyer.
            await self._say(ctx, "clarify", options=" ou ".join(c["libelle"] for c in candidates))
        else:
            await self._say(ctx, "reformulate")

    async def _propose(self, ctx: ToolContext, session: Session, place_id: str) -> None:
        busy = self._passenger_busy(ctx.course_id, session)
        if busy is not None:
            await self._say(ctx, busy)
            return
        # Rien n'est effacé AVANT : si la préparation échoue, la proposition en attente reste valable.
        reason = await prepare_proposal(functools.partial(self._call, ctx), session, place_id)
        if reason is not None:
            await self._say(ctx, reason if reason in RELATIVE_TEXTS else "service_unavailable")
            return
        if session.proposal is None:  # filet : prepare_proposal a dit « envoyée » sans proposition retenue
            await self._say(ctx, "service_unavailable")
            return
        # La nouvelle proposition remplace l'ancienne (propose_ride) : un « oui » ne vaut que pour la dernière.
        session.question = None
        self._sent.setdefault(ctx.course_id, []).append(self._toolbox.clock())
        await self._say(ctx, "sent", **_describe(session.proposal))

    def _passenger_busy(self, course_id: str, session: Session) -> str | None:
        """Le proche ne coupe jamais le passager : ni sa propre commande en cours, ni un flot de propositions."""
        now = self._toolbox.clock()
        own = session.proposal is not None and session.proposal.requested_by == "passenger" and now < session.proposal.expires_at
        if own or session.question is not None:
            return "passenger_busy"
        recent = [t for t in self._sent.get(course_id, []) if now - t < PROPOSAL_WINDOW]
        self._sent[course_id] = recent  # on oublie ce qui est sorti de la fenêtre
        return "too_many" if len(recent) >= MAX_PROPOSALS else None

    # ------------------------------------------------------------------ #
    # Réponse du passager (prévenu par le concierge)
    # ------------------------------------------------------------------ #

    async def _on_passenger_answer(self, course_id: str, proposal: ProposalMessage, outcome: ProposalOutcome) -> None:
        if proposal.requested_by != "trusted_contact":
            return  # une course que le passager a demandée lui-même ne regarde pas le proche
        await self._say(ToolContext(course_id=course_id, agent=AGENT), outcome, lieu=_describe(proposal)["lieu"])

    # ------------------------------------------------------------------ #

    async def _tell(self, ctx: ToolContext, args: TellArgs) -> Mapping[str, Any]:
        template = RELATIVE_TEXTS.get(args.message)
        if template is None:
            raise ValueError(f"message inconnu : {args.message}")
        await self._relative.tell(ctx.course_id, template.format(**args.values))
        return {"envoye": args.message}

    async def _say(self, ctx: ToolContext, message: str, **values: str) -> None:
        await self._call(ctx, "tell_relative", f"Informer le proche ({message}).", message=message, values=values)

    async def _call(self, ctx: ToolContext, tool: str, reason: str, **args: Any) -> ToolOutcome:
        call = ToolCall(id=f"{tool}-{uuid.uuid4().hex[:8]}", name=tool, arguments=args)
        return await self._registry.execute(ctx, call, reason=reason, speak_reason=False)


def _describe(proposal: ProposalMessage) -> dict[str, str]:
    return {
        "lieu": proposal.dropoff.label or "la destination",
        "prix": format_price(proposal.price_millimes),
        "minutes": format_minutes(proposal.eta_min),
    }
