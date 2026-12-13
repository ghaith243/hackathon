"""Assemblage des services C à partir des réglages du backend."""

import os
from collections.abc import Mapping

from app.agents.llm.factory import LLMSettings, build_llm

from .candidates import CandidateSearch, DenseIndex, load_places
from .pipeline import DarijaPipeline
from .stt.gemini_stt import GeminiSTT
from .stt.groq_stt import GroqSTT


def load_gateway(env: Mapping[str, str]):
    if env.get("LLM_PROVIDER") == "gemini":
        return build_llm(LLMSettings.from_env(env))
    return None


def build_stt(env: Mapping[str, str], gateway):
    selected = env.get("RAFIK_STT_ENGINE", "").strip().lower()
    if selected in {"", "off"}:
        return None
    if selected == "gemini":
        if gateway is None:
            raise ValueError("RAFIK_STT_ENGINE=gemini nécessite LLM_PROVIDER=gemini.")
        return GeminiSTT(gateway)
    if selected == "groq":
        key = env.get("GROQ_API_KEY", "").strip()
        if not key:
            raise ValueError("GROQ_API_KEY est requis pour RAFIK_STT_ENGINE=groq.")
        return GroqSTT(key, env.get("RAFIK_GROQ_STT_MODEL", "").strip() or "whisper-large-v3-turbo")
    raise ValueError("RAFIK_STT_ENGINE doit valoir off, gemini ou groq.")


def build_pipeline(gateway, env: Mapping[str, str] = os.environ, *, favorites=None, geocode=None) -> DarijaPipeline:
    places = load_places()
    model = env.get("RAFIK_EMBEDDING_MODEL", "").strip()
    dense = DenseIndex(places, model) if model else None
    search = CandidateSearch(places, dense=dense, favorites=favorites, geocode=geocode)
    threshold = float(env.get("RAFIK_NLU_MARGIN", "").strip() or 0.0003)
    if not 0 <= threshold <= 1:
        raise ValueError("RAFIK_NLU_MARGIN doit être compris entre 0 et 1.")
    return DarijaPipeline(search, gateway, margin_threshold=threshold)
