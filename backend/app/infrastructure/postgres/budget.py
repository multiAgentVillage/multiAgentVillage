"""Per-HTTP-request atomic LLM budget reservation, settlement, and orphan reservation recovery."""
import asyncio
import logging
from typing import Literal
from uuid import uuid4

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.campus_clock import clock_for, sleeping
from app.cognition.continuity import COMPACT
from app.infrastructure.postgres.models import AgentState, DecisionJob, ModelCall, Run
from app.infrastructure.redis.diagnostics import OutputSamples

logger = logging.getLogger(__name__)
TERMINAL_RUN_STATUSES = ("FINISHED", "FAILED")


def quota(run):
    """No wall clock, no rollover write. Fractions stay in the total until released."""
    options = run.config_snapshot.get("cognition") or {}
    days = options.get("budget_days", 1)
    if days <= 1:
        return run.max_model_requests, False
    clock = clock_for(run.config_snapshot)
    day, elapsed = divmod(run.sim_time_ms * clock.time_multiplier, 86_400_000)
    ceiling = run.max_model_requests * min(day + 1, days) // days
    if day >= days:
        return ceiling, False
    # Allow initial morning planning, start conserving before the day's money runs out.
    pace = (.2 + .7 * elapsed / 86_400_000)
    threshold = run.max_model_requests * (day + pace) / days
    return ceiling, run.model_requests_used + run.model_requests_reserved >= threshold


async def compact_allowed(session, run, actor, job, clock):
    calls = job.input_context.get("campus_calls", {})
    if any(v.get("compact") for v in calls.values()):
        return False
    recent = (await session.execute(select(DecisionJob.input_context["campus_calls"], ModelCall.call_id)
        .join(ModelCall, ModelCall.job_id == DecisionJob.job_id)
        .where(DecisionJob.run_id == run.run_id, DecisionJob.agent_id == actor.agent_id,
               ModelCall.prompt_version == COMPACT)
        .order_by(ModelCall.started_at.desc()).limit(4))).all()
    times = [data[cid]["sim_ms"] for data, cid in recent]
    day = lambda ms: ms * clock.time_multiplier // 86_400_000
    return ((not times or run.sim_time_ms - max(times) >= clock.duration(120))
            and sum(day(t) == day(run.sim_time_ms) for t in times) < 4)


async def campus_history(session, run, actor, clock) -> dict:
    """Request facts survive job retries and world proposal rejection. One failure per logical job."""
    current_cycle = clock.cycle(run.sim_time_ms)
    query = (
        select(ModelCall.job_id, ModelCall.call_id, ModelCall.request_status, ModelCall.error_code,
               DecisionJob.input_context["campus_calls"])
        .join(DecisionJob, DecisionJob.job_id == ModelCall.job_id)
        .where(ModelCall.run_id == run.run_id, DecisionJob.agent_id == actor.agent_id)
        .order_by(ModelCall.started_at.desc(), ModelCall.attempt.desc(), ModelCall.call_id)
    )
    if run.config_snapshot.get("cognition"):
        # Fetch planning attempts separately so a busy day's chats cannot evict them.
        phase = func.jsonb_extract_path_text(DecisionJob.input_context, "campus_calls", ModelCall.call_id, "plan")
        records = list((await session.execute(query.where(
            phase == "true", ModelCall.error_code.is_distinct_from("unsupported_format")).limit(4))).all())
        records.extend((await session.execute(query.where(phase == "false",
            ModelCall.prompt_version.is_distinct_from(COMPACT),
            ModelCall.request_status.notin_(("running", "cancelled"))).limit(24))).all())
    else:
        records = (await session.execute(query)).all()
    plans, decisions = [], {}
    for job_id, call_id, status, error, calls in records:
        entry = (calls or {}).get(call_id)
        if not entry or entry.get("compact"):
            continue
        ok = status == "succeeded" and not error
        if entry["plan"]:
            # The alternate wire format is another paid HTTP attempt within one logical plan.
            if error == "unsupported_format":
                continue
            if entry["cycle"] == current_cycle:
                plans.append((entry["sim_ms"], ok))
        elif status not in ("running", "cancelled"):
            decisions.setdefault(job_id, (entry["sim_ms"], ok))
    failures = 0
    for _, ok in decisions.values():
        if ok:
            break
        failures += 1
    probe_at = next(iter(decisions.values()))[0] + clock.duration(60) if failures >= 3 else 0
    ready = plans[0][0] + clock.duration(120 if plans[0][1] else 30) if plans else 0
    return dict(planning_attempts=len(plans), daily_plan_done=any(ok for _, ok in plans),
                planning_ready_at=ready, consecutive_failures=failures, probe_at=probe_at)


