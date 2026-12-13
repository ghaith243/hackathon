"""Trois tirages via la passerelle de B, validés individuellement."""

import asyncio
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, ValidationError

from app.agents.llm.base import LLMError, LLMResponse, Message

from .candidates import Candidate
from .normalize import DATA, NormalizedRequest

Intention = Literal["book_ride", "cancel", "ask_info", "other"]
SAMPLES = 3
_PROMPT = (Path(__file__).with_name("prompts") / "extract.md").read_text(encoding="utf-8")
_EXAMPLES = json.loads((DATA / "prompt_examples.json").read_text(encoding="utf-8"))


class Extraction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    intention: Intention
    destination_id: str | None
    heure: str | None
    manque: list[str]


class StructuredGateway(Protocol):
    async def generate_json(
        self, messages: Sequence[Message], schema: Mapping[str, Any], *, n: int, temperature: float
    ) -> Sequence[str | None]: ...


async def extract(
    gateway: StructuredGateway, request: NormalizedRequest, candidates: Sequence[Candidate],
) -> tuple[Extraction | None, ...]:
    ids = [candidate.place_id for candidate in candidates]
    allowed = set(ids)
    schema = Extraction.model_json_schema()
    schema["properties"]["destination_id"] = {
        "anyOf": [{"type": "string", "enum": ids}, {"type": "null"}] if ids else [{"type": "null"}]
    }
    messages = [
        Message.system(_PROMPT),
        Message.user(json.dumps({
            "exemples": _EXAMPLES,
            "texte_brut": request.raw,
            "texte_arabe": request.normalized_ar,
            "texte_latin": request.normalized_latin,
            "mots_cles": request.keywords_fr,
            "indice_horaire": request.time_hint,
            "candidats": [{"place_id": c.place_id, "libelle": c.label} for c in candidates],
        }, ensure_ascii=False)),
    ]
    generate = getattr(gateway, "generate_json", None)
    if generate:
        responses = await generate(messages, schema, n=SAMPLES, temperature=0.2)
    else:
        # FakeLLM de B implémente chat() et sert à tester le pipeline sans fournisseur.
        messages.append(Message.user(json.dumps(schema)))
        turns = await asyncio.gather(*(gateway.chat(messages) for _ in range(SAMPLES)), return_exceptions=True)
        for turn in turns:
            if isinstance(turn, BaseException) and not isinstance(turn, LLMError):
                raise turn
        if all(isinstance(turn, LLMError) for turn in turns):
            raise turns[0]
        responses = [turn.text if isinstance(turn, LLMResponse) else None for turn in turns]
    draws = []
    for raw in responses[:SAMPLES]:
        if raw is None:
            draws.append(None)
            continue
        try:
            draw = Extraction.model_validate_json(raw)
        except ValidationError:
            draws.append(None)
        else:
            draws.append(draw if draw.destination_id is None or draw.destination_id in allowed else None)
    return tuple((draws + [None] * SAMPLES)[:SAMPLES])
