"""Passerelle LLM : contrat commun à tous les fournisseurs (pattern Strategy).

Les agents ne connaissent que ce module. Le fournisseur réel (Gemini, faux LLM de test…)
est choisi une seule fois, par la factory, à partir du fichier .env.

Règle du projet : la sûreté ne dépend jamais du LLM. Toute panne remonte en `LLMError`,
un seul type à attraper pour basculer en mode dégradé.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from pydantic import BaseModel

logger = logging.getLogger("rafik.llm")

Role = Literal["system", "user", "assistant", "tool"]


# --------------------------------------------------------------------------- #
# Erreurs : une seule famille, LLMError
# --------------------------------------------------------------------------- #


class LLMError(Exception):
    """Toute panne de la passerelle LLM. Attraper ce type suffit pour passer en mode dégradé."""

    def __init__(self, message: str = "", *, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class LLMTimeoutError(LLMError):
    """Le délai maximal est dépassé (toutes tentatives comprises)."""


class LLMUnavailableError(LLMError):
    """Fournisseur injoignable ou surchargé, même après la nouvelle tentative."""


class LLMResponseError(LLMError):
    """Requête refusée ou réponse inexploitable (vide, bloquée, appel de fonction mal formé)."""


# --------------------------------------------------------------------------- #
# Données échangées (immuables)
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ToolSpec:
    """Un outil proposé au LLM : nom, description, schéma JSON des arguments."""

    name: str
    description: str
    parameters: Mapping[str, Any]

    @classmethod
    def from_model(cls, name: str, description: str, model: type[BaseModel]) -> ToolSpec:
        """Le schéma vient du modèle Pydantic qui validera aussi les arguments : une seule source."""
        return cls(name=name, description=description, parameters=model.model_json_schema())


@dataclass(frozen=True)
class ToolCall:
    """Un appel d'outil demandé par le LLM.

    `provider_data` garde, sans les interpréter, les champs que le fournisseur exige de recevoir
    à nouveau au tour suivant (chez Gemini : l'id d'origine et la signature de pensée).
    """

    id: str
    name: str
    arguments: Mapping[str, Any]
    provider_data: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Message:
    role: Role
    content: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call: ToolCall | None = None  # pour role="tool" : l'appel auquel on répond
    result: Mapping[str, Any] | None = None  # pour role="tool" : le résultat de l'outil

    @classmethod
    def system(cls, text: str) -> Message:
        return cls(role="system", content=text)

    @classmethod
    def user(cls, text: str) -> Message:
        return cls(role="user", content=text)

    @classmethod
    def assistant(cls, text: str) -> Message:
        return cls(role="assistant", content=text)

    @classmethod
    def assistant_tool_calls(cls, calls: Sequence[ToolCall], reasoning: str | None = None) -> Message:
        return cls(role="assistant", content=reasoning or "", tool_calls=tuple(calls))

    @classmethod
    def tool_result(cls, call: ToolCall, result: Mapping[str, Any]) -> Message:
        return cls(role="tool", tool_call=call, result=dict(result))


@dataclass(frozen=True)
class Usage:
    """Jetons consommés. None = le fournisseur ne l'a pas donné (on n'estime jamais à sa place)."""

    input_tokens: int | None = None
    output_tokens: int | None = None

    def plus(self, other: Usage) -> Usage:
        """Somme de deux appels, pour le coût d'une course. Inconnu + quoi que ce soit = inconnu."""
        return Usage(
            input_tokens=_add_known(self.input_tokens, other.input_tokens),
            output_tokens=_add_known(self.output_tokens, other.output_tokens),
        )


def _add_known(a: int | None, b: int | None) -> int | None:
    return None if a is None or b is None else a + b


@dataclass(frozen=True)
class LLMResponse:
    """Réponse d'un appel : SOIT un texte final, SOIT des appels d'outils (jamais les deux, jamais rien).

    `reasoning` : texte éventuel accompagnant des appels d'outils (la « pensée » de la trace ReAct).
    """

    text: str | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    reasoning: str | None = None
    usage: Usage = Usage()
    latency_ms: float = 0.0
    provider: str = ""
    model: str = ""

    def __post_init__(self) -> None:
        has_text = bool(self.text)
        has_calls = bool(self.tool_calls)
        if has_text == has_calls:
            raise ValueError("Une réponse contient soit un texte final, soit des appels d'outils")

    @property
    def is_final(self) -> bool:
        return not self.tool_calls

    def to_message(self) -> Message:
        """Le message à ajouter à l'historique avant le tour suivant."""
        if self.is_final:
            return Message.assistant(self.text or "")
        return Message.assistant_tool_calls(self.tool_calls, self.reasoning)


# --------------------------------------------------------------------------- #
# Le contrat (Strategy)
# --------------------------------------------------------------------------- #


class LLMClient(Protocol):
    provider: str
    model: str

    async def chat(self, messages: Sequence[Message], tools: Sequence[ToolSpec] = ()) -> LLMResponse:
        """Un tour de conversation. Lève une `LLMError` en cas de panne, jamais autre chose."""
        ...


def log_call(response: LLMResponse) -> None:
    """Mesures d'un appel (durée, jetons) pour estimer le coût par course. Jamais le contenu."""
    logger.info(
        "llm provider=%s model=%s latency_ms=%.0f input_tokens=%s output_tokens=%s tool_calls=%d",
        response.provider,
        response.model,
        response.latency_ms,
        response.usage.input_tokens,
        response.usage.output_tokens,
        len(response.tool_calls),
    )
