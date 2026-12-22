"""Orchestrate concurrent durable claims without holding world locks during LLM/rule calculation."""
import asyncio
from contextlib import suppress
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import inspect
import logging
from typing import Protocol

from app.application.decision_service import DecisionService, active_claim
from app.domain.decisions import ActionProposal, DecisionContext
from app.ports.repositories import RuleContextReader

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class JobClaim:
    job_id: str
    run_id: str
    agent_id: str
    run_epoch: int
    token: str
    attempt: int
    source_event_id: str | None = None
    source_event_type: str | None = None
    activity_stimuli: tuple[str, ...] = ()
    wake_reasons: tuple[str, ...] = ()


class RuleJobStore(Protocol):
    async def wake_due(self) -> int: ...
    async def claim(self) -> JobClaim | None: ...
    async def record_context(self, claim: JobClaim, context: DecisionContext) -> bool: ...
    async def complete(self, claim: JobClaim, context: DecisionContext, proposal: ActionProposal) -> bool: ...
    async def fail(self, claim: JobClaim, error_code: str) -> bool: ...


def _accepts_kwarg(func: object, name: str) -> bool:
    try:
        params = inspect.signature(func).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


class RuleJobWorker:
    """Async in-flight task pool bounded by max_concurrency (5A)."""

    def __init__(
        self,
        jobs: RuleJobStore,
        reader: RuleContextReader,
        decisions: DecisionService,
        *,
        max_concurrency: int = 6,
        reclaim_orphans: Callable[[], Awaitable[int]] | None = None,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be positive")
        self.jobs = jobs
        self.reader = reader
        self.decisions = decisions
        self.max_concurrency = max_concurrency
        self.reclaim_orphans = reclaim_orphans
        self._reader_takes_trigger = _accepts_kwarg(reader.load, "trigger_event_id")
        self._decisions_takes_job = _accepts_kwarg(decisions.decide, "job_id")

    async def _load_context(self, claim: JobClaim) -> DecisionContext:
        if self._reader_takes_trigger:
            context = await self.reader.load(
                claim.run_id,
                claim.agent_id,
                trigger_event_id=claim.source_event_id,
                trigger_event_type=claim.source_event_type,
            )
            if claim.wake_reasons:
                context = context.model_copy(update={
                    "wake_reasons": tuple(sorted(set(context.wake_reasons) | set(claim.wake_reasons)))
                })
            if claim.activity_stimuli:
                summary = "、".join(claim.activity_stimuli)
                return context.model_copy(update={
                    "trigger_summary": f"{context.trigger_summary or ''} 关注活动变化 {summary}".strip()
                })
            return context
        return await self.reader.load(claim.run_id, claim.agent_id)

    async def _decide(self, context: DecisionContext, claim: JobClaim) -> ActionProposal:
        if self._decisions_takes_job:
            return await self.decisions.decide(context, job_id=claim.job_id)
        return await self.decisions.decide(context)

    async def _keep_lease(self, claim: JobClaim, owner: asyncio.Task) -> None:
        try:
            while True:
                await asyncio.sleep(20)
                if not await self.jobs.renew(claim):
                    owner.cancel()
                    return
        except Exception:
            logger.exception("Lease renewal failed job_id=%s", claim.job_id)
            owner.cancel()

    async def _execute_claim(self, claim: JobClaim) -> None:
        token = active_claim.set((claim.token, claim.attempt))
        owner = asyncio.current_task()
        heartbeat = asyncio.create_task(self._keep_lease(claim, owner)) if hasattr(self.jobs, "renew") else None
        try:
            context = await self._load_context(claim)
            if await self.jobs.record_context(claim, context):
                proposal = await self._decide(context, claim)
                await self.jobs.complete(claim, context, proposal)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(
                "Decision task failed run_id=%s job_id=%s attempt=%s",
                claim.run_id, claim.job_id, claim.attempt,
            )
            await self.jobs.fail(claim, "rule_execution_failed")
        finally:
            active_claim.reset(token)
            if heartbeat:
                heartbeat.cancel()
                with suppress(asyncio.CancelledError):
                    await heartbeat

    async def process_once(self, limit: int = 16) -> int:
        """Claim up to limit jobs and run them concurrently bounded by max_concurrency."""
        await self.jobs.wake_due()
        count = 0
        while count < limit:
            claims = []
            for _ in range(min(limit-count, self.max_concurrency)):
                claim = await self.jobs.claim()
                if claim is None:
                    break
                claims.append(claim)
            if not claims:
                break
            await asyncio.gather(*(self._execute_claim(item) for item in claims))
            count += len(claims)
        return count

    async def run(self, stop: asyncio.Event, *, poll_interval_seconds: float = 0.25) -> None:
        """Continuous in-flight worker pool: slow LLM calls never block free concurrency slots."""
        if self.reclaim_orphans is not None:
            try:
                await self.reclaim_orphans()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Startup orphan reservation reclaim failed; continuing")

        in_flight: set[asyncio.Task[None]] = set()
        stop_waiter = asyncio.create_task(stop.wait())
        try:
            while not stop.is_set():
                done_now = {task for task in in_flight if task.done()}
                for task in done_now:
                    in_flight.discard(task)
                    if not task.cancelled() and task.exception() is not None:
                        logger.error("Unhandled task failure in RuleJobWorker", exc_info=task.exception())

                try:
                    await self.jobs.wake_due()
                    while len(in_flight) < self.max_concurrency and not stop.is_set():
                        claim = await self.jobs.claim()
                        if claim is None:
                            break
                        in_flight.add(asyncio.create_task(self._execute_claim(claim)))
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("Decision worker scheduling step failed; will retry")

                if stop.is_set():
                    break
                wait_targets: set[asyncio.Task] = {stop_waiter, *in_flight}
                await asyncio.wait(
                    wait_targets,
                    timeout=poll_interval_seconds,
                    return_when=asyncio.FIRST_COMPLETED,
                )
        finally:
            stop_waiter.cancel()
            for task in in_flight:
                task.cancel()
            if in_flight:
                await asyncio.gather(*in_flight, return_exceptions=True)
