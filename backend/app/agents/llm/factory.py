"""Choix du fournisseur LLM à partir du .env : le SEUL endroit qui connaît les implémentations.

Changer de fournisseur = changer LLM_PROVIDER dans .env et redémarrer. Aucun agent n'est modifié.
Configuration incomplète => échec immédiat au démarrage (jamais de bascule silencieuse vers le faux LLM).
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, model_validator

from .base import LLMClient
from .fake import FakeLLM, final_text
from .gemini import GeminiLLM
from .switch import SwitchedLLM

ProviderName = Literal["fake", "gemini"]

_ENV_NAMES = {
    "provider": "LLM_PROVIDER",
    "api_key": "LLM_API_KEY",
    "model": "LLM_MODEL",
    "timeout_s": "LLM_TIMEOUT_S",
    "max_retries": "LLM_MAX_RETRIES",
}


class LLMConfigError(ValueError):
    """Configuration LLM invalide. Le message ne contient jamais la clé."""


class LLMSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: ProviderName
    api_key: SecretStr | None = None  # SecretStr : masquée dans repr() et dans les journaux
    model: str | None = None
    timeout_s: float = Field(default=8.0, gt=0, le=60)
    max_retries: int = Field(default=1, ge=0, le=3)

    @model_validator(mode="after")
    def _real_provider_needs_key_and_model(self) -> LLMSettings:
        if self.provider != "fake":
            if self.api_key is None:
                raise ValueError("LLM_API_KEY est obligatoire pour ce fournisseur")
            if not self.model:
                raise ValueError("LLM_MODEL est obligatoire pour ce fournisseur")
        return self

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> LLMSettings:
        """Lit les variables LLM_* (os.environ par défaut). Une variable vide compte comme absente."""
        source = os.environ if env is None else env
        values = {field: source.get(name, "").strip() for field, name in _ENV_NAMES.items()}
        try:
            return cls(**{field: value for field, value in values.items() if value})
        except ValidationError as exc:
            # `from None` : l'erreur Pydantic d'origine contient les valeurs reçues, donc la clé.
            raise LLMConfigError(f"Configuration LLM invalide : {_describe(exc)}") from None


def _describe(exc: ValidationError) -> str:
    problems = []
    for error in exc.errors(include_input=False, include_url=False, include_context=False):
        field = error["loc"][0] if error["loc"] else None
        prefix = f"{_ENV_NAMES[field]} : " if field in _ENV_NAMES else ""
        problems.append(prefix + error["msg"])
    return "; ".join(problems)


def _build_fake(settings: LLMSettings) -> LLMClient:
    # Sans script, le faux LLM répond un texte neutre : pratique pour lancer l'appli sans clé.
    # Les tests et la démo de secours fournissent leur propre script.
    return FakeLLM(default=final_text("[LLM factice] réponse par défaut."))


def _build_gemini(settings: LLMSettings) -> LLMClient:
    assert settings.api_key is not None and settings.model is not None  # garanti par le validateur
    return GeminiLLM(
        api_key=settings.api_key.get_secret_value(),
        model=settings.model,
        timeout_s=settings.timeout_s,
        max_retries=settings.max_retries,
    )


_REGISTRY: dict[str, Callable[[LLMSettings], LLMClient]] = {
    "fake": _build_fake,
    "gemini": _build_gemini,
}


def build_llm(settings: LLMSettings) -> LLMClient:
    """Le client du fournisseur, enveloppé par l'interrupteur de démonstration (switch.py : « couper l'IA »)."""
    return SwitchedLLM(_REGISTRY[settings.provider](settings))
