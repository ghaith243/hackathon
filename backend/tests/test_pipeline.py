import asyncio
import json
from pathlib import Path

import httpx

from app.agents.llm.base import LLMUnavailableError
from app.agents.llm.fake import FakeLLM, final_text
from app.agents.llm.gemini import GeminiLLM
from app.nlu.candidates import CandidateSearch, load_places
from app.nlu.pipeline import DarijaPipeline
from app.nlu.stt.gemini_stt import GeminiSTT


def reply(place_id, intention="book_ride"):
    return final_text(json.dumps({"intention": intention, "destination_id": place_id, "heure": None, "manque": []}))


def test_decisions_and_rejection():
    async def run():
        search = CandidateSearch(load_places())
        fake = FakeLLM(default=reply("pasteur"))
        pipe = DarijaPipeline(search, fake)
        result = await pipe.run("test", "nheb nemchi à la clinique Pasteur")
        assert result.decision == "propose" and result.agreement == "3/3"
        assert result.destination_id == "pasteur"
        assert (await pipe.understand("test", "clinique Pasteur")).extractions[0]["destination_id"] == "pasteur"

        result = await pipe.run("test", "ma n7ebch nemchi à la clinique Pasteur")
        assert result.decision == "no_ride"
        unknown = DarijaPipeline(search, FakeLLM(default=reply("inconnu")))
        assert (await unknown.run("test", "la clinique")).extractions == (None, None, None)

        differ = FakeLLM(script=[reply("pasteur"), reply("taoufik"), reply("pasteur")])
        result = await DarijaPipeline(search, differ).run("test", "nheb nemchi lel 3iyada")
        assert result.decision == "clarify" and result.agreement == "2/3"

        offline = FakeLLM(script=[LLMUnavailableError("indisponible") for _ in range(3)])
        result = await DarijaPipeline(search, offline).run("test", "nheb nemchi lel 3iyada")
        assert result.decision == "clarify" and result.degraded

    asyncio.run(run())


def test_corpus_split_matches_bundled_examples():
    root = Path(__file__).parents[1]
    corpus = json.loads((root / "tests/darija/phrases.json").read_text(encoding="utf-8"))
    examples = json.loads((root / "app/nlu/data/prompt_examples.json").read_text(encoding="utf-8"))
    assert {r["texte"] for r in examples} == {r["texte"] for r in corpus if r["split"] == "exemple"}
    assert sum(r["split"] == "mesure" for r in corpus) == 15


def test_gemini_gateway_structured_and_audio_requests():
    async def run():
        bodies = []

        async def handle(request):
            body = json.loads(request.content)
            bodies.append(body)
            text = reply("pasteur").text if "responseMimeType" in body["generationConfig"] else "نحب نمشي لباستور"
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": text}]}}]})

        gateway = GeminiLLM(api_key="test", model="test", transport=httpx.MockTransport(handle))
        try:
            result = await DarijaPipeline(CandidateSearch(load_places()), gateway).run("test", "clinique Pasteur")
            assert result.decision == "propose" and len(bodies) == 3
            schema = bodies[0]["generationConfig"]["responseJsonSchema"]
            assert schema["properties"]["destination_id"]["anyOf"][0]["enum"] == ["pasteur"]
            assert bodies[0]["generationConfig"]["temperature"] > 0
            assert (await GeminiSTT(gateway).transcribe(b"abc", "ar-TN")).text == "نحب نمشي لباستور"
            assert bodies[3]["contents"][0]["parts"][1]["inlineData"] == {"mimeType": "audio/wav", "data": "YWJj"}
        finally:
            await gateway.aclose()

    asyncio.run(run())
