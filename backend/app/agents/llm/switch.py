"""Interrupteur de démonstration : « couper l'IA » pour montrer la règle d'or devant le jury.

Tous les clients LLM sortent de `build_llm` (factory.py), qui les enveloppe ici. IA coupée : chaque appel qui DÉCIDE
(`chat`, `generate_json`) lève `LLMUnavailableError`, exactement comme une vraie panne du fournisseur. Le reste du
système réagit alors seul : le superviseur de sûreté passe en mode dégradé (phrases préenregistrées et minuteries), la
compréhension darija retombe sur les règles. Rien n'est simulé côté sûreté.

La transcription de la voix (`transcribe_audio`) n'est PAS coupée : c'est l'oreille, pas une décision ; la passagère
peut toujours parler pendant la démonstration.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

from .base import LLMClient, LLMResponse, LLMUnavailableError, Message, ToolSpec

logger = logging.getLogger("rafik.llm.switch")


class AISwitch:
    """État partagé par tous les clients du processus (un seul serveur de démo)."""

    def __init__(self) -> None:
        self._on = True

    @property
    def on(self) -> bool:
        return self._on

    def set(self, on: bool) -> None:
        if on != self._on:
            logger.warning("démo : IA %s", "rallumée" if on else "COUPÉE (mode dégradé attendu)")
        self._on = on


AI_SWITCH = AISwitch()


class SwitchedLLM:
    """Enveloppe d'un client LLM : même interface, mais refuse de décider quand l'IA est coupée."""

    def __init__(self, inner: LLMClient, switch: AISwitch = AI_SWITCH) -> None:
        self._inner = inner
        self._switch = switch
        self.provider = inner.provider
        self.model = inner.model

    @property
    def wrapped(self) -> LLMClient:
        return self._inner

    def _check(self) -> None:
        if not self._switch.on:
            raise LLMUnavailableError("IA coupée pour la démonstration")

    async def chat(self, messages: Sequence[Message], tools: Sequence[ToolSpec] = ()) -> LLMResponse:
        self._check()
        return await self._inner.chat(messages, tools)

    async def generate_json(self, *args: Any, **kwargs: Any) -> Any:
        self._check()
        return await self._inner.generate_json(*args, **kwargs)  # type: ignore[attr-defined]

    def __getattr__(self, name: str) -> Any:
        # transcribe_audio, aclose… : transmis tels quels au client réel.
        return getattr(self._inner, name)
