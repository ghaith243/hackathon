"""Tests de la passerelle LLM (pattern Strategy) : FakeLLM, factory, implémentation Gemini.

Aucun test n'utilise le réseau : Gemini est testé avec un faux transport HTTP (httpx.MockTransport).
Les tests asynchrones passent par asyncio.run (pas de dépendance à pytest-asyncio).
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from pydantic import BaseModel, Field

from app.agents.llm.base import (
    LLMError,
    LLMResponse,
    LLMResponseError,
    LLMTimeoutError,
    LLMUnavailableError,
    Message,
    ToolCall,
    ToolSpec,
    Usage,
)
from app.agents.llm.factory import LLMConfigError, LLMSettings, build_llm
from app.agents.llm.fake import Delayed, FakeLLM, final_text, tool_call
from app.agents.llm.gemini import GeminiLLM

FAKE_KEY = "test-key-not-a-real-secret"


class EtatCourseArgs(BaseModel):
    course_id: str = Field(description="Identifiant de la course")


ETAT_COURSE = ToolSpec.from_model("etat_course", "Lit l'état de la course", EtatCourseArgs)


# --------------------------------------------------------------------------- #
# LLMResponse : soit un texte final, soit des appels d'outils
# --------------------------------------------------------------------------- #


def test_response_with_neither_text_nor_tool_calls_is_rejected() -> None:
    with pytest.raises(ValueError):
        LLMResponse()


def test_response_with_text_and_tool_calls_is_rejected() -> None:
    with pytest.raises(ValueError):
        LLMResponse(text="fini", tool_calls=(ToolCall(id="1", name="etat_course", arguments={}),))


def test_usage_adds_up_and_keeps_unknown_counts_unknown() -> None:
    total = Usage(input_tokens=10, output_tokens=5).plus(Usage(input_tokens=3, output_tokens=None))
    assert total == Usage(input_tokens=13, output_tokens=None)


def test_tool_spec_from_pydantic_model_keeps_fields_and_required() -> None:
    assert ETAT_COURSE.parameters["properties"]["course_id"]["type"] == "string"
    assert ETAT_COURSE.parameters["required"] == ["course_id"]


# --------------------------------------------------------------------------- #
# FakeLLM
# --------------------------------------------------------------------------- #


def test_fake_returns_scripted_tool_call() -> None:
    fake = FakeLLM([tool_call("etat_course", course_id="C42")])

    response = asyncio.run(fake.chat([Message.user("Où en est la course ?")], [ETAT_COURSE]))

    assert not response.is_final
    assert response.tool_calls[0].name == "etat_course"
    assert response.tool_calls[0].arguments == {"course_id": "C42"}
    assert response.provider == "fake"
    assert response.latency_ms >= 0


def test_fake_records_what_the_agent_sent() -> None:
    fake = FakeLLM([final_text("ok")])
    messages = [Message.system("Tu es le gardien."), Message.user("écart détecté")]

    asyncio.run(fake.chat(messages, [ETAT_COURSE]))

    assert fake.calls[0].messages == tuple(messages)
    assert fake.calls[0].tools == (ETAT_COURSE,)


def test_fake_plays_full_guardian_loop_without_network() -> None:
    """Boucle ReAct minimale : outil -> outil -> texte final, sans réseau ni clé."""
    fake = FakeLLM(
        [
            tool_call("etat_course", reasoning="Je vérifie la course.", course_id="C42"),
            tool_call("demander_au_passager", question="Tout va bien ?"),
            final_text("Détour normal : travaux signalés par le chauffeur."),
        ]
    )
    tools = {
        "etat_course": lambda args: {"etat": "in_progress", "ecart_m": 420},
        "demander_au_passager": lambda args: {"reponse": "oui, tout va bien"},
    }

    async def run_loop() -> tuple[str, list[str]]:
        messages = [Message.system("Tu es le gardien."), Message.user("Écart de 420 m.")]
        executed: list[str] = []
        for _ in range(5):  # garde-fou : jamais de boucle infinie
            response = await fake.chat(messages, [ETAT_COURSE])
            if response.is_final:
                return response.text or "", executed
            messages.append(response.to_message())
            for call in response.tool_calls:
                executed.append(call.name)
                messages.append(Message.tool_result(call, tools[call.name](call.arguments)))
        raise AssertionError("la boucle n'a pas terminé")

    text, executed = asyncio.run(run_loop())

    assert executed == ["etat_course", "demander_au_passager"]
    assert text.startswith("Détour normal")
    last_messages = fake.calls[-1].messages
    assert last_messages[-1].role == "tool"
    assert last_messages[-1].result == {"reponse": "oui, tout va bien"}


def test_fake_scripted_failure_raises_typed_error() -> None:
    fake = FakeLLM([LLMUnavailableError("panne simulée")])

    with pytest.raises(LLMUnavailableError):
        asyncio.run(fake.chat([Message.user("bonjour")]))


def test_fake_scripted_delay_lets_caller_enforce_a_deadline() -> None:
    fake = FakeLLM([Delayed(seconds=0.5, response=final_text("trop tard"))])

    async def call_with_deadline() -> LLMResponse:
        return await asyncio.wait_for(fake.chat([Message.user("avis ?")]), timeout=0.05)

    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(call_with_deadline())


def test_fake_exhausted_script_raises_instead_of_inventing() -> None:
    fake = FakeLLM([final_text("une seule réponse")])
    asyncio.run(fake.chat([Message.user("1")]))

    with pytest.raises(LLMResponseError):
        asyncio.run(fake.chat([Message.user("2")]))


def test_fake_default_response_is_used_when_script_is_empty() -> None:
    fake = FakeLLM(default=final_text("réponse par défaut"))

    response = asyncio.run(fake.chat([Message.user("bonjour")]))

    assert response.text == "réponse par défaut"


# --------------------------------------------------------------------------- #
# Factory : le choix vient de l'environnement (.env)
# --------------------------------------------------------------------------- #


def test_factory_builds_fake_from_env() -> None:
    settings = LLMSettings.from_env({"LLM_PROVIDER": "fake"})

    assert isinstance(build_llm(settings).wrapped, FakeLLM)


def test_factory_builds_gemini_from_env() -> None:
    settings = LLMSettings.from_env(
        {"LLM_PROVIDER": "gemini", "LLM_API_KEY": FAKE_KEY, "LLM_MODEL": "un-modele", "LLM_TIMEOUT_S": "5"}
    )

    llm = build_llm(settings)

    assert isinstance(llm.wrapped, GeminiLLM)
    assert llm.model == "un-modele"
    assert settings.timeout_s == 5


def test_factory_refuses_gemini_without_key() -> None:
    with pytest.raises(LLMConfigError, match="LLM_API_KEY"):
        LLMSettings.from_env({"LLM_PROVIDER": "gemini", "LLM_API_KEY": "", "LLM_MODEL": "un-modele"})


def test_factory_refuses_unknown_provider() -> None:
    with pytest.raises(LLMConfigError, match="LLM_PROVIDER"):
        LLMSettings.from_env({"LLM_PROVIDER": "oracle"})


def test_factory_refuses_missing_provider() -> None:
    with pytest.raises(LLMConfigError, match="LLM_PROVIDER"):
        LLMSettings.from_env({})


def test_config_error_never_leaks_the_api_key() -> None:
    with pytest.raises(LLMConfigError) as exc_info:
        LLMSettings.from_env({"LLM_PROVIDER": "gemini", "LLM_API_KEY": FAKE_KEY})  # modèle manquant

    assert FAKE_KEY not in str(exc_info.value)
    assert exc_info.value.__cause__ is None
    assert FAKE_KEY not in repr(LLMSettings.from_env({"LLM_PROVIDER": "fake", "LLM_API_KEY": FAKE_KEY}))


# --------------------------------------------------------------------------- #
# Gemini, avec un faux transport HTTP
# --------------------------------------------------------------------------- #


def gemini_with(handler, *, timeout_s: float = 2.0, max_retries: int = 1) -> GeminiLLM:
    return GeminiLLM(
        api_key=FAKE_KEY,
        model="un-modele",
        timeout_s=timeout_s,
        max_retries=max_retries,
        retry_backoff_s=0,
        transport=httpx.MockTransport(handler),
    )


FUNCTION_CALL_BODY = {
    "candidates": [
        {
            "content": {
                "role": "model",
                "parts": [
                    {"text": "Je vérifie la course."},
                    {
                        "functionCall": {"name": "etat_course", "args": {"course_id": "C42"}, "id": "fc-1"},
                        "thoughtSignature": "sig-abc",
                    },
                ],
            },
            "finishReason": "STOP",
        }
    ],
    "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 15, "thoughtsTokenCount": 5},
}


def test_gemini_parses_function_call_tokens_and_sends_key_in_header() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=FUNCTION_CALL_BODY)

    response = asyncio.run(gemini_with(handler).chat([Message.user("avis ?")], [ETAT_COURSE]))

    call = response.tool_calls[0]
    assert (call.name, call.arguments, call.id) == ("etat_course", {"course_id": "C42"}, "fc-1")
    assert response.reasoning == "Je vérifie la course."
    assert response.usage == Usage(input_tokens=120, output_tokens=20)  # réflexion comptée en sortie
    assert response.provider == "gemini"
    request = seen[0]
    assert request.url.path.endswith("/models/un-modele:generateContent")
    assert request.headers["x-goog-api-key"] == FAKE_KEY
    assert FAKE_KEY not in str(request.url)


def test_gemini_request_declares_tools_without_unsupported_schema_keys() -> None:
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json=FUNCTION_CALL_BODY)

    asyncio.run(gemini_with(handler).chat([Message.system("Tu es le gardien."), Message.user("avis ?")], [ETAT_COURSE]))

    body = bodies[0]
    declaration = body["tools"][0]["functionDeclarations"][0]
    assert declaration["name"] == "etat_course"
    assert "title" not in json.dumps(declaration["parameters"])
    assert body["systemInstruction"]["parts"][0]["text"] == "Tu es le gardien."
    assert body["contents"] == [{"role": "user", "parts": [{"text": "avis ?"}]}]


def test_gemini_sends_back_thought_signature_and_function_response() -> None:
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        if len(bodies) == 1:
            return httpx.Response(200, json=FUNCTION_CALL_BODY)
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "Détour normal."}]}}]})

    async def two_turns() -> LLMResponse:
        llm = gemini_with(handler)
        messages = [Message.user("avis ?")]
        first = await llm.chat(messages, [ETAT_COURSE])
        messages += [first.to_message(), Message.tool_result(first.tool_calls[0], {"etat": "in_progress"})]
        return await llm.chat(messages, [ETAT_COURSE])

    final = asyncio.run(two_turns())

    assert final.text == "Détour normal."
    model_turn, tool_turn = bodies[1]["contents"][1], bodies[1]["contents"][2]
    assert model_turn["role"] == "model"
    call_part = model_turn["parts"][-1]
    assert call_part["thoughtSignature"] == "sig-abc"
    assert call_part["functionCall"]["id"] == "fc-1"
    assert tool_turn["role"] == "user"
    assert tool_turn["parts"][0]["functionResponse"] == {
        "name": "etat_course",
        "id": "fc-1",
        "response": {"etat": "in_progress"},
    }


def test_gemini_retries_once_after_network_error() -> None:
    attempts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        if len(attempts) == 1:
            raise httpx.ConnectError("réseau coupé", request=request)
        return httpx.Response(200, json=FUNCTION_CALL_BODY)

    response = asyncio.run(gemini_with(handler).chat([Message.user("avis ?")]))

    assert len(attempts) == 2
    assert response.tool_calls[0].name == "etat_course"


def test_gemini_gives_up_after_retries_with_unavailable_error() -> None:
    attempts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        return httpx.Response(503, json={"error": {"message": "surcharge"}})

    with pytest.raises(LLMUnavailableError):
        asyncio.run(gemini_with(handler, max_retries=1).chat([Message.user("avis ?")]))
    assert len(attempts) == 2


def test_gemini_does_not_retry_a_bad_request() -> None:
    attempts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        return httpx.Response(400, json={"error": {"message": "requête invalide"}})

    with pytest.raises(LLMResponseError):
        asyncio.run(gemini_with(handler).chat([Message.user("avis ?")]))
    assert len(attempts) == 1


def test_gemini_enforces_the_deadline_across_attempts() -> None:
    async def slow_handler(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(1)
        return httpx.Response(200, json=FUNCTION_CALL_BODY)

    with pytest.raises(LLMTimeoutError):
        asyncio.run(gemini_with(slow_handler, timeout_s=0.05).chat([Message.user("avis ?")]))


class Adresse(BaseModel):
    rue: str


class CommanderArgs(BaseModel):
    adresse: Adresse  # modèle imbriqué -> $ref dans le schéma, non supporté


@pytest.mark.parametrize(
    "status, body",
    [
        (200, []),  # portail captif ou proxy qui renvoie un tableau
        (200, {"candidates": ["pas un objet"]}),
        (200, {"candidates": [{"content": {"parts": [{"functionCall": {"name": "x", "args": "pas un objet"}}]}}]}),
        (400, {"error": "forbidden"}),
        (403, ["non"]),
        (200, {"candidates": [{"content": {"parts": [{"text": "Réponse coup"}]}, "finishReason": "MAX_TOKENS"}]}),
    ],
)
def test_gemini_malformed_or_truncated_answers_raise_llm_error_only(status: int, body: object) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=body)

    with pytest.raises(LLMResponseError):
        asyncio.run(gemini_with(handler).chat([Message.user("avis ?")]))


def test_gemini_unsupported_tool_schema_raises_llm_error_not_value_error() -> None:
    nested = ToolSpec.from_model("commander", "Commande une course", CommanderArgs)

    with pytest.raises(LLMResponseError):
        asyncio.run(gemini_with(lambda r: httpx.Response(200, json=FUNCTION_CALL_BODY)).chat([Message.user("x")], [nested]))


def test_gemini_unexpected_http_error_is_wrapped() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TooManyRedirects("boucle", request=request)

    with pytest.raises(LLMError):
        asyncio.run(gemini_with(handler).chat([Message.user("avis ?")]))


def test_gemini_skips_empty_assistant_messages() -> None:
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json=FUNCTION_CALL_BODY)

    asyncio.run(gemini_with(handler).chat([Message.user("a"), Message.assistant(""), Message.user("b")]))

    assert all(content["parts"] for content in bodies[0]["contents"])


def test_gemini_rejects_an_empty_answer() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"candidates": [{"content": {"parts": []}, "finishReason": "SAFETY"}]})

    with pytest.raises(LLMResponseError):
        asyncio.run(gemini_with(handler).chat([Message.user("avis ?")]))



# --------------------------------------------------------------------------- #
# Interrupteur de démonstration (« couper l'IA »)
# --------------------------------------------------------------------------- #


def test_cut_ai_fails_every_decision_like_a_real_outage() -> None:
    from app.agents.llm.base import LLMUnavailableError
    from app.agents.llm.switch import AISwitch, SwitchedLLM

    switch = AISwitch()
    llm = SwitchedLLM(FakeLLM(default=final_text("ok")), switch)

    async def run() -> None:
        assert (await llm.chat([Message.user("bonjour")])).text  # IA allumée : réponse normale
        switch.set(False)
        with pytest.raises(LLMUnavailableError):
            await llm.chat([Message.user("bonjour")])
        switch.set(True)
        assert (await llm.chat([Message.user("bonjour")])).text

    asyncio.run(run())


def test_cut_ai_keeps_other_methods_of_the_real_client() -> None:
    from app.agents.llm.switch import AISwitch, SwitchedLLM

    class Client:
        provider, model = "x", "y"

        async def transcribe_audio(self, *args: object) -> str:
            return "نحب نمشي"

    switch = AISwitch()
    switch.set(False)
    llm = SwitchedLLM(Client(), switch)  # type: ignore[arg-type]
    assert asyncio.run(llm.transcribe_audio(b"", "audio/wav", "")) == "نحب نمشي"  # l'oreille reste ouverte
