"""Whisper hébergé par Groq, repris du prototype DerjaVoice-Web."""

import httpx

from .base import FALLBACK, AudioError, Transcription

_URL = "https://api.groq.com/openai/v1/audio/transcriptions"


class GroqSTT:
    def __init__(self, key: str, model: str):
        self._key = key
        self.model = model

    async def transcribe(self, audio_bytes: bytes, langue: str) -> Transcription:
        # En mode ar-TN, laisser la détection automatique gérer le code-switching.
        data = {"model": self.model, "temperature": "0", "response_format": "json"}
        if langue.lower().startswith("fr"):
            data["language"] = "fr"
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                response = await client.post(
                    _URL, headers={"Authorization": f"Bearer {self._key}"},
                    files={"file": ("clip.wav", audio_bytes, "audio/wav")}, data=data,
                )
                response.raise_for_status()
                text = response.json()["text"].strip()
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise AudioError(FALLBACK, 503) from exc
        if not text or len(text) > 500:
            raise AudioError(FALLBACK)
        return Transcription(text=text)
