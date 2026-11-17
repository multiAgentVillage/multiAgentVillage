"""PostgreSQL adapters for the rule observer and the decision job loop.

B-owned W2 storage: receipts and task creation/merge/cancel commit together;
job claims use a 15-second lease with claim tokens and attempt counting. These
adapters only write B-owned data (consumer_receipts, decision_jobs) and read
A-owned world tables. Commands are written through A's transaction-scoped
writer port, never through a self-committing inbox.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import and_, exists, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cognition.observers import rejection_disposition, RejectionDisposition
from app.domain.events import DomainEvent, EventType
from app.domain.strategies import event_task_key
from app.infrastructure.postgres.models import (
    AgentState, CommandRecord, ConsumerReceipt, DecisionJob, EventRecord, Run,
)
from app.infrastructure.postgres.repositories import event_from_record
from app.ports.jobs import (
    ClaimedJob, DecisionJobStore, ObservationEffects, RetryOutcome, StaleClaimError,
    WakeTarget,
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _task_input_context(
    *, rejection_count: int, schedule_id: str | None, parent: DecisionJob | None,
) -> dict[str, Any]:
    parent_context = (
        dict(parent.input_context) if parent is not None and isinstance(parent.input_context, dict) else {}
    )
    return {
        "context": parent_context.get("context"),
        "rejection_count": rejection_count,
        "schedule_id": schedule_id,
        "pending_stimulus": None,
    }


class PostgresRuleObservationStore:
    consumer_name = "rule-decisions-v1"

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def observe(self, event: DomainEvent) -> ObservationEffects:
        async with self.sessions.begin() as session:
            record = await session.get(EventRecord, event.event_id)
            if record is None or event_from_record(record) != event:
                raise ValueError("rule observation must match a committed authoritative event")
            claimed = await session.scalar(
                insert(ConsumerReceipt).values(
                    consumer_name=self.consumer_name, event_id=event.event_id, run_id=event.run_id,
                ).on_conflict_do_nothing(
                    index_elements=["consumer_name", "event_id"],
                ).returning(ConsumerReceipt.event_id)
            )
            if claimed is None:
                return ObservationEffects(claimed=False)
            # Contract section 6: lock and check the current run first.
            run = (await session.scalars(select(Run).where(
                Run.run_id == event.run_id,
            ).with_for_update(read=True))).one()
            if event.type == EventType.RUN_STOPPED:
                cancelled = await self._cancel_unfinished(session, event.run_id)
                return ObservationEffects(claimed=True, cancelled=cancelled)
            if run.config_snapshot.get("schema_version") != 2:
                return ObservationEffects(claimed=True)  # schema=1 runs: receipt only
            if run.status in ("FINISHED", "FAILED"):
                return ObservationEffects(claimed=True)  # terminal: receipt only
            epoch = event.payload.get("run_epoch")
            if isinstance(epoch, int) and epoch != run.run_epoch:
                return ObservationEffects(claimed=True)  # stale source epoch: receipt only
            return await self._apply(session, run, event)

    async def _apply(self, session: AsyncSession, run: Run, event: DomainEvent) -> ObservationEffects:
        if event.type == EventType.RUN_STARTED:
            agents = (await session.scalars(select(AgentState).where(
                AgentState.run_id == run.run_id,
            ).order_by(AgentState.agent_id))).all()
            effects = ObservationEffects(claimed=True)
            for agent in agents:
                effects = self._count(effects, await self._ensure_task(
                    session, run, agent, event, rejection_count=0, schedule_id=None, parent=None,
                ))
            return effects
        if event.type == EventType.RUN_RESUMED:
            agents = (await session.scalars(select(AgentState).where(
                AgentState.run_id == run.run_id, AgentState.action_id.is_(None),
            ).order_by(AgentState.agent_id))).all()
            effects = ObservationEffects(claimed=True)
            for agent in agents:
                effects = self._count(effects, await self._ensure_task(
                    session, run, agent, event, rejection_count=0, schedule_id=None, parent=None,
                ))
            return effects
        if event.type == EventType.AGENT_ARRIVED:
            agent_id = event.payload.get("agent_id")
            agent = await session.get(AgentState, (run.run_id, agent_id))
            if agent is None:
                raise ValueError("AgentArrived names an agent outside this run")
            effects = ObservationEffects(claimed=True)
            return self._count(effects, await self._ensure_task(
                session, run, agent, event, rejection_count=0, schedule_id=None, parent=None,
            ))
        if event.type == EventType.ACTION_REJECTED:
            reason = event.payload.get("reason")
            schedule_id = event.payload.get("schedule_id")
            agent_id = event.payload.get("agent_id")
            if not isinstance(reason, str) or not isinstance(agent_id, str):
                return ObservationEffects(claimed=True)
            parent = (await session.scalars(select(DecisionJob).where(
                DecisionJob.run_id == run.run_id,
                DecisionJob.result["proposal_command_id"].astext == event.causation_id,
            ).with_for_update())).one_or_none()
            count = 0
            if parent is not None and isinstance(parent.input_context, dict):
                count = int(parent.input_context.get("rejection_count", 0) or 0)
            disposition = rejection_disposition(reason, count)
            if disposition == RejectionDisposition.CANCEL:
                cancelled = await self._cancel_unfinished(session, run.run_id)
                return ObservationEffects(claimed=True, cancelled=cancelled)
            if disposition == RejectionDisposition.REEVALUATE:
                agent = await session.get(AgentState, (run.run_id, agent_id))
                if agent is None:
                    return ObservationEffects(claimed=True)
                effects = ObservationEffects(claimed=True)
                return self._count(effects, await self._ensure_task(
                    session, run, agent, event, rejection_count=count + 1,
                    schedule_id=schedule_id, parent=parent,
                ))
            return ObservationEffects(claimed=True)  # busy/invalid/stopped: no auto re-eval
        return ObservationEffects(claimed=True)  # other whitelisted/fallback types: receipt only

    @staticmethod
    def _count(effects: ObservationEffects, outcome: str) -> ObservationEffects:
        if outcome == "created":
            return ObservationEffects(effects.claimed, effects.created + 1, effects.merged, effects.cancelled)
        if outcome == "merged":
            return ObservationEffects(effects.claimed, effects.created, effects.merged + 1, effects.cancelled)
        return effects

    async def _ensure_task(
        self, session: AsyncSession, run: Run, agent: AgentState, event: DomainEvent,
        *, rejection_count: int, schedule_id: str | None, parent: DecisionJob | None,
    ) -> str:
        stimulus = {"event_id": event.event_id, "event_seq": event.seq, "correlation_id": event.correlation_id}
        unfinished = (await session.scalars(select(DecisionJob).where(
            DecisionJob.run_id == run.run_id, DecisionJob.agent_id == agent.agent_id,
            DecisionJob.status.in_(("pending", "running")),
        ).with_for_update())).one_or_none()
        if unfinished is not None:
            # Contract section 6: merge the stimulus without overwriting the
            # stored run-time input context.
            merged = dict(unfinished.input_context) if isinstance(unfinished.input_context, dict) else {}
            merged["pending_stimulus"] = stimulus
            unfinished.input_context = merged
            unfinished.needs_reevaluation = True
            return "merged"
        await session.execute(insert(DecisionJob).values(
            job_id=f"job-{uuid4().hex}", task_key=event_task_key(event.event_id, agent.agent_id),
            run_id=run.run_id, agent_id=agent.agent_id, source_event_id=event.event_id,
            status="pending", run_epoch=run.run_epoch, agent_plan_version=agent.plan_version,
            context_event_seq=run.last_seq,
            input_context=_task_input_context(
                rejection_count=rejection_count, schedule_id=schedule_id, parent=parent,
            ),
            needs_reevaluation=False, attempts=0,
        ).on_conflict_do_nothing(index_elements=[DecisionJob.task_key]))
        return "created"

    async def _cancel_unfinished(self, session: AsyncSession, run_id: str) -> int:
        result = await session.execute(update(DecisionJob).where(
            DecisionJob.run_id == run_id, DecisionJob.status.in_(("pending", "running")),
        ).values(status="cancelled", claimed_by=None, lease_expires_at=None, completed_at=utcnow()))
        return int(result.rowcount or 0)


class PostgresDecisionJobStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def claim(self, limit: int, *, lease_seconds: float, now: datetime) -> tuple[ClaimedJob, ...]:
        # Contract section 6: do not claim while a previous proposal of the
        # same role has not been finally processed.
        pending_proposals = select(DecisionJob.run_id, DecisionJob.agent_id).where(
            DecisionJob.result["proposal_command_id"].isnot(None),
            exists(select(CommandRecord.command_id).where(
                CommandRecord.command_id == DecisionJob.result["proposal_command_id"].astext,
                CommandRecord.status == "pending",
            )),
        ).subquery()
        async with self.sessions.begin() as session:
            jobs = (await session.scalars(select(DecisionJob).join(
                Run, Run.run_id == DecisionJob.run_id,
            ).where(
                Run.status == "RUNNING",  # paused runs neither claim nor advance
                or_(
                    and_(DecisionJob.status == "pending", DecisionJob.next_attempt_at <= now),
                    and_(DecisionJob.status == "running", DecisionJob.lease_expires_at < now),
                ),
                ~exists(select(pending_proposals.c.run_id).where(
                    pending_proposals.c.run_id == DecisionJob.run_id,
                    pending_proposals.c.agent_id == DecisionJob.agent_id,
                )),
            ).order_by(DecisionJob.next_attempt_at, DecisionJob.job_id).limit(limit)
                .with_for_update(of=DecisionJob, skip_locked=True))).all()
            if not jobs:
                return ()
            for job in jobs:
                job.attempts += 1
                job.status = "running"
                job.claimed_by = uuid4().hex
                job.lease_expires_at = now + timedelta(seconds=lease_seconds)
            event_ids = [job.source_event_id for job in jobs]
            correlations = dict((await session.execute(select(
                EventRecord.event_id, EventRecord.correlation_id,
            ).where(EventRecord.event_id.in_(event_ids)))).all())
            return tuple(ClaimedJob(
                job_id=job.job_id, task_key=job.task_key, run_id=job.run_id,
                agent_id=job.agent_id, source_event_id=job.source_event_id,
                source_correlation_id=correlations.get(job.source_event_id, job.source_event_id),
                run_epoch=job.run_epoch, agent_plan_version=job.agent_plan_version,
                context_event_seq=job.context_event_seq,
                input_context=dict(job.input_context or {}),
                needs_reevaluation=bool(job.needs_reevaluation),
                attempts=job.attempts, claim_token=job.claimed_by,
            ) for job in jobs)

    async def lock(self, job_id: str, claim_token: str, attempts: int, *, session: object) -> None:
        """Acquire the job row lock before any command write (contract section 6 order)."""
        assert isinstance(session, AsyncSession)
        job = (await session.scalars(select(DecisionJob).where(
            DecisionJob.job_id == job_id,
        ).with_for_update())).one_or_none()
        if job is None or job.status != "running" or job.claimed_by != claim_token or job.attempts != attempts:
            raise StaleClaimError(f"job {job_id} is no longer held by this claim")

    async def complete(
        self, job_id: str, claim_token: str, attempts: int, result: dict[str, Any], *, session: object,
    ) -> None:
        assert isinstance(session, AsyncSession)
        job = (await session.scalars(select(DecisionJob).where(
            DecisionJob.job_id == job_id,
        ).with_for_update())).one_or_none()
        if job is None or job.status != "running" or job.claimed_by != claim_token or job.attempts != attempts:
            raise StaleClaimError(f"job {job_id} is no longer held by this claim")
        job.status = "completed"
        job.result = result
        job.error_code = result.get("error_code")
        job.completed_at = utcnow()
        job.claimed_by = None
        job.lease_expires_at = None
        input_context = dict(job.input_context) if isinstance(job.input_context, dict) else {}
        stimulus = input_context.get("pending_stimulus")
        if job.needs_reevaluation and isinstance(stimulus, dict):
            # Contract section 6: only an unprocessed stimulus creates the
            # next task, and only when this job actually ends.
            job.needs_reevaluation = False
            await session.execute(insert(DecisionJob).values(
                job_id=f"job-{uuid4().hex}", task_key=event_task_key(stimulus["event_id"], job.agent_id),
                run_id=job.run_id, agent_id=job.agent_id, source_event_id=stimulus["event_id"],
                status="pending", run_epoch=job.run_epoch,
                agent_plan_version=job.agent_plan_version, context_event_seq=stimulus["event_seq"],
                input_context=_task_input_context(
                    rejection_count=0, schedule_id=input_context.get("schedule_id"), parent=None,
                ),
                needs_reevaluation=False, attempts=0,
            ).on_conflict_do_nothing(index_elements=[DecisionJob.task_key]))
        await session.flush()

    async def retry(
        self, job_id: str, claim_token: str, attempts: int, *, delay_seconds: float,
        error_code: str | None,
    ) -> None:
        async with self.sessions.begin() as session:
            await session.execute(update(DecisionJob).where(
                DecisionJob.job_id == job_id, DecisionJob.status == "running",
                DecisionJob.claimed_by == claim_token, DecisionJob.attempts == attempts,
            ).values(
                status="pending", claimed_by=None, lease_expires_at=None,
                next_attempt_at=utcnow() + timedelta(seconds=delay_seconds), error_code=error_code,
            ))

    async def fail(self, job_id: str, claim_token: str, attempts: int, error_code: str) -> None:
        async with self.sessions.begin() as session:
            await session.execute(update(DecisionJob).where(
                DecisionJob.job_id == job_id, DecisionJob.status == "running",
                DecisionJob.claimed_by == claim_token, DecisionJob.attempts == attempts,
            ).values(
                status="failed", error_code=error_code, claimed_by=None, lease_expires_at=None,
            ))

    async def create_wake(self, target: WakeTarget, task_key: str, *, now: datetime) -> bool:
        async with self.sessions.begin() as session:
            run = (await session.scalars(select(Run).where(
                Run.run_id == target.run_id,
            ).with_for_update(read=True))).one_or_none()
            if (
                run is None or run.status != "RUNNING" or run.run_epoch != target.run_epoch
                or run.config_snapshot.get("schema_version") != 2
            ):
                return False
            if await session.scalar(select(DecisionJob.job_id).where(
                DecisionJob.task_key == task_key,
            ).limit(1)) is not None:
                return False  # history key exists: never rebuild the same wake task
            if await session.scalar(select(DecisionJob.job_id).where(
                DecisionJob.run_id == target.run_id, DecisionJob.agent_id == target.agent_id,
                DecisionJob.status.in_(("pending", "running")),
            ).limit(1)) is not None:
                return False
            inserted = await session.execute(insert(DecisionJob).values(
                job_id=f"job-{uuid4().hex}", task_key=task_key, run_id=target.run_id,
                agent_id=target.agent_id, source_event_id=target.source_event_id,
                status="pending", run_epoch=target.run_epoch,
                agent_plan_version=target.agent_plan_version, context_event_seq=target.source_event_seq,
                input_context=_task_input_context(rejection_count=0, schedule_id=None, parent=None),
                needs_reevaluation=False, attempts=0,
            ).on_conflict_do_nothing(index_elements=[DecisionJob.task_key]).returning(DecisionJob.job_id))
            return inserted.scalar_one_or_none() is not None

    async def reset_failed(self, job_id: str) -> RetryOutcome:
        async with self.sessions.begin() as session:
            job = await session.get(DecisionJob, job_id)
            if job is None:
                return RetryOutcome(allowed=False, reason="任务不存在", job_id=job_id)
            if job.status != "failed":
                return RetryOutcome(allowed=False, reason="任务未处于failed状态", job_id=job_id)
            run = await session.get(Run, job.run_id)
            if run is None:
                return RetryOutcome(allowed=False, reason="运行不存在", job_id=job_id)
            if run.status in ("FINISHED", "FAILED"):
                return RetryOutcome(allowed=False, reason="运行已处于终态", job_id=job_id)
            if run.run_epoch != job.run_epoch:
                return RetryOutcome(allowed=False, reason="任务epoch已过期", job_id=job_id)
            unfinished = await session.scalar(select(DecisionJob.job_id).where(
                DecisionJob.run_id == job.run_id, DecisionJob.agent_id == job.agent_id,
                DecisionJob.status.in_(("pending", "running")),
            ).limit(1))
            if unfinished is not None:
                return RetryOutcome(allowed=False, reason="同角色已有未完成任务", job_id=job_id)
            result = job.result if isinstance(job.result, dict) else {}
            proposal_command_id = result.get("proposal_command_id")
            if proposal_command_id and await session.get(CommandRecord, proposal_command_id) is not None:
                return RetryOutcome(allowed=False, reason="已提交过行动提案，不允许人工重试", job_id=job_id)
            await session.execute(update(DecisionJob).where(
                DecisionJob.job_id == job_id, DecisionJob.status == "failed",
            ).values(
                status="pending", attempts=0, claimed_by=None, lease_expires_at=None,
                next_attempt_at=utcnow(), error_code=None,
            ))
            return RetryOutcome(allowed=True, job_id=job_id)


class PostgresWakeStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def query_due(self, *, limit: int = 100) -> tuple[WakeTarget, ...]:
        async with self.sessions() as session:
            rows = (await session.execute(select(Run, AgentState).join(
                AgentState, AgentState.run_id == Run.run_id,
            ).where(
                Run.status == "RUNNING",
                Run.config_snapshot["schema_version"].as_integer() == 2,
                AgentState.action_id.is_(None),
                AgentState.plan.has_key("next_evaluation_at_sim_time_ms"),
                AgentState.plan.has_key("last_proposal_command_id"),
                AgentState.plan["next_evaluation_at_sim_time_ms"].as_integer() <= Run.sim_time_ms,
            ).order_by(Run.run_id, AgentState.agent_id).limit(limit))).all()
            targets: list[WakeTarget] = []
            for run, agent in rows:
                command_id = agent.plan.get("last_proposal_command_id")
                due = agent.plan.get("next_evaluation_at_sim_time_ms")
                source = (await session.scalars(select(EventRecord).where(
                    EventRecord.run_id == run.run_id, EventRecord.type == EventType.DECISION_RECORDED.value,
                    EventRecord.causation_id == command_id,
                ).order_by(EventRecord.seq.desc()).limit(1))).one_or_none()
                if source is None:
                    continue  # never fabricate a wake source event
                targets.append(WakeTarget(
                    run_id=run.run_id, run_epoch=run.run_epoch, agent_id=agent.agent_id,
                    agent_plan_version=agent.plan_version, due_sim_time_ms=int(due),
                    source_event_id=source.event_id, source_event_seq=source.seq,
                ))
            return tuple(targets)


class PostgresReceiptOnlyObserver:
    """Receipt-only fallback for event types the cognition group does not act on.

    Keeps the group's per-consumer receipt coverage complete so reconciliation
    never loops on events nobody will ever handle.
    """

    observer_id = "cognition-skip"

    def __init__(self, sessions: async_sessionmaker[AsyncSession], consumer_name: str = "cognition") -> None:
        self.sessions = sessions
        self.consumer_name = consumer_name

    async def on_event(self, event: DomainEvent) -> None:
        async with self.sessions.begin() as session:
            record = await session.get(EventRecord, event.event_id)
            if record is None or event_from_record(record) != event:
                raise ValueError("receipt must match a committed authoritative event")
            await session.execute(insert(ConsumerReceipt).values(
                consumer_name=self.consumer_name, event_id=event.event_id, run_id=event.run_id,
            ).on_conflict_do_nothing(index_elements=["consumer_name", "event_id"]))
