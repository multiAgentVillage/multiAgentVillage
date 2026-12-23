"""OpenAI-compatible Chat LLM and Embedding adapters, plus deterministic test doubles."""
from collections.abc import Awaitable, Callable, Sequence
import logging
import math
import time

import httpx

from app.ports.model_gateway import (
    EmbeddingRequest, EmbeddingResponse, EmbeddingUnavailable,
    InvalidModelOutput, ModelRequest, ModelResponse, ModelTimeout, ModelUnavailable,
)

logger = logging.getLogger(__name__)


def _endpoint(base_url: str, suffix: str) -> str:
    trimmed = base_url.strip().rstrip("/")
    if not trimmed:
        raise ValueError("Provider base_url must not be empty")
    if trimmed.endswith(suffix):
        return trimmed
    return f"{trimmed}{suffix}"


def _optional_nonnegative_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


class OpenAICompatibleProviderAdapter:
    """Single-attempt OpenAI-compatible Chat Completions adapter (never logs secrets)."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_seconds: float = 20.0,
        provider_name: str = "openai_compatible",
        client: httpx.AsyncClient | None = None,
        max_http_requests: int | None = None,
    ) -> None:
        self.url = _endpoint(base_url, "/chat/completions")
        self.max_http_requests = max_http_requests
        self.http_requests = 0
        self.blocked = False
        self._api_key = api_key
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.provider_name = provider_name
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout_seconds)

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    async def generate(self, request: ModelRequest) -> ModelResponse:
        messages: list[dict[str, str]] = []
        if request.system_prompt:
            messages.append({"role": "system", "content": request.system_prompt})
        for stimulus, decision in request.history:
            messages.extend(({"role": "user", "content": stimulus},
                             {"role": "assistant", "content": decision}))
        messages.append({"role": "user", "content": request.prompt})
        body: dict[str, object] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": request.max_output_tokens,
            "temperature": request.temperature,
        }
        if self.url == "https://api.deepseek.com/chat/completions" and self.model == "deepseek-flash":
            body["thinking"] = {"type": "disabled"}
        if self.provider_name == "openai":
            body["max_completion_tokens"] = body.pop("max_tokens")
            body.pop("temperature")
            body["reasoning_effort"] = "none"
        if self.provider_name == "qwen":
            body["enable_thinking"] = False
        if request.json_mode:
            body["response_format"] = {"type": "json_object"}

        started = time.monotonic()
        response = await self._post(body)
        # Gracefully fall back if an OpenAI-compatible server rejects response_format.
        if (
            response.status_code == 400
            and "response_format" in body
            and "response_format" in response.text.lower()
        ):
            if request.single_attempt:
                raise ModelUnavailable("format unsupported", retryable=False, error_code="unsupported_format")
            fallback_body = {k: v for k, v in body.items() if k != "response_format"}
            response = await self._post(fallback_body)

        latency_ms = max(0, int((time.monotonic() - started) * 1000))
        if response.status_code == 429 and "insufficient_quota" in response.text:
            raise ModelUnavailable("quota depleted", retryable=False, error_code="insufficient_quota")
        if response.status_code == 429:
            raise ModelUnavailable("upstream rate limited", retryable=True, error_code="http_429")
        if response.status_code >= 500:
            raise ModelUnavailable(
                f"upstream server error ({response.status_code})",
                retryable=True,
                error_code=f"http_{response.status_code}",
            )
        if response.status_code >= 400:
            raise ModelUnavailable(
                f"upstream rejected request ({response.status_code})",
                retryable=False,
                error_code=f"http_{response.status_code}",
            )

        try:
            payload = response.json()
        except ValueError as error:
            raise InvalidModelOutput("upstream response is not valid JSON") from error

        choices = payload.get("choices") if isinstance(payload, dict) else None
        if not isinstance(choices, list) or not choices:
            raise InvalidModelOutput("upstream response contains no choices")
        first = choices[0]
        message = first.get("message") if isinstance(first, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list):
            parts = [item.get("text", "") for item in content if isinstance(item, dict)]
            content = "".join(part for part in parts if isinstance(part, str))
        if not isinstance(content, str) or not content.strip():
            raise InvalidModelOutput("upstream response message content is empty")

        usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
        input_tokens = _optional_nonnegative_int(usage.get("prompt_tokens"))
        output_tokens = _optional_nonnegative_int(usage.get("completion_tokens"))
        model_name = payload.get("model") if isinstance(payload.get("model"), str) else self.model
        fingerprint = payload.get("system_fingerprint")
        model_version = fingerprint if isinstance(fingerprint, str) and fingerprint else None

        return ModelResponse(
            text=content,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            provider=self.provider_name,
            model_name=model_name,
            model_version=model_version,
            latency_ms=latency_ms,
        )

    async def _post(self, body: dict[str, object]) -> httpx.Response:
        # No await between checking and counting. Format fallback also passes through this gate.
        if self.blocked or (self.max_http_requests is not None and self.http_requests >= self.max_http_requests):
            self.blocked = True
            raise ModelUnavailable("HTTP request guard", retryable=False, error_code="request_guard")
        self.http_requests += 1
        try:
            response = await self._client.post(
                self.url,
                json=body,
                headers=self._headers(),
                timeout=self.timeout_seconds,
            )
            if self.max_http_requests is not None and response.status_code in (401, 402, 403, 404):
                self.blocked = True
            return response
        except httpx.TimeoutException as error:
            logger.warning("LLM request timed out provider=%s model=%s", self.provider_name, self.model)
            raise ModelTimeout("LLM request timed out") from error
        except httpx.HTTPError as error:
            logger.warning("LLM network error provider=%s model=%s kind=%s",
                           self.provider_name, self.model, type(error).__name__)
            raise ModelUnavailable("LLM network error", retryable=True, error_code="network_error") from error

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


class OpenAICompatibleEmbeddingAdapter:
    """Lightweight single-shot OpenAI-compatible /embeddings adapter (no retries)."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_seconds: float = 5.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.url = _endpoint(base_url, "/embeddings")
        self._api_key = api_key
        self.model = model
        self.timeout_seconds = timeout_seconds
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout_seconds)

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse:
        started = time.monotonic()
        model = request.model or self.model
        try:
            response = await self._client.post(
                self.url,
                json={"model": model, "input": list(request.texts)},
                headers=self._headers(),
                timeout=self.timeout_seconds,
            )
        except httpx.TimeoutException as error:
            raise EmbeddingUnavailable("embedding timed out", error_code="embedding_timeout") from error
        except httpx.HTTPError as error:
            raise EmbeddingUnavailable(
                f"embedding network error ({type(error).__name__})",
                error_code="embedding_network_error",
            ) from error

        latency_ms = max(0, int((time.monotonic() - started) * 1000))
        if response.status_code >= 400:
            raise EmbeddingUnavailable(
                f"embedding HTTP {response.status_code}",
                error_code=f"embedding_http_{response.status_code}",
            )
        try:
            payload = response.json()
        except ValueError as error:
            raise EmbeddingUnavailable("embedding invalid JSON", error_code="embedding_invalid_json") from error

        items = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(items, list) or len(items) != len(request.texts):
            raise EmbeddingUnavailable("embedding batch count mismatch", error_code="embedding_count_mismatch")

        ordered = sorted(
            items,
            key=lambda item: item.get("index", 0) if isinstance(item, dict) else 0,
        )
        vectors: list[tuple[float, ...]] = []
        expected_dim: int | None = None
        for item in ordered:
            raw_vec = item.get("embedding") if isinstance(item, dict) else None
            if not isinstance(raw_vec, list) or not raw_vec:
                raise EmbeddingUnavailable("embedding vector empty", error_code="embedding_empty_vector")
            parsed: list[float] = []
            for num in raw_vec:
                if not isinstance(num, (int, float)) or isinstance(num, bool) or not math.isfinite(float(num)):
                    raise EmbeddingUnavailable("embedding non-finite value", error_code="embedding_invalid_number")
                parsed.append(float(num))
            if expected_dim is None:
                expected_dim = len(parsed)
            elif len(parsed) != expected_dim:
                raise EmbeddingUnavailable("embedding dimension mismatch", error_code="embedding_dim_mismatch")
            vectors.append(tuple(parsed))

        resolved_model = payload.get("model") if isinstance(payload.get("model"), str) and payload.get("model") else model
        return EmbeddingResponse(vectors=tuple(vectors), model=resolved_model, latency_ms=latency_ms)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


