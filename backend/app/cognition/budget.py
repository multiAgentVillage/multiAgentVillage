"""Per-HTTP-request atomic LLM budget reservation, settlement, and orphan reservation recovery. 规范位置：app.cognition.budget。"""
import logging
from typing import Literal
from uuid import uuid4

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.kernel.models import DecisionJob, ModelCall, Run

logger = logging.getLogger(__name__)
TERMINAL_RUN_STATUSES = ("FINISHED", "FAILED")


class PostgresBudgetCoordinator:
    """Short-transaction budget accounting under runs row lock; zero external I/O inside locks."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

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
    ) -> str | None:
        call_id = f"call-{uuid4().hex}"
        required = max(1, int(min_remaining))
        async with self.sessions.begin() as session:
            run = await session.scalar(select(Run).where(Run.run_id == run_id).with_for_update())
            if run is None or run.status != "RUNNING":
                return None
            if run.model_requests_used + run.model_requests_reserved + required > run.max_model_requests:
                return None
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
            if request_status != "cancelled":
                run.model_requests_used += 1
            await session.flush()
            return True

    async def mark_invalid_output(self, call_id: str, error_code: str = "invalid_model_output") -> None:
        async with self.sessions.begin() as session:
            await session.execute(
                update(ModelCall)
                .where(ModelCall.call_id == call_id)
                .values(error_code=error_code[:128])
            )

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
                reclaimed_total += len(orphans)
                logger.info(
                    "Reclaimed orphaned model reservations run_id=%s count=%s",
                    target_run_id, len(orphans),
                )
        return reclaimed_total
