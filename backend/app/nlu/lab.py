"""Banc d'essai local, lancé indépendamment du serveur des courses."""

import base64
import os
from contextlib import asynccontextmanager
from pathlib import Path
from time import perf_counter
from typing import Annotated, Literal

import httpx
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.agents.llm.base import LLMError, LLMTimeoutError, LLMUnavailableError, Message

from .config import build_stt, load_gateway
from .stt.base import MAX_AUDIO_BYTES, AudioError, transcribe_audio


@asynccontextmanager
async def lifespan(app: FastAPI):
    gateway = load_gateway(os.environ)
    try:
        app.state.gateway = gateway
        app.state.engines = {
            name: build_stt({**os.environ, "RAFIK_STT_ENGINE": name}, gateway)
            for name, configured in (
                ("gemini", gateway is not None),
                ("groq", bool(os.getenv("GROQ_API_KEY", "").strip())),
            )
            if configured
        }
        yield
    finally:
        if gateway is not None:
            await gateway.aclose()


app = FastAPI(title="Rafik · Tests darija", lifespan=lifespan)


def describe_error(cause: BaseException | None, engine: str, fallback: str) -> str:
    if isinstance(cause, FileNotFoundError):
        return "FFmpeg ou FFprobe est introuvable dans le PATH du serveur."
    if isinstance(cause, (LLMTimeoutError, httpx.TimeoutException)):
        return f"{engine} n’a pas répondu avant la limite de temps."
    if isinstance(cause, LLMError) and cause.status_code is not None:
        return f"{engine} a renvoyé HTTP {cause.status_code}."
    if isinstance(cause, httpx.HTTPStatusError):
        return f"{engine} a renvoyé HTTP {cause.response.status_code}."
    if isinstance(cause, (LLMUnavailableError, httpx.TransportError)):
        return f"Impossible de joindre {engine}. Vérifie la connexion du serveur."
    if cause is not None:
        return f"Appel à {engine} impossible ou réponse inexploitable ({type(cause).__name__})."
    return fallback


@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(Path(__file__).with_name("lab.html"))


@app.get("/api/settings")
async def settings():
    return {
        "engines": {name: getattr(engine, "model", None) or app.state.gateway.model
                    for name, engine in app.state.engines.items()},
        "analysis_model": app.state.gateway.model if app.state.gateway is not None else None,
    }


@app.post("/api/transcribe")
async def transcribe(
    audio: Annotated[UploadFile, File()],
    engine: Annotated[Literal["gemini", "groq"], Form()],
    langue: Annotated[str, Form(pattern=r"^[A-Za-z]{2,3}(?:-[A-Za-z]{2})?$")] = "ar-TN",
):
    started = perf_counter()
    try:
        active = app.state.engines.get(engine)
        if active is None:
            raise HTTPException(503, detail=f"Le moteur {engine} n’est pas configuré dans le fichier .env.")
        extension = Path(audio.filename or "").suffix.lstrip(".").lower()
        result = await transcribe_audio(active, await audio.read(MAX_AUDIO_BYTES + 1), extension, langue)
    except AudioError as exc:
        raise HTTPException(exc.status, detail=describe_error(exc.__cause__, engine, str(exc))) from None
    finally:
        await audio.close()
    return {**result.model_dump(), "latency_ms": round((perf_counter() - started) * 1000)}


class TextTrial(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    text: str = Field(min_length=1, max_length=500)


class RideAnalysis(BaseModel):
    intention: str
    etapes: list[str]
    reponse_ar: str = Field(max_length=500)
    reponse_fr: str = Field(max_length=500)


@app.post("/api/understand")
async def understand(trial: TextTrial):
    gateway = app.state.gateway
    if gateway is None:
        raise HTTPException(503, detail="Gemini n'est pas configuré dans le fichier .env.")
    started = perf_counter()
    try:
        (raw,) = await gateway.generate_json([
            Message.system(
                "Analyse une demande de mobilité en darija tunisienne ou en français. "
                "Indique l'intention et liste les étapes en français dans l'ordre demandé, y compris les arrêts, "
                "l'attente et la reprise. Préserve les noms de lieux prononcés et les durées explicites. "
                "Si un détail important est ambigu, demande confirmation. Formule la même réponse courte "
                "en darija écrite en arabe (reponse_ar) et en français (reponse_fr), sans dire qu'une course a été réservée."
            ),
            Message.user(trial.text),
        ], RideAnalysis.model_json_schema(), n=1)
        result = RideAnalysis.model_validate_json(raw)
    except LLMError as exc:
        raise HTTPException(503, detail=describe_error(exc, "Gemini", "Analyse indisponible.")) from None
    except ValidationError:
        raise HTTPException(502, detail="Gemini a renvoyé une analyse illisible.") from None
    return {**result.model_dump(), "latency_ms": round((perf_counter() - started) * 1000)}


class SpeechTrial(TextTrial):
    language: Literal["ar", "fr"] = "ar"


@app.post("/api/speech", response_class=Response)
async def speech(trial: SpeechTrial):
    api_key = os.getenv("LLM_API_KEY", "").strip()
    if not api_key:
        raise HTTPException(503, detail="Configure LLM_API_KEY pour la synthèse Gemini.")
    style = (
        "Speak naturally with a Tunisian Arabic accent. Read the text verbatim, preserving French place names."
        if trial.language == "ar" else "Read verbatim in clear conversational French."
    )
    body = {
        "model": os.getenv("RAFIK_TTS_MODEL", "").strip() or "gemini-3.8-flash-tts",
        "input": [{"type": "user_input", "content": [{
            "type": "text", "text": trial.text,
            "annotations": [{"type": "speech_metadata", "style": style}],
        }]}],
        "response_format": {"type": "audio"},
        "generation_config": {"speech_config": [{"voice": "Kore"}]},
        "store": False,
    }
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            result = await client.post(
                "https://generativelanguage.googleapis.com/v1beta/interactions",
                headers={"x-goog-api-key": api_key}, json=body,
            )
            result.raise_for_status()
            for step in result.json().get("steps", []):
                if step.get("type") != "model_output":
                    continue
                for part in step.get("content", []):
                    if part.get("type") != "audio" or not part.get("data"):
                        continue
                    audio = base64.b64decode(part["data"], validate=True)
                    if audio[:4] == b"RIFF" and audio[8:12] == b"WAVE":
                        return Response(audio, media_type="audio/wav")
    except httpx.HTTPError as exc:
        raise HTTPException(503, detail=describe_error(exc, "Gemini TTS", "Synthèse indisponible.")) from None
    except (ValueError, TypeError, AttributeError):
        pass
    raise HTTPException(502, detail="Gemini TTS n’a pas renvoyé un fichier WAV lisible.")