class PostgresBudgetCoordinator:
    """Short-transaction budget accounting under runs row lock; zero external I/O inside locks."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession], *, samples: OutputSamples | None = None) -> None:
        self.sessions = sessions
        self.samples = samples

    async def reserve(
        self,
        run_id: str,
        job_id: str,
        *,
        attempt: int,
        provider: str | None,
        model_name: str | None,
        prompt_version: str | None,
        min_remaining: int = 1,
        campus_request=None,
    ) -> str | None:
        call_id = f"call-{uuid4().hex}"
        required = max(1, int(min_remaining))
        async with self.sessions.begin() as session:
            run = await session.scalar(select(Run).where(Run.run_id == run_id).with_for_update())
            if run is None or run.status != "RUNNING":
                return None
            ceiling, conserve = quota(run)
            compact = prompt_version == COMPACT
            if compact and (not campus_request or conserve):
                return None
            if run.model_requests_used + run.model_requests_reserved + required > ceiling:
                return None
            if campus_request:
                ctx, claim, planning = campus_request
                job = await session.scalar(select(DecisionJob).where(
                    DecisionJob.run_id == run_id, DecisionJob.job_id == job_id,
                ).with_for_update())
                actor = await session.get(AgentState, (run_id, ctx.agent_id))
                now = await session.scalar(select(func.clock_timestamp()))
                observed = ctx.current_action or ctx.ongoing_action
                if (not job or not actor or job.agent_id != ctx.agent_id or job.status != "running"
                        or not claim or (job.claimed_by, job.attempts) != claim or job.lease_expires_at <= now
                        or run.run_epoch != ctx.run_epoch or actor.plan_version != ctx.agent_plan_version
                        or (observed.action_id if observed else None) != actor.action_id
                        or sleeping(actor) or (actor.action_id and actor.action_ends_at_ms <= run.sim_time_ms)):
                    return None
                clock = ctx.campus_clock
                cycle = clock.cycle(ctx.sim_time_ms)
                if compact:
                    if (not ctx.cognition or not await compact_allowed(session, run, actor, job, clock)):
                        return None
                if planning:
                    history = await campus_history(session, run, actor, clock)
                    if (cycle != clock.cycle(run.sim_time_ms) or history["planning_attempts"] >= 4
                            or history["planning_ready_at"] > run.sim_time_ms):
                        return None
                calls = dict(job.input_context.get("campus_calls", {}))
                calls[call_id] = {"cycle": cycle, "plan": planning, "compact": compact, "sim_ms": run.sim_time_ms,
                                  "evaluated_ms": ctx.sim_time_ms}
                job.input_context = {**job.input_context, "campus_calls": calls}
            run.model_requests_reserved += 1
            session.add(ModelCall(
                call_id=call_id,
                run_id=run_id,
                job_id=job_id,
                source="model",
                provider=provider,
                model_name=model_name,
                prompt_version=prompt_version,
                request_status="running",
                attempt=max(1, int(attempt)),
            ))
            await session.flush()
            return call_id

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
    ) -> bool:
        async with self.sessions.begin() as session:
            run = await session.scalar(select(Run).where(Run.run_id == run_id).with_for_update())
            if run is None:
                return False
            call = await session.scalar(
                select(ModelCall)
                .where(ModelCall.call_id == call_id, ModelCall.run_id == run_id)
                .with_for_update()
            )
            if call is None or call.request_status != "running":
                # Already settled or reclaimed by orphan cleanup.
                return False
            call.request_status = request_status
            call.finished_at = await session.scalar(select(func.clock_timestamp()))
            if latency_ms is not None:
                call.latency_ms = max(0, int(latency_ms))
            call.input_tokens = input_tokens
            call.output_tokens = output_tokens
            call.error_code = error_code[:128] if isinstance(error_code, str) else None
            if model_name:
                call.model_name = model_name[:200]
            if model_version:
                call.model_version = model_version[:128]

            run.model_requests_reserved = max(0, run.model_requests_reserved - 1)
            if request_status != "cancelled" or run.config_snapshot.get("campus_clock"):
                run.model_requests_used += 1
            await session.flush()
            return True

    async def record_plan_size(self, job_id: str, call_id: str, size: int) -> None:
        # Keep voluntary empty plans distinguishable even when the main proposal is rejected.
        async with self.sessions.begin() as session:
            job = await session.get(DecisionJob, job_id, with_for_update=True)
            if job:
                calls = dict(job.input_context.get("campus_calls", {}))
                if call_id in calls and calls[call_id]["plan"]:
                    calls[call_id] = {**calls[call_id], "items": size}
                    job.input_context = {**job.input_context, "campus_calls": calls}

    async def mark_invalid_output(self, call_id: str, error_code: str = "invalid_model_output",
                                  *, diagnostic: dict | None = None, sample: dict | None = None) -> None:
        async with self.sessions.begin() as session:
            row = (await session.execute(
                update(ModelCall)
                .where(ModelCall.call_id == call_id, ModelCall.request_status == "succeeded")
                .values(error_code=error_code[:128])
                .returning(ModelCall.run_id, ModelCall.job_id)
            )).one_or_none()
            if row is None:
                return
            if diagnostic:
                job = await session.get(DecisionJob, row.job_id, with_for_update=True)
                if job is not None:
                    errors = dict(job.input_context.get("output_errors", {}))
                    errors[call_id] = diagnostic
                    job.input_context = {**job.input_context, "output_errors": errors}

        if self.samples and sample is not None:
            try:
                async with asyncio.timeout(0.1):
                    await self.samples.add(row.run_id, call_id, sample)
            except Exception:
                logger.warning("Optional output sample unavailable call_id=%s", call_id)

    async def reclaim_orphans(
        self,
        *,
        run_id: str | None = None,
        job_id: str | None = None,
    ) -> int:
        """Cancel orphaned running model_calls and release runs.model_requests_reserved safely."""
        async with self.sessions() as session:
            stmt = (
                select(ModelCall.run_id)
                .join(
                    DecisionJob,
                    (DecisionJob.run_id == ModelCall.run_id) & (DecisionJob.job_id == ModelCall.job_id),
                )
                .join(Run, Run.run_id == ModelCall.run_id)
                .where(ModelCall.request_status == "running")
            )
            if run_id is not None:
                stmt = stmt.where(ModelCall.run_id == run_id)
            if job_id is not None:
                stmt = stmt.where(ModelCall.job_id == job_id)
            else:
                stmt = stmt.where(or_(
                    Run.status.in_(TERMINAL_RUN_STATUSES),
                    DecisionJob.status != "running",
                    (DecisionJob.lease_expires_at.is_not(None))
                    & (DecisionJob.lease_expires_at <= func.clock_timestamp()),
                ))
            run_ids = (await session.scalars(stmt.distinct().order_by(ModelCall.run_id))).all()

        reclaimed_total = 0
        for target_run_id in run_ids:
            async with self.sessions.begin() as session:
                run = await session.scalar(
                    select(Run).where(Run.run_id == target_run_id).with_for_update()
                )
                if run is None:
                    continue
                now = await session.scalar(select(func.clock_timestamp()))
                call_stmt = (
                    select(ModelCall)
                    .join(
                        DecisionJob,
                        (DecisionJob.run_id == ModelCall.run_id) & (DecisionJob.job_id == ModelCall.job_id),
                    )
                    .where(
                        ModelCall.run_id == target_run_id,
                        ModelCall.request_status == "running",
                    )
                )
                if job_id is not None:
                    call_stmt = call_stmt.where(ModelCall.job_id == job_id)
                elif run.status not in TERMINAL_RUN_STATUSES:
                    call_stmt = call_stmt.where(or_(
                        DecisionJob.status != "running",
                        (DecisionJob.lease_expires_at.is_not(None))
                        & (DecisionJob.lease_expires_at <= now),
                    ))
                orphans = (await session.scalars(call_stmt.with_for_update(of=ModelCall))).all()
                if not orphans:
                    continue
                for call in orphans:
                    call.request_status = "cancelled"
                    call.error_code = "lease_reclaimed"
                    call.finished_at = now
                run.model_requests_reserved = max(0, run.model_requests_reserved - len(orphans))
                if run.config_snapshot.get("campus_clock"):
                    run.model_requests_used += len(orphans)
                reclaimed_total += len(orphans)
                logger.info(
                    "Reclaimed orphaned model reservations run_id=%s count=%s",
                    target_run_id, len(orphans),
                )
        return reclaimed_total
