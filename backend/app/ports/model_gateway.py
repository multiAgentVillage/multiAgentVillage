"""Adapter target: provider-neutral chat LLM and embedding request/response contracts."""
from typing import Protocol

from pydantic import Field, StrictBool, StrictStr

from app.domain.contract_types import ContractModel, NonNegativeInt, PositiveInt


class ModelUnavailable(Exception):
    """ProviderAdapter maps provider/network failures to this error."""

    def __init__(self, message: str = "model_unavailable", *, retryable: bool = True, error_code: str = "model_unavailable") -> None:
        super().__init__(message)
        self.retryable = retryable
        self.error_code = error_code


class ModelTimeout(ModelUnavailable):
    """Timeout waiting for an upstream model response."""

    def __init__(self, message: str = "model_timeout", *, error_code: str = "model_timeout") -> None:
        super().__init__(message, retryable=True, error_code=error_code)


class InvalidModelOutput(Exception):
    """DecisionStrategy reports invalid structured action output separately."""

    def __init__(self, message: str = "invalid_model_output", *, error_code: str = "invalid_model_output") -> None:
        super().__init__(message)
        self.error_code = error_code


class EmbeddingUnavailable(Exception):
    """EmbeddingGateway reports any embedding failure so retrieval degrades seamlessly."""

    def __init__(self, message: str = "embedding_unavailable", *, error_code: str = "embedding_unavailable") -> None:
        super().__init__(message)
        self.error_code = error_code


class ModelRequest(ContractModel):
    # Ordered pairs enforce alternating user/assistant roles. No caller-provided system roles.
    history: tuple[tuple[StrictStr, StrictStr], ...] = Field(default=(), max_length=4)
    prompt: StrictStr
    max_output_tokens: PositiveInt
    system_prompt: StrictStr | None = None
    json_mode: StrictBool = True
    single_attempt: StrictBool = False
    temperature: float = 0.7


class ModelResponse(ContractModel):
    text: StrictStr
    input_tokens: NonNegativeInt | None
    output_tokens: NonNegativeInt | None
    provider: StrictStr | None = None
    model_name: StrictStr | None = None
    model_version: StrictStr | None = None
    latency_ms: NonNegativeInt | None = None


class EmbeddingRequest(ContractModel):
    texts: tuple[StrictStr, ...] = Field(min_length=1)
    model: StrictStr


class EmbeddingResponse(ContractModel):
    vectors: tuple[tuple[float, ...], ...]
    model: StrictStr
    latency_ms: NonNegativeInt | None = None


class ModelGateway(Protocol):
    async def generate(self, request: ModelRequest) -> ModelResponse: ...


class EmbeddingGateway(Protocol):
    async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse: ...
