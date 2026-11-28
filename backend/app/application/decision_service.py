"""Compute agent intentions from consistent context, outside world locks, with safe rule fallback."""
import asyncio
from collections.abc import Sequence
import logging
import time
from typing import Literal, Protocol

from app.cognition.llm_strategy import LLMDecisionStrategy
from app.cognition.prompts import PROMPT_VERSION
from app.domain.contract_types import ContractModel
from app.domain.decisions import ActionProposal, DecisionContext, MemoryImportanceUpdate
from app.domain.strategies import DecisionStrategy, RuleDecisionStrategy
from app.ports.model_gateway import InvalidModelOutput, ModelTimeout, ModelUnavailable

logger = logging.getLogger(__name__)


class DecisionStatus(ContractModel):
    status: Literal["idle", "pending", "running", "failed"] = "idle"
    source: Literal["rule", "model"] = "rule"
    summary: str | None = None
    error_code: str | None = None


class RuleStatus(ContractModel):
    mode: Literal["rule", "hybrid"] = "rule"
    status: Literal["ok", "degraded"] = "ok"
    failed_jobs: int = 0
    message: str | None = None


class BudgetCoordinator(Protocol):
    async def reserve(
        self,
        run_id: str,
        job_id: str,
        *,
        attempt: int,
        provider: str | None,
        model_name: str | None,
        prompt_version: str | None,
    ) -> str | None: ...

    async def settle(
        self,
        call_id: str,
        run_id: str,
        *,
        request_status: Literal["succeeded", "failed", "timed_out", "cancelled"],
        latency_ms: int | None,
        input_tokens: int | None,
        output_tokens: int | None,
        error_code: str | None = None,
        model_name: str | None = None,
        model_version: str | None = None,
    ) -> bool: ...

    async def mark_invalid_output(self, call_id: str, error_code: str = "invalid_model_output") -> None: ...


class ImportanceWriter(Protocol):
    async def update_importances(
        self,
        run_id: str,
        agent_id: str,
        updates: Sequence[MemoryImportanceUpdate],
    ) -> int: ...


