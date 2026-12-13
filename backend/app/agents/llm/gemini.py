"""Implémentation Gemini de la passerelle LLM (API REST generateContent, via httpx).

Pourquoi httpx plutôt que le SDK : délai, nouvelle tentative et erreurs restent sous notre
contrôle, et tout se teste sans réseau (httpx.MockTransport).

Vérifié dans la référence officielle le 12/12/2026 : champs de Part (text, functionCall,
functionResponse, thoughtSignature), usageMetadata, finishReason, rôles « user » / « model ».
NON confirmé par la doc lue : le rôle exact du tour qui porte functionResponse (on envoie « user »,
seul rôle autorisé par la référence Content) — à valider au premier appel réel. Points à surveiller :
- `thoughtSignature` : renvoyée telle quelle avec l'appel de fonction au tour suivant
  (les modèles récents la réclament, voir finishReason MISSING_THOUGHT_SIGNATURE) ;
- `parameters` n'accepte qu'un sous-ensemble d'OpenAPI : on retire title / additionalProperties
  et on refuse les $ref (gardez des modèles d'arguments plats).
"""

from __future__ import annotations

import asyncio
import base64
import time
import uuid
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import quote

import httpx

from .base import (
    LLMError,
    LLMResponse,
    LLMResponseError,
    LLMTimeoutError,
    LLMUnavailableError,
    Message,
    ToolCall,
    ToolSpec,
    Usage,
    log_call,
)

DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
REJECTED_FINISH_REASONS = frozenset(
    {"MALFORMED_FUNCTION_CALL", "UNEXPECTED_TOOL_CALL", "MISSING_THOUGHT_SIGNATURE"}
)
_SCHEMA_KEYS_DROPPED = frozenset({"title", "additionalProperties", "$schema"})
_SCHEMA_KEYS_REFUSED = frozenset({"$ref", "$defs"})


