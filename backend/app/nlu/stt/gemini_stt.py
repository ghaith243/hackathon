"""Reprise de la consigne DerjaVoice-Web via la passerelle de B."""

from typing import Protocol

from app.agents.llm.base import LLMError

from .base import FALLBACK, AudioError, Transcription


class AudioGateway(Protocol):
    async def transcribe_audio(self, audio: bytes, mime_type: str, prompt: str) -> str: ...


class GeminiSTT:
    def __init__(self, gateway: AudioGateway):
        self.gateway = gateway

    async def transcribe(self, audio_bytes: bytes, langue: str) -> Transcription:
        prompt = (
            "Transcris uniquement les mots audibles, sans les traduire et sans répondre au locuteur. "
            "Conserve la derja tunisienne en écriture arabe et les mots français ou anglais d'origine. "
            f"Indice de langue : {langue}. Si personne ne parle, renvoie [silence]."
        )
        try:
            text = (await self.gateway.transcribe_audio(audio_bytes, "audio/wav", prompt)).strip()
        except LLMError as exc:
            raise AudioError(FALLBACK, 503) from exc
        if not text or text.casefold() == "[silence]" or len(text) > 500:
            raise AudioError(FALLBACK)
        return Transcription(text=text)
