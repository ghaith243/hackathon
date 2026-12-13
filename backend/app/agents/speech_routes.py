"""Route POST /speech : l'appli demande l'audio darija d'une phrase du catalogue fermé.

Corps : {"phrase_id": "...", "slots": {...}} (les mêmes `phrase_id` et `slots` que le message `spoken`).
Réponses : 200 audio/wav ; 404 phrase inconnue ; 422 valeurs refusées ; 503 pas d'audio à temps (le téléphone
dit alors la phrase avec sa propre voix). Aucun texte libre n'est accepté : la route ne peut pas servir à faire
dire n'importe quoi à Rafik, ni à consommer le quota Gemini avec des textes arbitraires.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .phrases import MAX_SLOT_CHARS, PHRASES, PhraseError
from .phrases_darija import CHOICE_LABELS_DARIJA, CHOICE_PREFIX
from .speech import SpeechService, SpeechUnavailable

MAX_SLOTS = 8
MAX_SLOTS_JSON = 2000


class SpeechRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    phrase_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
    slots: Annotated[dict[str, Annotated[str, Field(max_length=MAX_SLOT_CHARS)]], Field(max_length=MAX_SLOTS)] = {}


def _known(phrase_id: str) -> bool:
    if phrase_id.startswith(CHOICE_PREFIX):
        return phrase_id[len(CHOICE_PREFIX):] in CHOICE_LABELS_DARIJA
    return phrase_id in PHRASES


def speech_router(service: Callable[[], SpeechService | None]) -> APIRouter:
    router = APIRouter()

    @router.get("/speech", response_class=Response)
    async def speech_by_url(
        phrase_id: Annotated[str, Query(max_length=64)],
        slots: Annotated[str, Query(max_length=MAX_SLOTS_JSON)] = "{}",
    ) -> Response:
        """Même chose en GET, pour qu'un lecteur audio joue l'adresse directement (slots : objet JSON)."""
        try:
            request = SpeechRequest(phrase_id=phrase_id, slots=json.loads(slots))
        except (ValueError, ValidationError) as exc:
            raise HTTPException(status_code=422, detail="paramètres refusés") from exc
        return await speech(request)

    @router.post("/speech", response_class=Response)
    async def speech(request: SpeechRequest) -> Response:
        if not _known(request.phrase_id):
            raise HTTPException(status_code=404, detail="phrase inconnue du catalogue")
        active = service()
        if active is None:
            raise HTTPException(status_code=503, detail="voix darija désactivée (RAFIK_TTS_ENGINE)")
        try:
            audio = await active.audio(request.phrase_id, request.slots)
        except PhraseError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except SpeechUnavailable:
            raise HTTPException(status_code=503, detail="voix darija indisponible") from None
        return Response(audio, media_type="audio/wav", headers={"Cache-Control": "private, max-age=86400"})

    return router
