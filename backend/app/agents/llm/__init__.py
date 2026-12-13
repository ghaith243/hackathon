"""Passerelle LLM (pattern Strategy). Les agents importent depuis ici, jamais un fournisseur précis."""

from .base import (
    LLMClient,
    LLMError,
    LLMResponse,
    LLMResponseError,
    LLMTimeoutError,
    LLMUnavailableError,
    Message,
    ToolCall,
    ToolSpec,
    Usage,
)
from .factory import LLMConfigError, LLMSettings, build_llm

__all__ = [
    "LLMClient",
    "LLMConfigError",
    "LLMError",
    "LLMResponse",
    "LLMResponseError",
    "LLMSettings",
    "LLMTimeoutError",
    "LLMUnavailableError",
    "Message",
    "ToolCall",
    "ToolSpec",
    "Usage",
    "build_llm",
]
