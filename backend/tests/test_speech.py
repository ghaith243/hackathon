"""Voix darija de Rafik : catalogue darija, synthèse Gemini, mémoire des audios, route POST /speech.

Règle de sûreté testée ici : Gemini ne choisit JAMAIS ce qui est dit. Il ne prononce que des phrases du catalogue
fermé (identifiant + valeurs), jamais un texte libre. Sans réponse à temps, l'appli garde sa propre voix.
"""

from __future__ import annotations

import asyncio
import base64
import functools
import io
import json
import wave

import httpx
import pytest
from fastapi.testclient import TestClient

from app.agents.llm.base import LLMResponseError, LLMUnavailableError
from app.agents.llm.gemini_tts import GeminiSpeech
from app.agents.phrases import CHOICE_LABELS, PHRASES, PhraseError
from app.agents.phrases_darija import CHOICE_LABELS_DARIJA, DARIJA, darija_slot_names, render_darija
from app.agents.speech import SpeechService, SpeechUnavailable, prewarm_ids
from app.main import create_app


def async_test(fn):
    """Le projet n'utilise pas de plugin asynchrone pour pytest : chaque test lance sa propre boucle."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        return asyncio.run(fn(*args, **kwargs))

    return wrapper


def wav_bytes(frames: int = 240) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(24000)
        out.writeframes(b"\x00\x00" * frames)
    return buffer.getvalue()


class FakeSynth:
    """Synthèse factice : compte les appels, peut être lente ou en panne."""

    def __init__(self, *, delay: float = 0.0, fail: bool = False, quota_errors: int = 0) -> None:
        self.calls: list[str] = []
        self.delay, self.fail, self.quota_errors = delay, fail, quota_errors

    async def synthesize(self, text: str) -> bytes:
        self.calls.append(text)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            raise LLMUnavailableError("HTTP 429", status_code=429)
        if self.quota_errors:
            self.quota_errors -= 1
            raise LLMUnavailableError("HTTP 429", status_code=429)
        return wav_bytes()

    async def aclose(self) -> None:
        pass


# --------------------------------------------------------------------------- #
# Catalogue darija
# --------------------------------------------------------------------------- #


def test_every_phrase_and_choice_has_a_darija_version_with_the_same_slots() -> None:
    assert set(DARIJA) == set(PHRASES)
    assert set(CHOICE_LABELS_DARIJA) == set(CHOICE_LABELS)
    for phrase_id, phrase in PHRASES.items():
        assert darija_slot_names(DARIJA[phrase_id]) == phrase.slots, phrase_id


def test_darija_is_written_in_arabic_letters() -> None:
    for phrase_id, text in {**DARIJA, **CHOICE_LABELS_DARIJA}.items():
        assert any("؀" <= char <= "ۿ" for char in text), phrase_id


def test_numbers_units_and_directions_are_said_in_darija() -> None:
    text = render_darija("ride_proposal", {"lieu": "Clinique Pasteur", "prix": "7 dinars 642", "minutes": "2 minutes"})
    assert "Clinique Pasteur" in text and "7 دينار و642 مليم" in text and "2 دقايق" in text
    assert "dinars" not in text and "minutes" not in text

    text = render_darija("lm_passenger_new_landmark", {
        "repere": "la pharmacie", "distance_repere": "20 mètres", "direction": "au nord-est", "indice": "odeur"})
    assert "20 متر" in text and "الشمال الشرقي" in text


def test_short_durations_and_round_prices_are_localized_too() -> None:
    text = render_darija("ride_confirmed", {"chauffeur": "Salma", "minutes": "moins d'une minute", "voiture": "Peugeot"})
    assert "أقل من دقيقة" in text
    assert "14 دينار" in render_darija("ride_proposal", {"lieu": "x", "prix": "14 dinars", "minutes": "1 minute"})
    assert "500 مليم" in render_darija("ride_proposal", {"lieu": "x", "prix": "500 millimes", "minutes": "1 minute"})


def test_choice_labels_are_phrases_named_choice_id() -> None:
    assert render_darija("choice_lost", {}) == CHOICE_LABELS_DARIJA["lost"]


@pytest.mark.parametrize("phrase_id, slots", [
    ("phrase_inventee", {}),
    ("ride_declined", {"lieu": "en trop"}),
    ("ride_proposal", {"lieu": "x"}),
    ("ride_proposal", {"lieu": "x" * 500, "prix": "1 dinar", "minutes": "1 minute"}),
    ("choice_inconnu", {}),
])
def test_only_closed_catalogue_phrases_with_exact_slots_can_be_spoken(phrase_id, slots) -> None:
    with pytest.raises(PhraseError):
        render_darija(phrase_id, slots)


# --------------------------------------------------------------------------- #
# Client Gemini (API Interactions), sans réseau
# --------------------------------------------------------------------------- #


def gemini_reply(audio: bytes) -> dict:
    return {"steps": [
        {"type": "user_input"},
        {"type": "model_output", "content": [{"type": "audio", "data": base64.b64encode(audio).decode()}]},
    ]}


def tts(handler) -> GeminiSpeech:
    return GeminiSpeech(api_key="cle-test", model="gemini-3.8-flash-tts", voice="Kore",
                        transport=httpx.MockTransport(handler))


@async_test
async def test_gemini_speech_sends_the_text_and_returns_wav() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=gemini_reply(wav_bytes()))

    audio = await tts(handler).synthesize("باهي")

    assert audio.startswith(b"RIFF")
    request = seen[0]
    assert request.url.path.endswith("/v1beta/interactions")
    assert request.headers["x-goog-api-key"] == "cle-test" and "cle-test" not in str(request.url)
    body = json.loads(request.content)
    assert body["model"] == "gemini-3.8-flash-tts"
    assert body["input"][0]["content"][0]["text"] == "باهي"
    assert body["generation_config"]["speech_config"] == [{"voice": "Kore"}]
    assert body["response_format"]["type"] == "audio"


@async_test
async def test_raw_pcm_is_wrapped_into_a_playable_wav() -> None:
    pcm = b"\x01\x00" * 100
    audio = await tts(lambda r: httpx.Response(200, json=gemini_reply(pcm))).synthesize("باهي")
    with wave.open(io.BytesIO(audio)) as clip:
        assert (clip.getframerate(), clip.getnchannels(), clip.getsampwidth()) == (24000, 1, 2)
        assert clip.readframes(100) == pcm


@async_test
async def test_quota_exhausted_is_an_unavailable_error() -> None:
    with pytest.raises(LLMUnavailableError):
        await tts(lambda r: httpx.Response(429, json={"error": {"message": "quota"}})).synthesize("باهي")


@async_test
async def test_a_reply_without_audio_is_a_response_error() -> None:
    with pytest.raises(LLMResponseError):
        await tts(lambda r: httpx.Response(200, json={"steps": []})).synthesize("باهي")


# --------------------------------------------------------------------------- #
# Service : mémoire, délai, préparation
# --------------------------------------------------------------------------- #


@async_test
async def test_a_phrase_is_synthesized_once_then_served_from_memory() -> None:
    synth = FakeSynth()
    service = SpeechService(synth)

    first = await service.audio("ride_declined", {})
    second = await service.audio("ride_declined", {})

    assert first == second and len(synth.calls) == 1


@async_test
async def test_concurrent_requests_for_the_same_phrase_share_one_synthesis() -> None:
    synth = FakeSynth(delay=0.05)
    service = SpeechService(synth)

    await asyncio.gather(*(service.audio("lm_found", {}) for _ in range(5)))

    assert len(synth.calls) == 1


@async_test
async def test_too_slow_means_unavailable_now_but_ready_next_time() -> None:
    synth = FakeSynth(delay=0.2)
    service = SpeechService(synth, timeout_s=0.05)

    with pytest.raises(SpeechUnavailable):
        await service.audio("lm_closed", {})
    await asyncio.sleep(0.3)  # la synthèse a continué en arrière-plan

    assert (await service.audio("lm_closed", {})).startswith(b"RIFF")
    assert len(synth.calls) == 1


@async_test
async def test_a_synthesis_failure_is_unavailable_and_not_remembered() -> None:
    synth = FakeSynth(fail=True)
    service = SpeechService(synth)

    for _ in range(2):
        with pytest.raises(SpeechUnavailable):
            await service.audio("ride_declined", {})

    assert len(synth.calls) == 2


@async_test
async def test_memory_is_bounded() -> None:
    service = SpeechService(FakeSynth(), max_entries=2)
    for minutes in ("1 minute", "2 minutes", "3 minutes"):
        await service.audio("ride_proposal", {"lieu": "x", "prix": "1 dinar", "minutes": minutes})
    assert service.cached == 2


@async_test
async def test_prewarm_prepares_every_phrase_without_slots_and_every_choice() -> None:
    synth = FakeSynth()
    service = SpeechService(synth)

    await service.prewarm()

    ids = prewarm_ids()
    assert "lm_found" in ids and "choice_lost" in ids and "ride_proposal" not in ids
    assert len(synth.calls) == len(ids) == service.cached


@async_test
async def test_prewarm_survives_failures() -> None:
    await SpeechService(FakeSynth(fail=True), retry_delay_s=0).prewarm()  # ne lève rien : la démo démarre


@async_test
async def test_prewarm_waits_and_retries_when_the_quota_per_minute_is_hit() -> None:
    synth = FakeSynth(quota_errors=2)
    service = SpeechService(synth, retry_delay_s=0)

    await service.prewarm()

    assert service.cached == len(prewarm_ids())  # rien de perdu malgré deux refus « 429 »


@async_test
async def test_audio_is_kept_on_disk_and_survives_a_restart(tmp_path) -> None:
    first = FakeSynth()
    await SpeechService(first, cache_dir=tmp_path).audio("ride_declined", {})

    second = FakeSynth()
    audio = await SpeechService(second, cache_dir=tmp_path).audio("ride_declined", {})

    assert audio.startswith(b"RIFF") and second.calls == []  # aucun nouvel appel à Gemini après redémarrage
    assert len(list(tmp_path.glob("*.wav"))) == 1


@async_test
async def test_a_damaged_disk_file_is_ignored_and_regenerated(tmp_path) -> None:
    service = SpeechService(FakeSynth(), cache_dir=tmp_path)
    await service.audio("ride_declined", {})
    next(tmp_path.glob("*.wav")).write_bytes(b"abime")

    synth = FakeSynth()
    assert (await SpeechService(synth, cache_dir=tmp_path).audio("ride_declined", {})).startswith(b"RIFF")
    assert len(synth.calls) == 1


def test_disk_cache_key_changes_with_the_voice(tmp_path) -> None:
    a = SpeechService(FakeSynth(), cache_dir=tmp_path, voice_key="Kore")
    b = SpeechService(FakeSynth(), cache_dir=tmp_path, voice_key="Puck")
    assert a.disk_path("باهي") != b.disk_path("باهي")


# --------------------------------------------------------------------------- #
# Route POST /speech
# --------------------------------------------------------------------------- #


def client(service: SpeechService | None) -> TestClient:
    return TestClient(create_app(safety=False, speech_service=service, speech_prewarm=False))


def test_route_returns_the_darija_audio_of_a_catalogue_phrase() -> None:
    synth = FakeSynth()
    with client(SpeechService(synth)) as c:
        response = c.post("/speech", json={"phrase_id": "ride_proposal",
                                           "slots": {"lieu": "Clinique Pasteur", "prix": "7 dinars 642",
                                                     "minutes": "2 minutes"}})
    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/wav"
    assert response.content.startswith(b"RIFF")
    assert "7 دينار و642 مليم" in synth.calls[0]


@pytest.mark.parametrize("payload, status", [
    ({"phrase_id": "phrase_inventee"}, 404),
    ({"phrase_id": "ride_proposal", "slots": {"lieu": "x"}}, 422),
    ({"phrase_id": "dis n'importe quoi"}, 422),
    ({"text": "un texte libre"}, 422),
])
def test_route_refuses_anything_outside_the_catalogue(payload, status) -> None:
    synth = FakeSynth()
    with client(SpeechService(synth)) as c:
        assert c.post("/speech", json=payload).status_code == status
    assert synth.calls == []


def test_route_says_unavailable_without_engine_or_when_gemini_fails() -> None:
    with client(None) as c:
        assert c.post("/speech", json={"phrase_id": "lm_found"}).status_code == 503
    with client(SpeechService(FakeSynth(fail=True))) as c:
        assert c.post("/speech", json={"phrase_id": "lm_found"}).status_code == 503


def test_engine_is_off_unless_explicitly_enabled() -> None:
    assert SpeechService.from_env({}) is None
    assert SpeechService.from_env({"RAFIK_TTS_ENGINE": "off", "LLM_API_KEY": "k"}) is None
    service = SpeechService.from_env({"RAFIK_TTS_ENGINE": "gemini", "LLM_API_KEY": "k"})
    assert isinstance(service, SpeechService) and service.timeout_s == 8.0
    with pytest.raises(ValueError):
        SpeechService.from_env({"RAFIK_TTS_ENGINE": "gemini"})  # clé absente : on le dit au démarrage


def test_get_route_serves_the_same_audio_for_audio_players() -> None:
    from urllib.parse import quote
    client = TestClient(create_app(safety=False, speech_service=SpeechService(FakeSynth()), speech_prewarm=False))
    ok = client.get("/speech?phrase_id=app_lm_remaining&slots=" + quote('{"distance": "20 mètres"}'))
    assert ok.status_code == 200 and ok.headers["content-type"] == "audio/wav"
    assert client.get("/speech?phrase_id=app_welcome").status_code == 200
    assert client.get("/speech?phrase_id=app_welcome&slots=pas-du-json").status_code == 422
    assert client.get("/speech?phrase_id=inconnue").status_code == 404


def test_app_phrases_and_safety_questions_are_in_darija() -> None:
    assert render_darija("app_answer_2", {"choix_1": "Oui, tout va bien", "choix_2": "Non, j'ai besoin d'aide"}) == (
        "جاوب: «إيه، لاباس» ولا «لا، نستحق معاونة».")
    assert "متر" in render_darija("app_lm_remaining", {"distance": "20 mètres"})
    assert "app_welcome" in prewarm_ids() and "safety_route_deviation" in prewarm_ids()


def test_every_safety_question_text_has_its_darija_phrase() -> None:
    """Le téléphone retrouve la phrase par son texte : un texte modifié côté sûreté = repli en français."""
    from app.agents.guardian import ADVICE_WORDING
    from app.agents.guardian_tools import QUESTIONS
    from app.agents.phrases import PHRASES
    from app.agents.phrases_app_data import CHOICE_TEXT_DARIJA
    from app.safety.supervisor import QUESTION_CHOICES, QUESTION_TEXT

    french = {p.fr for p in PHRASES.values()}
    assert set(QUESTION_TEXT.values()) <= french
    assert set(ADVICE_WORDING.values()) <= french
    assert {q.text for q in QUESTIONS.values()} <= french
    labels = {c.label for c in QUESTION_CHOICES} | {label for q in QUESTIONS.values() for _, label in q.choices}
    assert labels <= set(CHOICE_TEXT_DARIJA)
