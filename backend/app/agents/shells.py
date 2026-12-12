"""Agents « coquilles » : en attendant les vrais agents, chacun appelle le LLM une fois et écrit une trace.

Ils ont la même interface que les futurs agents (`name`, `async handle(job)`) : les remplacer
ne touchera pas à l'orchestrateur. Le contenu de l'entrée (texte du passager, position) n'est
envoyé ni au LLM ni à la trace : seulement son type.
"""

from __future__ import annotations

from .journal import AgentName
from .llm.base import LLMClient, LLMError, Message
from .orchestrator import Job
from .trace import TraceEmitter

SHELL_AGENTS: tuple[AgentName, ...] = ("concierge", "guardian", "last_meter", "trusted_copilot")
MAX_REPLY_CHARS = 200


class ShellAgent:
    def __init__(self, name: AgentName, llm: LLMClient, trace: TraceEmitter) -> None:
        self.name = name
        self._llm = llm
        self._trace = trace

    async def handle(self, job: Job) -> None:
        try:
            response = await self._llm.chat(
                [
                    Message.system(f"Tu es l'agent {self.name} de Rafik (coquille de test). Réponds en une phrase."),
                    Message.user(f"Entrée reçue : {job.kind}"),
                ]
            )
            reply = (response.text or "appel d'outil proposé")[:MAX_REPLY_CHARS]
        except LLMError as exc:
            reply = f"LLM indisponible ({type(exc).__name__})"  # la coquille ne plante pas
        await self._trace.decision(job.course_id, self.name, "shell", f"{job.kind} reçu ; LLM : {reply}")


def build_shells(llm: LLMClient, trace: TraceEmitter) -> dict[AgentName, ShellAgent]:
    return {name: ShellAgent(name, llm, trace) for name in SHELL_AGENTS}