class ProviderAdapter(OpenAICompatibleProviderAdapter):
    """Canonical exported adapter alias per v3 contracts."""


class FakeModelGateway:
    """Deterministic test double supporting queued responses, exceptions, or handlers."""

    def __init__(
        self,
        responses: Sequence[ModelResponse | Exception] | None = None,
        *,
        handler: Callable[[ModelRequest], ModelResponse | Awaitable[ModelResponse]] | None = None,
    ) -> None:
        self._queue = list(responses or ())
        self._handler = handler
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if self._handler is not None:
            result = self._handler(request)
            if isinstance(result, ModelResponse):
                return result
            return await result
        if not self._queue:
            raise NotImplementedError("Supply an explicit deterministic response in tests")
        item = self._queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeEmbeddingGateway:
    """Deterministic embedding double for semantic retrieval and fallback tests."""

    def __init__(
        self,
        *,
        handler: Callable[[EmbeddingRequest], EmbeddingResponse | Awaitable[EmbeddingResponse]] | None = None,
        error: Exception | None = None,
        model: str = "fake-embed-v1",
    ) -> None:
        self._handler = handler
        self._error = error
        self.model = model
        self.requests: list[EmbeddingRequest] = []

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse:
        self.requests.append(request)
        if self._error is not None:
            raise self._error
        if self._handler is not None:
            result = self._handler(request)
            if isinstance(result, EmbeddingResponse):
                return result
            return await result
        raise NotImplementedError("Supply an explicit deterministic embedding handler in tests")
