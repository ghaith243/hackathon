"""Passerelle d'outils validés : le SEUL chemin par lequel un agent agit sur le monde.

Le LLM propose un appel d'outil (nom + arguments JSON). Le registre dispose, toujours dans cet ordre :
  1. outil connu ?            sinon -> unknown_tool
  2. agent autorisé ?         sinon -> forbidden     (droits par agent)
  3. arguments valides ?      sinon -> invalid_args  (Pydantic ; l'erreur revient au LLM pour qu'il corrige)
  4. outil sensible ?         sans autorisation (confirmation humaine ou règle) -> blocked
  5. exécution avec délai     panne -> failed, délai dépassé -> timeout
Chaque cas est inscrit au journal et envoyé à la trace. AUCUN cas ne lève d'exception vers l'agent :
tout devient une observation, la boucle de l'agent et le superviseur gardent la main.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from .journal import AgentName, Authorization, DecisionJournal, JournalEntry, Status, ToolCommand, to_jsonable
from .llm.base import Message, ToolCall, ToolSpec
from .trace import TraceEmitter

logger = logging.getLogger("rafik.tools")

# Outils qui touchent des humains ou engagent de l'argent : jamais sur la seule décision du LLM.
# Noms français de CLAUDE.md et noms anglais du gardien (ceux de l'exemple agent_trace du contrat).
SENSITIVE_TOOLS = frozenset(
    {
        "commander", "alerter_proche", "alerter_assistance",
        "alert_relative", "alert_operator", "create_ride", "cancel_ride",
    }
)
DEFAULT_TOOL_TIMEOUT_S = 3.0


class ToolArgs(BaseModel):
    """Base obligatoire des arguments d'outil : champ inconnu refusé, valeurs figées après validation."""

    model_config = ConfigDict(extra="forbid", frozen=True)


@dataclass(frozen=True)
class ToolContext:
    """Qui appelle, pour quelle course. Fourni par le code de l'agent, jamais par le LLM."""

    course_id: str
    agent: AgentName


ToolFn = Callable[[ToolContext, Any], Awaitable[Mapping[str, Any]]]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str  # lue par le LLM : dire quand utiliser l'outil et ce qu'il renvoie
    args_model: type[ToolArgs]
    fn: ToolFn
    allowed_agents: frozenset[AgentName]
    timeout_s: float = DEFAULT_TOOL_TIMEOUT_S
    sensitive: bool = False  # s'ajoute à SENSITIVE_TOOLS (on ne peut pas en retirer un outil)

    def spec(self) -> ToolSpec:
        return ToolSpec.from_model(self.name, self.description, self.args_model)


@dataclass(frozen=True)
class ToolOutcome:
    """Ce que l'agent reçoit en retour : à renvoyer tel quel au LLM via `to_message()`."""

    call: ToolCall
    status: Status
    observation: Mapping[str, Any]

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    def to_message(self) -> Message:
        return Message.tool_result(self.call, self.observation)


