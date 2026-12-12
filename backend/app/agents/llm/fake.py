"""FakeLLM : un « LLM » qui récite des réponses écrites à l'avance.

Sert à tester les agents sans réseau ni clé, et à simuler les pannes (exception scriptée)
ou la lenteur (`Delayed`) pour vérifier le mode dégradé du superviseur.
Il n'invente jamais : script épuisé et pas de réponse par défaut => erreur claire.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Any

from .base import LLMResponse, LLMResponseError, Message, ToolCall, ToolSpec, log_call


@dataclass(frozen=True)
class Delayed:
    """Étape de script : attendre `seconds` puis renvoyer `response` (simule un LLM lent)."""

    seconds: float
    response: LLMResponse


@dataclass(frozen=True)
class FakeCall:
    """Ce que l'agent a envoyé au faux LLM, pour le vérifier dans les tests."""

    messages: tuple[Message, ...]
    tools: tuple[ToolSpec, ...]


ScriptStep = LLMResponse | Delayed | Exception


def tool_call(name: str, *, reasoning: str | None = None, **arguments: Any) -> LLMResponse:
    """Étape de script : le LLM demande l'outil `name` avec ces arguments."""
    return LLMResponse(
        tool_calls=(ToolCall(id=f"fake-{name}", name=name, arguments=arguments),),
        reasoning=reasoning,
    )


def final_text(text: str) -> LLMResponse:
    """Étape de script : le LLM donne sa réponse finale."""
    return LLMResponse(text=text)


class FakeLLM:
    provider = "fake"

    def __init__(
        self,
        script: Iterable[ScriptStep] = (),
        *,
        default: LLMResponse | None = None,
        model: str = "fake-scripted",
    ) -> None:
        self.model = model
        self._script: deque[ScriptStep] = deque(script)
        self._default = default
        self.calls: list[FakeCall] = []

    async def chat(self, messages: Sequence[Message], tools: Sequence[ToolSpec] = ()) -> LLMResponse:
        self.calls.append(FakeCall(messages=tuple(messages), tools=tuple(tools)))
        started = time.perf_counter()
        step = self._next_step()
        if isinstance(step, Exception):
            raise step
        if isinstance(step, Delayed):
            await asyncio.sleep(step.seconds)
            step = step.response
        response = replace(
            step,
            provider=self.provider,
            model=self.model,
            latency_ms=(time.perf_counter() - started) * 1000,
        )
        log_call(response)
        return response

    def _next_step(self) -> ScriptStep:
        if self._script:
            return self._script.popleft()
        if self._default is not None:
            return self._default
        raise LLMResponseError("FakeLLM : script épuisé (ajoutez une étape ou une réponse par défaut)")