class DecisionService:
    def __init__(
        self,
        preferred: DecisionStrategy | None = None,
        fallback: DecisionStrategy | None = None,
        *,
        budget: BudgetCoordinator | None = None,
        importance_writer: ImportanceWriter | None = None,
        max_retries: int = 1,
        retry_backoff_seconds: float = 0.5,
        provider_name: str = "openai_compatible",
        model_name: str = "",
        prompt_version: str = PROMPT_VERSION,
    ) -> None:
        self.preferred = preferred
        self.rule = fallback or RuleDecisionStrategy()
        self.budget = budget
        self.importance_writer = importance_writer
        self.max_retries = max(0, max_retries)
        self.retry_backoff_seconds = max(0.0, retry_backoff_seconds)
        self.provider_name = provider_name
        self.model_name = model_name
        self.prompt_version = prompt_version

    async def decide(self, context: DecisionContext, *, job_id: str | None = None) -> ActionProposal:
        if not context.model_allowed or self.preferred is None:
            return await self.rule.decide(context)

        if isinstance(self.preferred, LLMDecisionStrategy):
            return await self._decide_with_llm(self.preferred, context, job_id=job_id)

        try:
            return await self.preferred.decide(context)
        except (ModelUnavailable, InvalidModelOutput) as error:
            logger.warning(
                "Preferred strategy failed, falling back to rules run_id=%s agent_id=%s error=%s",
                context.run_id, context.agent_id, error,
            )
            return await self.rule.decide(context)

    async def _decide_with_llm(
        self,
        strategy: LLMDecisionStrategy,
        context: DecisionContext,
        *,
        job_id: str | None,
    ) -> ActionProposal:
        request = strategy.build_request(context)
        response = None
        last_call_id: str | None = None
        prompt_ver = getattr(strategy, "prompt_version", self.prompt_version)

        for attempt in range(1, self.max_retries + 2):
            call_id: str | None = None
            if self.budget is not None and job_id is not None:
                call_id = await self.budget.reserve(
                    context.run_id,
                    job_id,
                    attempt=attempt,
                    provider=self.provider_name,
                    model_name=self.model_name or None,
                    prompt_version=prompt_ver,
                )
                if call_id is None:
                    logger.info(
                        "LLM budget exhausted or run inactive; falling back to rules run_id=%s agent_id=%s job_id=%s",
                        context.run_id, context.agent_id, job_id,
                    )
                    return await self.rule.decide(context)

            started = time.monotonic()
            status: Literal["succeeded", "failed", "timed_out", "cancelled"] = "failed"
            error_code: str | None = None
            in_tokens: int | None = None
            out_tokens: int | None = None
            resp_model: str | None = None
            resp_version: str | None = None
            retryable = False

            try:
                response = await strategy.gateway.generate(request)
                status = "succeeded"
                in_tokens = response.input_tokens
                out_tokens = response.output_tokens
                resp_model = response.model_name
                resp_version = response.model_version
                last_call_id = call_id
            except ModelTimeout as err:
                status = "timed_out"
                error_code = err.error_code
                retryable = err.retryable
                logger.warning(
                    "LLM timed out run_id=%s agent_id=%s attempt=%s",
                    context.run_id, context.agent_id, attempt,
                )
            except ModelUnavailable as err:
                status = "failed"
                error_code = err.error_code
                retryable = err.retryable
                logger.warning(
                    "LLM unavailable run_id=%s agent_id=%s attempt=%s code=%s",
                    context.run_id, context.agent_id, attempt, err.error_code,
                )
            except InvalidModelOutput as err:
                status = "failed"
                error_code = err.error_code
                retryable = False
                logger.warning(
                    "LLM returned malformed payload run_id=%s agent_id=%s attempt=%s",
                    context.run_id, context.agent_id, attempt,
                )
            except asyncio.CancelledError:
                status = "cancelled"
                error_code = "cancelled"
                raise
            except Exception as err:
                status = "failed"
                error_code = type(err).__name__[:128]
                retryable = False
                logger.exception(
                    "Unexpected LLM error run_id=%s agent_id=%s attempt=%s",
                    context.run_id, context.agent_id, attempt,
                )
            finally:
                if self.budget is not None and call_id is not None:
                    elapsed = max(0, int((time.monotonic() - started) * 1000))
                    final_latency = response.latency_ms if (response is not None and response.latency_ms is not None) else elapsed
                    await self.budget.settle(
                        call_id,
                        context.run_id,
                        request_status=status,
                        latency_ms=final_latency,
                        input_tokens=in_tokens,
                        output_tokens=out_tokens,
                        error_code=error_code,
                        model_name=resp_model,
                        model_version=resp_version,
                    )

            if response is not None:
                break
            if retryable and attempt <= self.max_retries:
                if self.retry_backoff_seconds > 0:
                    await asyncio.sleep(self.retry_backoff_seconds * attempt)
                continue
            return await self.rule.decide(context)

        if response is None:
            return await self.rule.decide(context)

        try:
            outcome = strategy.parse_response(response, context)
        except InvalidModelOutput as err:
            logger.warning(
                "Invalid LLM decision JSON, falling back to rules run_id=%s agent_id=%s reason=%s",
                context.run_id, context.agent_id, err,
            )
            if self.budget is not None and last_call_id is not None:
                try:
                    await self.budget.mark_invalid_output(last_call_id, err.error_code)
                except Exception:
                    logger.warning("Failed to annotate invalid_model_output on call_id=%s", last_call_id)
            return await self.rule.decide(context)

        if outcome.importance_updates and self.importance_writer is not None:
            try:
                await self.importance_writer.update_importances(
                    context.run_id, context.agent_id, outcome.importance_updates,
                )
            except Exception:
                logger.warning(
                    "Failed to write back memory importance updates run_id=%s agent_id=%s",
                    context.run_id, context.agent_id,
                )

        return outcome.proposal
