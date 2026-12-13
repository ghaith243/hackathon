"""Synthèse vocale Gemini (API Interactions, REST via httpx) : un texte darija → un fichier WAV.

Ce module ne fait QUE prononcer : le texte vient toujours du catalogue fermé (phrases_darija.py), jamais du LLM.

Format : documentation « speech generation » de l'API Gemini (consultée le 13/12/2026), le même que le banc
d'essai de C (app/nlu/lab.py, /api/speech). POST /v1beta/interactions, clé dans l'en-tête `x-goog-api-key` ;
l'audio est dans steps[type=model_output].content[type=audio].data (base64), WAV 24 kHz mono 16 bits par défaut.
Si le format change, seuls `_request_body` et `_extract_audio` sont à ajuster.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import io
import wave
from typing import Any

import httpx

from .base import LLMError, LLMResponseError, LLMTimeoutError, LLMUnavailableError

DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_MODEL = "gemini-3.8-flash-tts"
DEFAULT_VOICE = "Kore"
# Même consigne que le banc d'essai de C, plus le rythme : on guide une personne aveugle.
DEFAULT_STYLE = (
    "Speak naturally with a Tunisian Arabic accent, calm, warm and clearly articulated, at a slow pace. "
    "Read the text verbatim, preserving French place names."
)
SAMPLE_RATE = 24_000
UNAVAILABLE_STATUS = frozenset({408, 429, 500, 502, 503, 504})


class GeminiSpeech:
    def __init__(
        self,
        *,
        api_key: str,
        model: str = DEFAULT_MODEL,
        voice: str = DEFAULT_VOICE,
        style: str = DEFAULT_STYLE,
        timeout_s: float = 20.0,
        base_url: str = DEFAULT_BASE_URL,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.model, self.voice, self.style = model, voice, style
        self._timeout_s = timeout_s
        # La clé voyage dans un en-tête, jamais dans l'URL (les URL finissent dans les journaux).
        self._client = httpx.AsyncClient(
            base_url=base_url, headers={"x-goog-api-key": api_key}, timeout=timeout_s, transport=transport,
        )

    async def synthesize(self, text: str) -> bytes:
        """WAV prêt à jouer. Ne lève QUE des LLMError (le service de voix passe alors la main au téléphone)."""
        try:
            return await asyncio.wait_for(self._synthesize(text), timeout=self._timeout_s)
        except asyncio.TimeoutError:
            raise LLMTimeoutError(f"Gemini TTS n'a pas répondu en {self._timeout_s} s") from None
        except LLMError:
            raise
        except Exception as exc:  # filet : CancelledError (BaseException) passe toujours
            raise LLMError(f"Erreur inattendue de la synthèse Gemini ({type(exc).__name__})") from None

    async def _synthesize(self, text: str) -> bytes:
        try:
            response = await self._client.post("/interactions", json=self._request_body(text))
        except httpx.TransportError as exc:
            raise LLMUnavailableError(f"Gemini TTS injoignable ({type(exc).__name__})") from None
        if response.status_code in UNAVAILABLE_STATUS:
            raise LLMUnavailableError(f"Gemini TTS indisponible : HTTP {response.status_code}",
                                      status_code=response.status_code)
        if response.is_error:
            raise LLMResponseError(f"Gemini TTS a refusé la requête : HTTP {response.status_code}",
                                   status_code=response.status_code)
        try:
            return _as_wav(_extract_audio(response.json()))
        except (ValueError, KeyError, TypeError, AttributeError, binascii.Error) as exc:
            raise LLMResponseError(f"Réponse Gemini TTS sans audio exploitable ({type(exc).__name__})") from None

    def _request_body(self, text: str) -> dict[str, Any]:
        return {
            "model": self.model,
            "input": [{"type": "user_input", "content": [{
                "type": "text", "text": text,
                "annotations": [{"type": "speech_metadata", "style": self.style}],
            }]}],
            "response_format": {"type": "audio"},
            "generation_config": {"speech_config": [{"voice": self.voice}]},
            "store": False,  # rien n'est gardé chez le fournisseur
        }

    async def aclose(self) -> None:
        await self._client.aclose()


def _extract_audio(data: dict[str, Any]) -> bytes:
    """Dernier bloc audio de la sortie du modèle (base64)."""
    chunks = [
        part["data"]
        for step in data["steps"] if step.get("type") == "model_output"
        for part in step.get("content", []) if part.get("type") == "audio" and part.get("data")
    ]
    if not chunks:
        raise ValueError("aucun audio dans la réponse")
    return base64.b64decode(chunks[-1], validate=True)


def _as_wav(audio: bytes) -> bytes:
    """Un WAV tel quel ; du PCM brut (16 bits, 24 kHz, mono) reçoit un en-tête WAV pour être jouable."""
    if audio[:4] == b"RIFF" and audio[8:12] == b"WAVE":
        return audio
    if not audio:
        raise ValueError("audio vide")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        out.writeframes(audio)
    return buffer.getvalue()
