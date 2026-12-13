"""Interface des moteurs et validation du fichier avant tout appel distant."""

import asyncio
import io
import math
import subprocess
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Protocol

from pydantic import BaseModel, Field

MAX_AUDIO_BYTES = 4 * 1024 * 1024
MAX_AUDIO_SECONDS = 30
FORMATS = {"m4a", "wav", "webm", "mp3"}
FALLBACK = "La transcription a échoué. Utilise le clavier ou tes favoris."


class AudioError(Exception):
    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


class Transcription(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    confidence: float | None = Field(default=None, ge=0, le=1)


class SpeechToText(Protocol):
    async def transcribe(self, audio_bytes: bytes, langue: str) -> Transcription: ...


def _command(argv: list[str]) -> bytes:
    try:
        return subprocess.run(argv, check=True, capture_output=True, timeout=8).stdout
    except FileNotFoundError as exc:
        raise AudioError(FALLBACK, 503) from exc
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        raise AudioError("Fichier audio illisible. Utilise le clavier ou tes favoris.") from None


def _decode(audio: bytes, extension: str) -> bytes:
    with TemporaryDirectory(prefix="rafik-audio-") as directory:
        source = Path(directory) / f"clip.{extension}"
        source.write_bytes(audio)
        duration_text = _command(["ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
                                  "-show_entries", "format=duration", "-of", "csv=p=0", str(source)])
        # MediaRecorder peut produire un WebM sans durée dans son en-tête.
        # Dans ce cas, le décodage borné et le compteur PCM contrôlent la durée.
        if extension != "webm" or duration_text.strip() not in {b"N/A", b""}:
            try:
                duration = float(duration_text.strip())
            except ValueError:
                raise AudioError("La durée de l’audio est illisible.") from None
            if not math.isfinite(duration) or duration <= 0:
                raise AudioError("La durée de l’audio est illisible.")
            if duration > MAX_AUDIO_SECONDS:
                raise AudioError("L’enregistrement est limité à 30 secondes.", 413)
        # Sortie fichier : le WAV reçoit ainsi une taille PCM réelle dans son en-tête.
        output = Path(directory) / "decoded.wav"
        _command(["ffmpeg", "-y", "-v", "error", "-nostdin", "-protocol_whitelist", "file,pipe",
                  "-i", str(source), "-map", "0:a:0", "-t", "31", "-ac", "1", "-ar", "16000",
                  "-c:a", "pcm_s16le", str(output)])
        wav = output.read_bytes()
        with wave.open(io.BytesIO(wav), "rb") as decoded:
            frames = decoded.getnframes()
        if frames > 16000 * MAX_AUDIO_SECONDS:
            raise AudioError("L'enregistrement est limité à 30 secondes.", 413)
        if not frames:
            raise AudioError("L'enregistrement est vide.")
        return wav


async def transcribe_audio(engine: SpeechToText, audio: bytes, extension: str, langue: str) -> Transcription:
    if not audio:
        raise AudioError("L'enregistrement est vide.")
    if len(audio) > MAX_AUDIO_BYTES:
        raise AudioError("Le fichier audio dépasse 4 Mio.", 413)
    if extension not in FORMATS:
        raise AudioError("Format audio non pris en charge.", 415)
    wav = await asyncio.to_thread(_decode, audio, extension)
    return await engine.transcribe(wav, langue)
