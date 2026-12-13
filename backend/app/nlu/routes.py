"""Entrée REST voix pour le passager Expo."""

from collections.abc import Awaitable, Callable
from pathlib import PurePath
from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, Path, UploadFile

from app.protocol import UserRequest

from .stt.base import FALLBACK, MAX_AUDIO_BYTES, AudioError, SpeechToText, Transcription, transcribe_audio

Dispatch = Callable[[str, str, UserRequest], Awaitable[None]]


def voice_router(engine: Callable[[], SpeechToText | None], dispatch: Dispatch) -> APIRouter:
    router = APIRouter()

    @router.post("/rides/{ride_id}/voice")
    async def voice(
        ride_id: Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,64}$")],
        audio: Annotated[UploadFile, File()],
        langue: Annotated[str, Form(pattern=r"^[A-Za-z]{2,3}(?:-[A-Za-z]{2})?$")] = "ar-TN",
        reply_to: Annotated[str | None, Form(pattern=r"^[A-Za-z0-9_-]{1,64}$")] = None,
    ) -> Transcription:
        try:
            active = engine()
            if active is None:
                raise AudioError(FALLBACK, 503)
            extension = PurePath(audio.filename or "").suffix.removeprefix(".").lower()
            transcript = await transcribe_audio(active, await audio.read(MAX_AUDIO_BYTES + 1), extension, langue)
        except AudioError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from None
        finally:
            await audio.close()
        await dispatch(ride_id, "passenger", UserRequest(
            modality="text", text=transcript.text, lang_hint=langue, reply_to=reply_to,
        ))
        return transcript

    return router