class ToolRegistry:
    def __init__(self, *, journal: DecisionJournal, trace: TraceEmitter) -> None:
        self._journal = journal
        self._trace = trace
        self._tools: dict[str, Tool] = {}
        self._used_authorizations: set[str] = set()  # une autorisation ne sert qu'une fois

    # ------------------------------------------------------------------ #
    # Enregistrement et exposition au LLM
    # ------------------------------------------------------------------ #

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"Outil déjà enregistré : {tool.name}")
        if not (isinstance(tool.args_model, type) and issubclass(tool.args_model, ToolArgs)):
            raise TypeError(f"{tool.name} : args_model doit hériter de ToolArgs (champs inconnus refusés)")
        self._tools[tool.name] = tool

    def is_sensitive(self, name: str) -> bool:
        tool = self._tools.get(name)
        return name in SENSITIVE_TOOLS or (tool is not None and tool.sensitive)

    def _authorizes(self, authorization: Authorization | None, ctx: ToolContext, tool: str) -> bool:
        """Une autorisation vaut pour SA course, SON outil, et une seule fois."""
        return (
            authorization is not None
            and authorization.course_id == ctx.course_id
            and authorization.tool == tool
            and authorization.id not in self._used_authorizations
        )

    def specs(self, agent: AgentName) -> tuple[ToolSpec, ...]:
        """Les outils que CET agent a le droit de voir : on ne montre pas au LLM ce qu'il ne peut pas utiliser."""
        return tuple(t.spec() for t in self._tools.values() if agent in t.allowed_agents)

    # ------------------------------------------------------------------ #
    # Exécution
    # ------------------------------------------------------------------ #

    async def execute(
        self,
        ctx: ToolContext,
        call: ToolCall,
        *,
        reason: str | None,
        authorization: Authorization | None = None,
        speak_reason: bool = True,
    ) -> ToolOutcome:
        """`speak_reason=False` : la raison va au journal mais n'est pas envoyée au passager
        (le gardien ne parle au passager que par tell_passenger, pour rester calme)."""
        command = ToolCommand(
            course_id=ctx.course_id,
            agent=ctx.agent,
            tool=call.name,
            arguments=dict(call.arguments),
            reason=reason,
            call_id=call.id,
        )
        if reason and speak_reason:
            await self._trace.thought(ctx.course_id, ctx.agent, reason)
        await self._trace.action(ctx.course_id, ctx.agent, call.name, command.arguments)

        started = time.perf_counter()
        checked = self._check(ctx, call, authorization)  # synchrone : rien ne peut l'interrompre
        if isinstance(checked, _Refused):
            status, result, used = checked.status, checked.result, None
        else:
            used = checked.authorization
            try:
                status, result = await self._call(ctx, checked.tool, checked.args)
            except asyncio.CancelledError:
                # Annulé de l'extérieur (ex. le superviseur coupe l'avis du gardien) : inscrit au journal,
                # puis l'annulation continue de se propager — on ne l'avale jamais.
                self._record(command, "cancelled", {"message": "appel annulé"}, used, started)
                raise

        self._record(command, status, result, used, started)
        # Copie distincte de celle du journal : modifier l'observation ne réécrit pas l'historique.
        observation = {"status": status, ("result" if status == "ok" else "error"): to_jsonable(result)}
        await self._trace.observation(ctx.course_id, ctx.agent, call.name, observation)
        return ToolOutcome(call=call, status=status, observation=observation)

    def _record(
        self,
        command: ToolCommand,
        status: Status,
        result: Mapping[str, Any],
        authorization: Authorization | None,
        started: float,
    ) -> None:
        self._journal.record(
            JournalEntry(
                command=command,
                status=status,
                result=to_jsonable(result),  # instantané : aucun objet partagé avec l'outil ou le LLM
                authorization=authorization,
                duration_ms=(time.perf_counter() - started) * 1000,
            )
        )

    def _check(self, ctx: ToolContext, call: ToolCall, authorization: Authorization | None) -> _Ready | _Refused:
        """Étapes 1 à 4 : outil connu, droit de l'agent, arguments, autorisation des outils sensibles."""
        tool = self._tools.get(call.name)
        if tool is None:
            return _Refused("unknown_tool", {
                "message": f"Outil inconnu : {call.name}",
                "outils_disponibles": [s.name for s in self.specs(ctx.agent)],
            })
        if ctx.agent not in tool.allowed_agents:
            return _Refused("forbidden", {"message": f"L'agent {ctx.agent} n'a pas le droit d'utiliser {tool.name}"})

        try:
            args = tool.args_model.model_validate(dict(call.arguments))
        except ValidationError as exc:
            return _Refused("invalid_args", {
                "message": "Arguments invalides, corrige-les puis réessaie",
                "details": _problems(exc),
            })

        if not self.is_sensitive(tool.name):
            return _Ready(tool, args, None)
        if authorization is None or not self._authorizes(authorization, ctx, tool.name):
            return _Refused("blocked", {
                "message": f"{tool.name} est une action sensible : il faut d'abord la confirmation "
                "du passager ou une règle de sûreté. Demande la confirmation, n'exécute pas."
            })
        # Consommée AVANT l'exécution : même si l'outil plante ou dépasse son délai, pas de rejeu.
        self._used_authorizations.add(authorization.id)
        return _Ready(tool, args, authorization)

    async def _call(self, ctx: ToolContext, tool: Tool, args: ToolArgs) -> tuple[Status, dict[str, Any]]:
        """Étape 5 : exécution avec délai. Toute erreur devient un statut, jamais une exception."""
        try:
            result = await asyncio.wait_for(tool.fn(ctx, args), timeout=tool.timeout_s)
        except asyncio.TimeoutError:
            return "timeout", {
                "message": f"{tool.name} n'a pas répondu en {tool.timeout_s} s. Résultat inconnu : "
                "l'action a peut-être eu lieu. Vérifie l'état avant de réessayer."
            }
        except Exception:
            # Détail complet dans les logs serveur ; le LLM ne reçoit pas les messages internes.
            logger.exception("outil %s en échec (course %s)", tool.name, ctx.course_id)
            return "failed", {"message": f"{tool.name} a échoué"}
        if not isinstance(result, Mapping):
            logger.error("outil %s : résultat %s au lieu d'un dict", tool.name, type(result).__name__)
            return "failed", {"message": f"{tool.name} a renvoyé un résultat invalide"}
        return "ok", dict(result)


@dataclass(frozen=True)
class _Ready:
    tool: Tool
    args: ToolArgs
    authorization: Authorization | None  # consommée par cet appel


@dataclass(frozen=True)
class _Refused:
    status: Status
    result: dict[str, Any]


def _problems(exc: ValidationError) -> list[dict[str, str]]:
    # include_input=False : on ne renvoie jamais la valeur reçue (elle peut contenir n'importe quoi).
    return [
        {"champ": ".".join(str(p) for p in err["loc"]) or "(racine)", "probleme": err["msg"]}
        for err in exc.errors(include_input=False, include_url=False, include_context=False)
    ]