class GeminiLLM:
    provider = "gemini"

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        timeout_s: float = 8.0,
        max_retries: int = 1,
        retry_backoff_s: float = 0.3,
        base_url: str = DEFAULT_BASE_URL,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.model = model
        self._timeout_s = timeout_s
        self._max_retries = max_retries
        self._retry_backoff_s = retry_backoff_s
        # La clé voyage dans un en-tête, jamais dans l'URL (les URL finissent dans les journaux).
        self._client = httpx.AsyncClient(
            base_url=base_url,
            headers={"x-goog-api-key": api_key},
            timeout=timeout_s,
            transport=transport,
        )

    async def chat(self, messages: Sequence[Message], tools: Sequence[ToolSpec] = ()) -> LLMResponse:
        """Ne lève QUE des LLMError : le superviseur de sûreté n'attrape que ce type."""
        try:
            return await self._chat(messages, tools)
        except LLMError:
            raise
        except Exception as exc:  # filet de sécurité ; CancelledError (BaseException) passe toujours
            # `from None` : la chaîne d'origine pourrait contenir la requête.
            raise LLMError(f"Erreur inattendue de la passerelle Gemini ({type(exc).__name__})") from None

    async def _chat(self, messages: Sequence[Message], tools: Sequence[ToolSpec]) -> LLMResponse:
        try:
            body = build_request(messages, tools)
        except (ValueError, TypeError, KeyError) as exc:
            raise LLMResponseError(f"Requête LLM invalide : {exc}") from None
        return await self._generate(body)

    async def generate_json(
        self, messages: Sequence[Message], schema: Mapping[str, Any], *, n: int = 3,
        temperature: float = 0.2,
    ) -> tuple[str | None, ...]:
        """Tirages indépendants et parallèles, chacun dans le budget normal de la passerelle."""
        body = build_request(messages, ())
        body["generationConfig"] = {
            "responseMimeType": "application/json", "responseJsonSchema": dict(schema),
            "temperature": temperature,
        }
        responses = await asyncio.gather(*(self._generate(body) for _ in range(n)), return_exceptions=True)
        for response in responses:
            if isinstance(response, BaseException) and not isinstance(response, LLMError):
                raise response
        if all(isinstance(response, LLMError) for response in responses) and responses:
            raise responses[0]
        return tuple(response.text if isinstance(response, LLMResponse) else None for response in responses)

    async def transcribe_audio(self, audio: bytes, mime_type: str, prompt: str) -> str:
        body = {"contents": [{"role": "user", "parts": [
            {"text": prompt},
            {"inlineData": {"mimeType": mime_type, "data": base64.b64encode(audio).decode("ascii")}},
        ]}], "generationConfig": {"temperature": 0}}
        response = await self._generate(body)
        return response.text or ""

    async def _generate(self, body: Mapping[str, Any]) -> LLMResponse:
        started = time.perf_counter()
        try:
            # Le délai couvre TOUTES les tentatives : c'est le budget promis au superviseur.
            data = await asyncio.wait_for(self._post_with_retry(body), timeout=self._timeout_s)
        except asyncio.TimeoutError:
            raise LLMTimeoutError(f"Gemini n'a pas répondu en {self._timeout_s} s") from None
        try:
            response = parse_response(data)
        except (AttributeError, TypeError, ValueError, KeyError) as exc:
            raise LLMResponseError(f"Réponse Gemini mal formée ({type(exc).__name__})") from None
        response = LLMResponse(
            text=response.text,
            tool_calls=response.tool_calls,
            reasoning=response.reasoning,
            usage=response.usage,
            latency_ms=(time.perf_counter() - started) * 1000,
            provider=self.provider,
            model=self.model,
        )
        log_call(response)
        return response

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _post_with_retry(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        url = f"/models/{quote(self.model, safe='-._~')}:generateContent"
        last_problem = "aucune tentative"
        last_status = None
        for attempt in range(self._max_retries + 1):
            if attempt:
                await asyncio.sleep(self._retry_backoff_s * attempt)
            try:
                http_response = await self._client.post(url, json=body)
            except (httpx.TransportError, httpx.DecodingError) as exc:  # réseau coupé, DNS, corps corrompu…
                last_problem = type(exc).__name__
                last_status = None
                continue
            except httpx.HTTPError as exc:  # redirections en boucle, URL invalide… : réessayer est inutile
                raise LLMResponseError(f"Appel Gemini impossible ({type(exc).__name__})") from None
            if http_response.status_code in RETRYABLE_STATUS:
                last_status = http_response.status_code
                last_problem = f"HTTP {http_response.status_code}"
                continue
            if http_response.is_error:
                # Requête invalide, clé refusée… : réessayer ne changerait rien.
                raise LLMResponseError(
                    f"Gemini a refusé la requête (HTTP {http_response.status_code}) : "
                    f"{_error_message(http_response)}", status_code=http_response.status_code,
                )
            try:
                return http_response.json()
            except ValueError:
                raise LLMResponseError("Gemini a renvoyé une réponse qui n'est pas du JSON") from None
        raise LLMUnavailableError(
            f"Gemini indisponible après {self._max_retries + 1} tentative(s) : {last_problem}",
            status_code=last_status,
        )


# --------------------------------------------------------------------------- #
# Traduction : notre format -> requête Gemini
# --------------------------------------------------------------------------- #


def build_request(messages: Sequence[Message], tools: Sequence[ToolSpec]) -> dict[str, Any]:
    system_texts = [m.content for m in messages if m.role == "system" and m.content]
    body: dict[str, Any] = {"contents": _build_contents(messages)}
    if system_texts:
        body["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_texts)}]}
    if tools:
        body["tools"] = [
            {
                "functionDeclarations": [
                    {"name": t.name, "description": t.description, "parameters": clean_schema(t.parameters)}
                    for t in tools
                ]
            }
        ]
    return body


def _build_contents(messages: Sequence[Message]) -> list[dict[str, Any]]:
    contents: list[dict[str, Any]] = []
    for message in messages:
        if message.role == "system":
            continue
        role, parts = _to_gemini(message)
        if not parts:  # message assistant vide : Gemini refuserait un tour sans « parts »
            continue
        is_tool_result = message.role == "tool"
        previous = contents[-1] if contents else None
        # Plusieurs résultats d'outils consécutifs = un seul tour « user » (appels parallèles).
        if is_tool_result and previous is not None and previous.get("_tool_results"):
            contents[-1] = {**previous, "parts": [*previous["parts"], *parts]}
            continue
        contents.append({"role": role, "parts": parts, "_tool_results": is_tool_result})
    return [{"role": c["role"], "parts": c["parts"]} for c in contents]


def _to_gemini(message: Message) -> tuple[str, list[dict[str, Any]]]:
    if message.role == "user":
        return "user", [{"text": message.content}]
    if message.role == "tool":
        if message.tool_call is None:
            raise ValueError("Un message 'tool' doit référencer l'appel d'outil auquel il répond")
        response_part: dict[str, Any] = {"name": message.tool_call.name, "response": dict(message.result or {})}
        if "id" in message.tool_call.provider_data:
            response_part["id"] = message.tool_call.provider_data["id"]
        return "user", [{"functionResponse": response_part}]
    # assistant
    parts: list[dict[str, Any]] = [{"text": message.content}] if message.content else []
    parts.extend(_function_call_part(call) for call in message.tool_calls)
    return "model", parts


def _function_call_part(call: ToolCall) -> dict[str, Any]:
    function_call: dict[str, Any] = {"name": call.name, "args": dict(call.arguments)}
    if "id" in call.provider_data:
        function_call["id"] = call.provider_data["id"]
    part: dict[str, Any] = {"functionCall": function_call}
    if "thoughtSignature" in call.provider_data:
        part["thoughtSignature"] = call.provider_data["thoughtSignature"]
    return part


def clean_schema(schema: Any) -> Any:
    """Réduit un schéma JSON Pydantic au sous-ensemble accepté par `parameters`."""
    if isinstance(schema, list):
        return [clean_schema(item) for item in schema]
    if not isinstance(schema, Mapping):
        return schema
    refused = _SCHEMA_KEYS_REFUSED.intersection(schema)
    if refused:
        raise ValueError(f"Schéma d'outil non supporté ({', '.join(sorted(refused))}) : utilisez un modèle plat")
    cleaned: dict[str, Any] = {}
    for key, value in schema.items():
        if key in _SCHEMA_KEYS_DROPPED:
            continue
        if key == "properties":  # les clés sont des NOMS de champs, pas des mots-clés du schéma
            cleaned[key] = {name: clean_schema(sub) for name, sub in value.items()}
        else:
            cleaned[key] = clean_schema(value)
    return cleaned


# --------------------------------------------------------------------------- #
# Traduction : réponse Gemini -> notre format
# --------------------------------------------------------------------------- #


def parse_response(data: Any) -> LLMResponse:
    """Ne fait aucune confiance au contenu : toute forme inattendue devient une LLMResponseError."""
    if not isinstance(data, Mapping):
        raise LLMResponseError("Réponse Gemini mal formée (pas un objet JSON)")
    candidates = data.get("candidates") or []
    if not candidates:
        feedback = data.get("promptFeedback")
        reason = feedback.get("blockReason") if isinstance(feedback, Mapping) else None
        raise LLMResponseError(f"Gemini n'a renvoyé aucune réponse ({reason or 'aucun candidat'})")
    candidate = candidates[0]
    if not isinstance(candidate, Mapping):
        raise LLMResponseError("Réponse Gemini mal formée (candidat)")
    finish_reason = candidate.get("finishReason")
    if finish_reason in REJECTED_FINISH_REASONS:
        raise LLMResponseError(f"Réponse Gemini inexploitable ({finish_reason})")

    texts: list[str] = []
    calls: list[ToolCall] = []
    content = candidate.get("content")
    parts = content.get("parts") if isinstance(content, Mapping) else None
    for part in parts or []:
        if not isinstance(part, Mapping):
            raise LLMResponseError("Réponse Gemini mal formée (part)")
        if part.get("thought"):  # résumé de réflexion interne : pas une réponse
            continue
        if "functionCall" in part:
            calls.append(_parse_function_call(part))
        elif isinstance(part.get("text"), str) and part["text"]:
            texts.append(part["text"])

    usage = _parse_usage(data.get("usageMetadata"))
    text = "".join(texts) or None
    if calls:
        return LLMResponse(tool_calls=tuple(calls), reasoning=text, usage=usage)
    if finish_reason not in (None, "STOP"):
        # MAX_TOKENS, SAFETY… : un texte tronqué ne doit jamais être lu au passager comme complet.
        raise LLMResponseError(f"Réponse Gemini incomplète ({finish_reason})")
    if text:
        return LLMResponse(text=text, usage=usage)
    raise LLMResponseError("Réponse Gemini vide")


def _parse_function_call(part: Mapping[str, Any]) -> ToolCall:
    function_call = part["functionCall"]
    if not isinstance(function_call, Mapping) or not function_call.get("name"):
        raise LLMResponseError("Appel de fonction Gemini mal formé (nom manquant)")
    args = function_call.get("args") or {}
    if not isinstance(args, Mapping):
        raise LLMResponseError("Appel de fonction Gemini mal formé (arguments)")
    provider_data = {
        key: value
        for key, value in (("id", function_call.get("id")), ("thoughtSignature", part.get("thoughtSignature")))
        if value is not None
    }
    return ToolCall(
        # Id unique même sans id du fournisseur : la trace et le journal s'en servent comme clé.
        id=function_call.get("id") or f"gemini-{uuid.uuid4().hex[:12]}",
        name=function_call["name"],
        arguments=dict(args),
        provider_data=provider_data,
    )


def _parse_usage(usage: Any) -> Usage:
    """La réflexion (thoughtsTokenCount) est facturée en sortie : on l'ajoute aux jetons de sortie."""
    if not isinstance(usage, Mapping):
        return Usage()

    def count(key: str) -> int | None:
        value = usage.get(key)
        return value if isinstance(value, int) else None

    candidates_tokens, thoughts_tokens = count("candidatesTokenCount"), count("thoughtsTokenCount")
    if candidates_tokens is None and thoughts_tokens is None:
        output_tokens = None
    else:
        output_tokens = (candidates_tokens or 0) + (thoughts_tokens or 0)
    return Usage(input_tokens=count("promptTokenCount"), output_tokens=output_tokens)


def _error_message(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return "sans détail"
    error = payload.get("error") if isinstance(payload, Mapping) else None
    message = error.get("message") if isinstance(error, Mapping) else error
    return str(message)[:200] if message else "sans détail"
