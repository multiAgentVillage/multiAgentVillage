"""Compute agent intentions from consistent context, outside world locks, with safe rule fallback."""
import asyncio
from collections.abc import Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
import inspect
import logging
import time
from typing import Literal, Protocol

from app.cognition import host_speech
from app.cognition.continuity import COMPACT, compact_request, parse_compact
from app.cognition.llm_strategy import LLMDecisionStrategy
from app.cognition.output_diagnostics import describe_output
from app.cognition.prompts import PROMPT_VERSION
from app.domain.campus_world import apply_schedule_updates_to_items
from app.domain.contract_types import ContractModel
from app.domain.decisions import (
    ActionProposal, DecisionContext, MemoryImportanceUpdate, PersonalNote, RuleScheduleItem, ScheduleUpdate,
)
from app.domain.strategies import DecisionStrategy, RuleDecisionStrategy
from app.ports.model_gateway import InvalidModelOutput, ModelTimeout, ModelUnavailable

logger = logging.getLogger(__name__)
active_claim: ContextVar[tuple[str, int] | None] = ContextVar("active_claim", default=None)


def _routine_version(context: DecisionContext) -> str:
    if not context.campus_clock:
        return ""
    if context.cognition:
        return "-routine-4-cognitive-1"
    return "-routine-4" if any(a.activity_type for a in context.known_activities) else "-routine-1"


def _accepts_kwarg(func: object, name: str) -> bool:
    try:
        params = inspect.signature(func).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


def _needs_batch_plan(context: DecisionContext) -> bool:
    if clock := context.campus_clock:
        now = context.sim_time_ms
        return (
            context.model_allowed and context.simulation_mode == "hybrid" and context.agent_tier == "core"
            and not (context.active_conversation or context.current_action or context.ongoing_action)
            and not (context.cognition and context.cognition.conserve and context.daily_plan_done)
            and context.planning_attempts < 4 and context.planning_ready_at <= now
            and (not context.daily_plan_done or not any(
                clock.now(item.at_sim_time_ms).date() == clock.now(now).date()
                for item in context.future_schedules()
            ))
        )
    return (
        context.simulation_mode == "hybrid"
        and context.agent_tier == "core"
        and context.active_conversation is None
        and context.current_action is None
        and not context.future_schedules()
    )


def _merge_plan_into_context(
    context: DecisionContext, plan_updates: Sequence[ScheduleUpdate]
) -> DecisionContext:
    if not plan_updates:
        return context
    open_ids = {loc.location_id for loc in context.known_locations if loc.is_open}
    base_items = [item.model_dump(mode="json") for item in context.pending_schedules()]
    merged_dicts = apply_schedule_updates_to_items(
        base_items,
        plan_updates,
        sim_time_ms=context.sim_time_ms,
        open_location_ids=open_ids, campus=context.campus_clock is not None,
    )
    merged_schedule = tuple(RuleScheduleItem.model_validate(entry) for entry in merged_dicts)
    return context.model_copy(update={"schedule": merged_schedule})


class DecisionStatus(ContractModel):
    status: Literal["idle", "pending", "running", "failed"] = "idle"
    source: Literal["rule", "model", "human"] = "rule"
    summary: str | None = None
    error_code: str | None = None


class RuleStatus(ContractModel):
    mode: Literal["rule", "hybrid"] = "rule"
    status: Literal["ok", "degraded"] = "ok"
    failed_jobs: int = 0
    rejected_proposals: int = 0
    invalid_output: int = 0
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

    async def mark_invalid_output(self, call_id: str, error_code: str = "invalid_model_output",
                                  *, diagnostic: dict | None = None, sample: dict | None = None) -> None: ...


class ImportanceWriter(Protocol):
    async def update_importances(
        self,
        run_id: str,
        agent_id: str,
        updates: Sequence[MemoryImportanceUpdate],
    ) -> int: ...


