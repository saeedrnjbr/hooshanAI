"""Small, validated client for Arvan's OpenAI-compatible AI endpoints."""

import hashlib
import json
import math
import struct
from typing import Any, Iterator, Self

import httpx

from app.config import Settings
from app.errors import ServiceError

EMBEDDING_INPUT_VERSION = "riton-embedding-text-v1"
MAX_EMBEDDING_DIMENSIONS = 16000


def _base_url(settings: Settings) -> str:
    try:
        value = settings.ai_base_url.strip()
        url = httpx.URL(value)
    except (httpx.InvalidURL, ValueError, UnicodeError):
        raise ServiceError("ai_not_configured", "AI_BASE_URL is invalid.", 503) from None
    if (
        url.scheme not in {"http", "https"}
        or not url.host
        or url.userinfo
        or url.query
        or url.fragment
    ):
        raise ServiceError(
            "ai_not_configured",
            "AI_BASE_URL must be an HTTP(S) API URL without credentials or query parameters.",
            503,
        )
    return str(url).rstrip("/")


def embedding_namespace(settings: Settings) -> str:
    """Keep vectors from different providers/models/input formats separate."""
    material = {
        "base_url": _base_url(settings),
        "model": settings.ai_embedding_model.strip(),
        "input_version": EMBEDDING_INPUT_VERSION,
    }
    return hashlib.sha256(
        json.dumps(material, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _invalid_response(message: str) -> ServiceError:
    return ServiceError("invalid_ai_response", message, 502)


def _vector(raw: Any) -> list[float]:
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_EMBEDDING_DIMENSIONS:
        raise _invalid_response("The AI provider returned an unsupported embedding dimension.")
    if any(isinstance(item, bool) or not isinstance(item, (int, float)) for item in raw):
        raise _invalid_response("The AI provider returned a non-numeric embedding.")
    try:
        values = [float(item) for item in raw]
        if not all(math.isfinite(item) for item in values):
            raise ValueError
        # pgvector stores float32. Reject overflow or vectors that become all-zero
        # at storage precision rather than accepting unusable cosine vectors.
        stored = struct.unpack(f"<{len(values)}f", struct.pack(f"<{len(values)}f", *values))
        if not all(math.isfinite(item) for item in stored) or not any(stored):
            raise ValueError
    except (ValueError, OverflowError, struct.error):
        raise _invalid_response(
            "The AI provider returned a non-finite or zero embedding."
        ) from None
    return values


class ArvanAI:
    """One client per operation; callers may provide a borrowed client for tests."""

    def __init__(self, settings: Settings, client: httpx.Client | None = None):
        self._settings = settings
        self._base_url = _base_url(settings)
        self._key = settings.ai_api_key.get_secret_value().strip()
        if not self._key:
            raise ServiceError("ai_not_configured", "Set AI_API_KEY to use AI services.", 503)
        self._owns_client = client is None
        self._client = client
        self._timeout = httpx.Timeout(settings.ai_timeout_seconds)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_client and self._client is not None:
            self._client.close()

    def _http_client(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(timeout=self._timeout, follow_redirects=False)
        return self._client

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            response = self._http_client().post(
                f"{self._base_url}/{path}",
                headers={"Authorization": f"Bearer {self._key}", "Accept": "application/json"},
                json=payload,
                timeout=self._timeout,
                # This remains explicit even when the caller supplied a client.
                follow_redirects=False,
            )
        except httpx.TimeoutException:
            raise ServiceError("ai_timeout", "The AI provider request timed out.", 504) from None
        except httpx.HTTPError:
            raise ServiceError(
                "ai_unavailable", "The AI provider could not be reached.", 502
            ) from None
        except ImportError:
            raise ServiceError(
                "ai_not_configured",
                "The configured AI network transport is unavailable. Install the locked dependencies.",
                503,
            ) from None

        if response.status_code in {401, 403}:
            raise ServiceError(
                "ai_authentication_failed",
                "The AI provider rejected the configured credentials or model access.",
                502,
            )
        if response.status_code == 429:
            raise ServiceError(
                "ai_rate_limited", "The AI provider rate limit or quota was reached.", 429
            )
        if response.status_code in {408, 504}:
            raise ServiceError("ai_timeout", "The AI provider request timed out.", 504)
        if response.status_code >= 500 or 300 <= response.status_code < 400:
            raise ServiceError(
                "ai_unavailable", "The AI provider returned an unavailable response.", 502
            )
        if not 200 <= response.status_code < 300:
            raise ServiceError(
                "ai_request_rejected",
                "The AI provider rejected the request. Check the configured model and input limits.",
                502,
            )
        try:
            result = response.json()
        except (ValueError, UnicodeError):
            raise _invalid_response("The AI provider returned invalid JSON.") from None
        if not isinstance(result, dict):
            raise _invalid_response("The AI provider returned an invalid response object.")
        return result

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not isinstance(texts, list) or any(
            not isinstance(text, str) or not text.strip() for text in texts
        ):
            raise ServiceError(
                "invalid_ai_input", "Embedding input must contain non-empty strings."
            )
        if not texts:
            return []
        model = self._settings.ai_embedding_model.strip()
        if not model:
            raise ServiceError(
                "ai_not_configured", "Set AI_EMBEDDING_MODEL to use embeddings.", 503
            )
        result = self._post("embeddings", {"model": model, "input": texts})
        rows = result.get("data")
        if not isinstance(rows, list) or len(rows) != len(texts):
            raise _invalid_response("The AI provider returned the wrong number of embeddings.")
        indexed: dict[int, list[float]] = {}
        dimensions: int | None = None
        for row in rows:
            if not isinstance(row, dict):
                raise _invalid_response("The AI provider returned an invalid embedding entry.")
            index = row.get("index")
            if (
                isinstance(index, bool)
                or not isinstance(index, int)
                or not 0 <= index < len(texts)
                or index in indexed
            ):
                raise _invalid_response("The AI provider returned invalid embedding indices.")
            vector = _vector(row.get("embedding"))
            if dimensions is not None and len(vector) != dimensions:
                raise _invalid_response(
                    "The AI provider returned inconsistent embedding dimensions."
                )
            dimensions = len(vector)
            indexed[index] = vector
        return [indexed[index] for index in range(len(texts))]

    def chat(self, messages: list[dict[str, str]]) -> str:
        if (
            not isinstance(messages, list)
            or not messages
            or any(
                not isinstance(message, dict)
                or message.get("role") not in {"system", "user", "assistant"}
                or not isinstance(message.get("content"), str)
                or not message["content"].strip()
                for message in messages
            )
        ):
            raise ServiceError(
                "invalid_ai_input", "Chat input must contain non-empty text messages."
            )
        model = self._settings.ai_chat_model.strip()
        if not model:
            raise ServiceError("ai_not_configured", "Set AI_CHAT_MODEL to use answers.", 503)
        result = self._post(
            "chat/completions",
            {
                "model": model,
                "messages": messages,
                "temperature": 0,
                "max_tokens": self._settings.ai_chat_max_tokens,
            },
        )
        choices = result.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise _invalid_response("The AI provider returned no chat choice.")
        choice = choices[0]
        if choice.get("finish_reason") == "length":
            raise ServiceError(
                "ai_response_truncated",
                "The AI answer exceeded its output limit. Increase AI_CHAT_MAX_TOKENS or narrow the question.",
                502,
            )
        if choice.get("finish_reason") not in {None, "stop"}:
            raise _invalid_response("The AI provider did not finish a usable text answer.")
        message = choice.get("message")
        if not isinstance(message, dict):
            raise _invalid_response("The AI provider returned no chat message.")
        content = message.get("content")
        if not isinstance(content, str) or not content.strip():
            raise _invalid_response("The AI provider returned an empty or non-text answer.")
        return content.strip()


    def chat_stream(self, messages: list[dict[str, str]]) -> Iterator[str]:
        """Yield actual provider text deltas; reject incomplete/malformed streams.

        The caller must exhaust or close the iterator, so httpx releases the socket.
        """
        if (not isinstance(messages, list) or not messages or any(
            not isinstance(m, dict) or m.get("role") not in {"system", "user", "assistant"}
            or not isinstance(m.get("content"), str) or not m["content"].strip()
            for m in messages
        )):
            raise ServiceError("invalid_ai_input", "Chat input must contain non-empty text messages.")
        payload = {
            "model": self._settings.ai_chat_model,
            "messages": messages,
            "temperature": 0,
            "max_tokens": self._settings.ai_chat_max_tokens,
            "stream": True,
        }
        try:
            with self._http_client().stream(
                "POST", f"{self._base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self._key}", "Accept": "text/event-stream"},
                json=payload, timeout=self._timeout, follow_redirects=False,
            ) as response:
                status = response.status_code
                if status in {401, 403}:
                    raise ServiceError("ai_authentication_failed", "The AI provider rejected credentials or model access.", 502)
                if status == 429:
                    raise ServiceError("ai_rate_limited", "The AI provider rate limit was reached.", 429)
                if status in {408, 504}:
                    raise ServiceError("ai_timeout", "The AI provider request timed out.", 504)
                if not 200 <= status < 300:
                    raise ServiceError("ai_unavailable", "The AI provider rejected the streaming request.", 502)
                done = False
                finished = False
                received_text = False
                data_lines: list[str] = []

                def consume(lines: list[str]):
                    nonlocal done, finished, received_text
                    if not lines:
                        return None
                    raw = "\n".join(lines).strip()
                    if raw == "[DONE]":
                        done = True
                        return None
                    try:
                        packet = json.loads(raw)
                    except (ValueError, TypeError):
                        raise _invalid_response("The AI provider returned malformed stream JSON.") from None
                    if not isinstance(packet, dict):
                        raise _invalid_response("The AI provider returned a malformed stream event.")
                    # Some OpenAI-compatible gateways forward the final token-usage
                    # chunk, whose choices array is empty by design. It is not a
                    # text delta and must not invalidate an otherwise good answer.
                    choices = packet.get("choices")
                    if choices == [] and isinstance(packet.get("usage"), dict):
                        return None
                    if not isinstance(choices, list) or not choices:
                        raise _invalid_response("The AI provider returned a malformed stream event.")
                    choice = choices[0]
                    if not isinstance(choice, dict):
                        raise _invalid_response("The AI provider returned a malformed stream choice.")
                    finish = choice.get("finish_reason")
                    if finish is not None:
                        if finish == "length":
                            raise ServiceError("ai_response_truncated", "The AI answer exceeded its output limit.", 502)
                        if finish != "stop":
                            raise _invalid_response("The AI provider did not finish a usable text answer.")
                        finished = True
                    delta = choice.get("delta")
                    if delta is None:
                        return None
                    if not isinstance(delta, dict):
                        raise _invalid_response("The AI provider returned a malformed text delta.")
                    content = delta.get("content")
                    if content is None:
                        return None
                    if not isinstance(content, str):
                        raise _invalid_response("The AI provider returned a non-text delta.")
                    if content:
                        received_text = True
                    return content or None

                for line in response.iter_lines():
                    if done:
                        break
                    if line == "":
                        part = consume(data_lines)
                        data_lines = []
                        if part:
                            yield part
                    elif line.startswith("data:"):
                        data_lines.append(line[5:].lstrip(" "))
                if data_lines and not done:
                    part = consume(data_lines)
                    if part:
                        yield part
                if not done or not finished or not received_text:
                    raise _invalid_response("The AI provider stream ended without a completed text answer.")
        except httpx.TimeoutException:
            raise ServiceError("ai_timeout", "The AI provider streaming request timed out.", 504) from None
        except httpx.HTTPError:
            raise ServiceError("ai_unavailable", "The AI provider streaming connection failed.", 502) from None
        except ImportError:
            raise ServiceError("ai_not_configured", "The configured AI transport is unavailable.", 503) from None