def _invalid_reason(error):
    reason = str(error).lower()
    # Keep only fixed codes. Exception messages may include the model's own text.
    for prefix, code in (
        ("missing or invalid action", "missing_action"),
        ("unsupported action: 'continue_current'", "continue_as_action"),
        ("unsupported action:", "unknown_action"),
        ("model output json parse failed", "invalid_json"),
        ("model output does not contain", "no_json"),
        ("conflicting host action", "host_action"),
        ("conflicting continuation action", "continue_action"),
        ("continuation preserves deadline", "continue_duration"),
        ("no ongoing action", "continue_expired"),
        ("invalid public message", "public_message"),
        ("invalid activity target", "activity_target"),
        ("invalid activity_kind", "activity_kind"),
    ):
        if reason.startswith(prefix):
            return "invalid_model_output." + code
    for code, terms in (("conflict", ("conflict", "moving", "ongoing", "turn limit")),
                        ("target", ("target", "nearby")), ("message", ("message",)),
                        ("duration", ("duration", "deadline", "sleep"))):
        if any(t in reason for t in terms):
            return "invalid_model_output." + code
    return "invalid_model_output.format"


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
        llm_max_concurrency: int | None = None,
    ) -> None:
        self.personal = {}
        self.preferred = preferred
        self.rule = fallback or RuleDecisionStrategy()
        self.budget = budget
        self.importance_writer = importance_writer
        self.max_retries = max(0, max_retries)
        self.retry_backoff_seconds = max(0.0, retry_backoff_seconds)
        self.provider_name = provider_name
        self.model_name = model_name
        self.prompt_version = prompt_version
        if llm_max_concurrency is not None and llm_max_concurrency < 1:
            raise ValueError("llm_max_concurrency must be positive")
        self._llm_semaphore = (
            asyncio.Semaphore(llm_max_concurrency) if llm_max_concurrency is not None else None
        )

    @asynccontextmanager
    async def _llm_slot(self):
        if self._llm_semaphore is None:
            yield
            return
        async with self._llm_semaphore:
            yield

    async def decide(self, context: DecisionContext, *, job_id: str | None = None) -> ActionProposal:
        if context.personal_preset:
            if context.budget_exhausted and context.speech_task:
                return host_speech.continuation(context, "budget_exhausted")
            scoped = self.personal.get(context.personal_preset)
            if (context.model_allowed and scoped is not None and
                    await scoped.preferred.gateway.available(context.run_id)):
                return await scoped._dispatch(context, job_id=job_id)
            if context.speech_task:
                return host_speech.continuation(context, "rule_fallback")
            return await self.rule.decide(context)
        return await self._dispatch(context, job_id=job_id)

    async def _dispatch(self, context: DecisionContext, *, job_id: str | None) -> ActionProposal:
        if context.speech_task:
            if context.budget_exhausted:
                return host_speech.continuation(context, "budget_exhausted")
            if (not context.model_allowed or not isinstance(self.preferred, LLMDecisionStrategy)
                    or (context.consecutive_failures >= 3 and context.sim_time_ms < context.probe_at)):
                return host_speech.continuation(context, "rule_fallback")
        if context.campus_clock and context.trigger_event_type == "RuleRecovery":
            logger.warning("campus_rejection_recovery agent=%s", context.agent_id)
            return await self.rule.decide(context)
        if context.campus_clock and context.consecutive_failures >= 3 and context.sim_time_ms < context.probe_at:
            return await self.rule.decide(context)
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

    async def _reserve_budget(
        self,
        run_id: str,
        job_id: str,
        *,
        attempt: int,
        prompt_version: str | None,
        min_remaining: int = 1,
        context: DecisionContext | None = None,
    ) -> str | None:
        if self.budget is None:
            return None
        kwargs: dict = dict(
            attempt=attempt,
            provider=self.provider_name,
            model_name=self.model_name or None,
            prompt_version=prompt_version,
        )
        if _accepts_kwarg(self.budget.reserve, "min_remaining"):
            kwargs["min_remaining"] = min_remaining
        if context and context.campus_clock and _accepts_kwarg(self.budget.reserve, "campus_request"):
            kwargs["campus_request"] = (context, active_claim.get(), min_remaining == 2)
        return await self.budget.reserve(run_id, job_id, **kwargs)

    async def _record_invalid(self, call_id, ctx, phase, error, text):
        if not self.budget or not call_id:
            return
        category = _invalid_reason(error)
        code = category if phase == "decision" and ctx.campus_clock else error.error_code
        kwargs = {}
        try:
            if _accepts_kwarg(self.budget.mark_invalid_output, "diagnostic"):
                info, sample = describe_output(ctx, phase, error, text, category)
                kwargs = dict(diagnostic=info, sample=sample)
        except Exception:
            logger.warning("Cannot classify model output call_id=%s", call_id)
        try:
            await self.budget.mark_invalid_output(call_id, code, **kwargs)
        except Exception:
            logger.warning("Failed to annotate invalid model output call_id=%s", call_id)

    async def _run_batch_planning(
        self,
        strategy: LLMDecisionStrategy,
        context: DecisionContext,
        *,
        job_id: str | None,
        plain: bool = False,
    ) -> tuple[ScheduleUpdate, ...]:
        """Stage 1 single-shot, non-fatal dedicated batch schedule planner."""
        call_id: str | None = None
        plan_prompt_ver = getattr(strategy, "plan_prompt_version", "campus-v3-plan-1")
        plan_prompt_ver += _routine_version(context)
        plan_request = strategy.build_plan_request(context)
        if self.budget and job_id:
            plan_request = plan_request.model_copy(update={"single_attempt": True,
                                                           "json_mode": plan_request.json_mode and not plain})
        response = None
        async with self._llm_slot():
            if self.budget is not None and job_id is not None:
                call_id = await self._reserve_budget(
                    context.run_id,
                    job_id,
                    attempt=1,
                    prompt_version=plan_prompt_ver,
                    min_remaining=2, context=context,
                )
                if call_id is None:
                    logger.info(
                        "Skipping Stage 1 batch plan due to tight budget (<2 remaining) run_id=%s agent_id=%s job_id=%s",
                        context.run_id, context.agent_id, job_id,
                    )
                    return ()

            started = time.monotonic()
            status: Literal["succeeded", "failed", "timed_out", "cancelled"] = "failed"
            error_code: str | None = None
            in_tokens: int | None = None
            out_tokens: int | None = None
            resp_model: str | None = None
            resp_version: str | None = None

            try:
                response = (await strategy.gateway.generate_reserved(plan_request, call_id) if context.personal_preset
                            else await strategy.gateway.generate(plan_request))
                status = "succeeded"
                in_tokens = response.input_tokens
                out_tokens = response.output_tokens
                resp_model = response.model_name
                resp_version = response.model_version
            except ModelTimeout as err:
                status = "timed_out"
                error_code = err.error_code
                logger.warning("Stage 1 batch plan timed out run_id=%s agent_id=%s", context.run_id, context.agent_id)
            except ModelUnavailable as err:
                status = "failed"
                error_code = err.error_code
                logger.warning(
                    "Stage 1 batch plan unavailable run_id=%s agent_id=%s code=%s",
                    context.run_id, context.agent_id, err.error_code,
                )
            except InvalidModelOutput as err:
                status = "failed"
                error_code = err.error_code
                logger.warning("Stage 1 batch plan malformed run_id=%s agent_id=%s", context.run_id, context.agent_id)
            except asyncio.CancelledError:
                status = "cancelled"
                error_code = "cancelled"
                raise
            except Exception as err:
                status = "failed"
                error_code = type(err).__name__[:128]
                logger.exception("Unexpected Stage 1 batch plan error run_id=%s agent_id=%s", context.run_id, context.agent_id)
            finally:
                if self.budget is not None and call_id is not None:
                    elapsed = max(0, int((time.monotonic() - started) * 1000))
                    final_latency = (
                        response.latency_ms
                        if (response is not None and response.latency_ms is not None)
                        else elapsed
                    )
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

        if error_code == "unsupported_format" and not plain:
            return await self._run_batch_planning(strategy, context, job_id=job_id, plain=True)
        if response is None:
            return ()
        try:
            updates = strategy.parse_plan_response(response, context)
            if context.campus_clock:
                if call_id and job_id and hasattr(self.budget, "record_plan_size"):
                    await self.budget.record_plan_size(job_id, call_id, len(updates))
                logger.info("campus_plan agent=%s cycle=%s items=%d", context.agent_id,
                            context.campus_clock.cycle(context.sim_time_ms), len(updates))
            return updates
        except InvalidModelOutput as err:
            logger.warning(
                "Invalid Stage 1 batch plan JSON, skipping plan run_id=%s agent_id=%s reason=%s",
                context.run_id, context.agent_id, _invalid_reason(err),
            )
            await self._record_invalid(call_id, context, "plan", err, response.text)
            return ()

    async def _transient(self, context: DecisionContext) -> ActionProposal:
        clock = context.campus_clock
        item = context.next_schedule()
        if clock and context.consecutive_failures >= 2:
            logger.warning("campus_degraded agent=%s failures=%d", context.agent_id, context.consecutive_failures + 1)
        if not clock or context.consecutive_failures >= 2 or context.current_action or context.active_conversation:
            return await self.rule.decide(context)
        if current := context.ongoing_action:
            return ActionProposal(agent_id=context.agent_id, source="rule", action=current.type,
                                  continue_current=current.action_id, target=current.activity_id,
                                  summary="维持当前行动")
        if item and item.at_sim_time_ms <= context.sim_time_ms:
            return await self.rule.decide(context)
        until = context.sim_time_ms + clock.duration(10)
        return ActionProposal(agent_id=context.agent_id, source="rule", action="WAIT", target=None,
                              activity_kind="other", summary="短暂等待",
                              until_sim_time_ms=min(until, item.at_sim_time_ms) if item else until)

    async def _reflect(self, strategy, context, job_id):
        if not context.cognition or not job_id or not self.budget:
            return ()
        batch = compact_request(context)
        if not batch:
            return ()
        request, shown, prior = batch
        async with self._llm_slot():
            call = await self._reserve_budget(context.run_id, job_id, attempt=1, prompt_version=COMPACT,
                                              min_remaining=3, context=context)
            if not call:
                return ()
            response = error = None
            status = "failed"
            start = time.monotonic()
            try:
                response = (await strategy.gateway.generate_reserved(request, call) if context.personal_preset
                            else await strategy.gateway.generate(request))
                status = "succeeded"
            except asyncio.CancelledError:
                status, error = "cancelled", "cancelled"
                raise
            except (ModelUnavailable, InvalidModelOutput) as exc:
                if isinstance(exc, ModelTimeout):
                    status = "timed_out"
                error = exc.error_code
            except Exception:
                error = "reflection_unavailable"
            finally:
                await self.budget.settle(call, context.run_id, request_status=status,
                    latency_ms=int((time.monotonic() - start) * 1000),
                    input_tokens=response.input_tokens if response else None,
                    output_tokens=response.output_tokens if response else None, error_code=error,
                    model_name=response.model_name if response else None,
                    model_version=response.model_version if response else None)
        if not response:
            return ()
        try:
            return parse_compact(response.text, shown, prior)
        except InvalidModelOutput as exc:
            await self._record_invalid(call, context, "reflection", exc, response.text)
            return ()

    async def _decide_with_llm(
        self,
        strategy: LLMDecisionStrategy,
        context: DecisionContext,
        *,
        job_id: str | None,
    ) -> ActionProposal:
        speech = context.speech_task
        reflections = ()
        if not speech and context.cognition:
            if context.max_input_tokens_per_call < 1800:
                return await self.rule.decide(context)
            reflections = await self._reflect(strategy, context, job_id)
            if reflections:
                notes = {n.item_id: n for n in context.cognition.notes}
                notes.update((n.item_id, n) for n in reflections if n.kind != "compact")
                context = context.model_copy(update={"cognition": context.cognition.model_copy(
                    update={"notes": tuple(notes.values())})})
        plan_updates: tuple[ScheduleUpdate, ...] = ()
        if context.campus_clock and context.planning_ready_at > context.sim_time_ms:
            logger.info("campus_plan_cooldown agent=%s ready_ms=%d", context.agent_id, context.planning_ready_at)
        if not speech and strategy.parse_proposal is None and context.consecutive_failures < 3 and _needs_batch_plan(context):
            plan_updates = await self._run_batch_planning(strategy, context, job_id=job_id)

        decision_context = _merge_plan_into_context(context, plan_updates) if plan_updates else context

        def _attach_plan(proposal: ActionProposal) -> ActionProposal:
            if reflections:
                proposal = proposal.model_copy(update={
                    "personal_notes": (*reflections, *proposal.personal_notes)})
            if not plan_updates:
                return proposal
            return proposal.model_copy(update={"schedule_updates": (*plan_updates, *proposal.schedule_updates)})

        request = host_speech.build_speech_request(context) if speech else strategy.build_request(decision_context)
        response = None
        last_call_id: str | None = None
        prompt_ver = getattr(strategy, "prompt_version", self.prompt_version)
        if speech:
            prompt_ver = host_speech.PROMPT_VERSION
        else:
            prompt_ver += _routine_version(context)

        if self.budget and job_id:
            request = request.model_copy(update={"single_attempt": True})
        retries = 0
        for attempt in range(1, self.max_retries + 3):
            call_id: str | None = None
            retryable = False
            async with self._llm_slot():
                if self.budget is not None and job_id is not None:
                    call_id = await self._reserve_budget(
                        decision_context.run_id,
                        job_id,
                        attempt=attempt,
                        prompt_version=prompt_ver,
                        min_remaining=1, context=decision_context,
                    )
                    if call_id is None:
                        logger.info(
                            "LLM budget exhausted or run inactive; falling back to rules run_id=%s agent_id=%s job_id=%s",
                            decision_context.run_id, decision_context.agent_id, job_id,
                        )
                        if speech:
                            return host_speech.continuation(context, "reservation_denied")
                        return _attach_plan(await self.rule.decide(decision_context))

                started = time.monotonic()
                status: Literal["succeeded", "failed", "timed_out", "cancelled"] = "failed"
                error_code: str | None = None
                in_tokens: int | None = None
                out_tokens: int | None = None
                resp_model: str | None = None
                resp_version: str | None = None

                try:
                    response = (await strategy.gateway.generate_reserved(request, call_id) if context.personal_preset
                                else await strategy.gateway.generate(request))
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
                        decision_context.run_id, decision_context.agent_id, attempt,
                    )
                except ModelUnavailable as err:
                    status = "failed"
                    error_code = err.error_code
                    retryable = err.retryable
                    logger.warning(
                        "LLM unavailable run_id=%s agent_id=%s attempt=%s code=%s",
                        decision_context.run_id, decision_context.agent_id, attempt, err.error_code,
                    )
                except InvalidModelOutput as err:
                    status = "failed"
                    error_code = err.error_code
                    retryable = False
                    logger.warning(
                        "LLM returned malformed payload run_id=%s agent_id=%s attempt=%s",
                        decision_context.run_id, decision_context.agent_id, attempt,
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
                        decision_context.run_id, decision_context.agent_id, attempt,
                    )
                finally:
                    if self.budget is not None and call_id is not None:
                        elapsed = max(0, int((time.monotonic() - started) * 1000))
                        final_latency = response.latency_ms if (response is not None and response.latency_ms is not None) else elapsed
                        await self.budget.settle(
                            call_id,
                            decision_context.run_id,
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
            if speech:
                return host_speech.continuation(context, error_code or "provider_error")
            if error_code == "unsupported_format" and request.json_mode:
                request = request.model_copy(update={"json_mode": False})
                continue
            if retryable and retries < self.max_retries:
                retries += 1
                if self.retry_backoff_seconds > 0:
                    await asyncio.sleep(self.retry_backoff_seconds * attempt)
                continue
            return _attach_plan(await self._transient(decision_context))

        if response is None:
            return _attach_plan(await self._transient(decision_context))

        if speech:
            try:
                message, result = host_speech.parse_speech(response.text)
            except InvalidModelOutput as err:
                await self._record_invalid(last_call_id, context, "speech", err, response.text)
                return host_speech.continuation(context, err.error_code)
            return host_speech.continuation(context, result, message)

        try:
            outcome = strategy.parse_response(response, decision_context)
        except InvalidModelOutput as err:
            logger.warning(
                "Invalid LLM decision JSON, falling back to rules run_id=%s agent_id=%s reason=%s",
                decision_context.run_id, decision_context.agent_id, _invalid_reason(err),
            )
            await self._record_invalid(last_call_id, decision_context, "decision", err, response.text)
            return _attach_plan(await self._transient(decision_context))

        if outcome.importance_updates and context.cognition:
            ratings = tuple(PersonalNote(item_id="rating-" + r.memory_id, kind="rating",
                            text=str(r.importance), refs=(r.memory_id,)) for r in outcome.importance_updates)
            return _attach_plan(outcome.proposal.model_copy(update={
                "personal_notes": (*outcome.proposal.personal_notes, *ratings)}))
        if outcome.importance_updates and self.importance_writer is not None:
            try:
                await self.importance_writer.update_importances(
                    decision_context.run_id, decision_context.agent_id, outcome.importance_updates,
                )
            except Exception:
                logger.warning(
                    "Failed to write back memory importance updates run_id=%s agent_id=%s",
                    decision_context.run_id, decision_context.agent_id,
                )

        if context.campus_clock and context.consecutive_failures >= 3:
            logger.info("campus_recovered agent=%s", context.agent_id)
        return _attach_plan(outcome.proposal)
