"""Durable W2 rule jobs, guarded by the same run lock as authoritative World writes."""
from datetime import datetime, timedelta
import hashlib
import json
import logging
from uuid import uuid4

from sqlalchemy import BigInteger, cast, exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.application.rule_jobs import JobClaim
from app.cognition.observers import RuleDecisionObserver
from app.domain.commands import CommandEnvelope, CommandKind, PROPOSAL_VALIDITY_MS
from app.domain.decisions import ActionProposal, ActionType, DecisionContext
from app.domain.events import DomainEvent, EventType
from app.infrastructure.postgres.models import AgentState, CommandRecord, ConsumerReceipt, DecisionJob, EventRecord, Run
from app.infrastructure.postgres.repositories import PostgresTransactionalCommandWriter, event_from_record

logger = logging.getLogger(__name__)
RULE_EVENTS = (
    EventType.RUN_STARTED, EventType.RUN_RESUMED, EventType.AGENT_ARRIVED,
    EventType.ACTION_COMPLETED, EventType.ACTION_REJECTED, EventType.RUN_STOPPED,
)
ACTIVE = ("pending", "running")
TERMINAL = ("FINISHED", "FAILED")
RETRYABLE_REJECTIONS = {"stale_plan", "stale_resource", "proposal_expired"}
MAX_ATTEMPTS = 3
LEASE = timedelta(seconds=15)


def task_key(prefix: str, *parts: str | int) -> str:
    data = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return f"{prefix}:{hashlib.sha256(data).hexdigest()}"


def _result(proposal=None, command_id=None, due=None, error_code=None) -> dict:
    return {
        "proposal": proposal, "proposal_command_id": command_id,
        "next_evaluation_at_sim_time_ms": due, "error_code": error_code,
    }


async def _share_run(session: AsyncSession, run_id: str) -> Run | None:
    return await session.scalar(select(Run).where(Run.run_id == run_id).with_for_update(read=True))


def _rule_run(run: Run) -> bool:
    return run.config_snapshot.get("schema_version") in (2, 3) and run.status not in TERMINAL


def _pending_proposal(run_id, agent_id):
    return exists(select(CommandRecord.command_id).where(
        CommandRecord.run_id == run_id, CommandRecord.status == "pending",
        CommandRecord.type == CommandKind.PROPOSE_ACTION.value,
        CommandRecord.payload["proposal"]["agent_id"].astext == agent_id,
    ))


class PostgresRuleJobStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def observe(self, event: DomainEvent) -> bool:
        if event.type not in RULE_EVENTS:
            return False
        async with self.sessions.begin() as session:
            run = await _share_run(session, event.run_id)
            record = await session.get(EventRecord, event.event_id)
            if run is None or record is None or event_from_record(record) != event:
                raise ValueError("rule observation must match a committed event")
            receipt = await session.scalar(insert(ConsumerReceipt).values(
                consumer_name=RuleDecisionObserver.observer_id, event_id=event.event_id, run_id=event.run_id,
            ).on_conflict_do_nothing().returning(ConsumerReceipt.event_id))
            if receipt is None:
                return False
            if event.type is EventType.RUN_STOPPED:
                await session.execute(update(DecisionJob).where(
                    DecisionJob.run_id == run.run_id, DecisionJob.status.in_(ACTIVE),
                    DecisionJob.run_epoch < event.payload["run_epoch"],
                ).values(status="cancelled", claimed_by=None, lease_expires_at=None,
                         error_code="run_terminal", completed_at=func.now(),
                         result=_result(error_code="run_terminal")))
            elif _rule_run(run):
                actors = select(AgentState).where(AgentState.run_id == run.run_id)
                if event.type in (EventType.AGENT_ARRIVED, EventType.ACTION_COMPLETED, EventType.ACTION_REJECTED):
                    actors = actors.where(AgentState.agent_id == event.payload.get("agent_id"))
                for actor in (await session.scalars(actors.order_by(AgentState.agent_id))).all():
                    await self._event_task(session, run, actor, event)
            return True

    async def _event_task(self, session: AsyncSession, run: Run, actor: AgentState, event: DomainEvent) -> bool:
        if event.type is EventType.RUN_RESUMED and actor.action_id:
            # Existing runs may have started moving before redirects were enabled.
            # Seed their missing wake time on resume; new actions already have it.
            if actor.action_type != ActionType.MOVE or actor.plan.get("next_evaluation_at_sim_time_ms") is not None:
                return False
            profile = next((item for item in run.config_snapshot.get("agents", [])
                            if item["agent_id"] == actor.agent_id), {})
            handled = {*actor.plan.get("completed_schedule_ids", []),
                       *actor.plan.get("superseded_schedule_ids", []), actor.action_payload.get("schedule_id")}
            if not any(item["schedule_id"] not in handled for item in profile.get("schedule", [])):
                return False
        rejection_count = 0
        rejection_schedule_id = None
        if event.type in (EventType.AGENT_ARRIVED, EventType.ACTION_COMPLETED, EventType.ACTION_REJECTED):
            command = await session.get(CommandRecord, event.causation_id)
            if command is None or command.run_id != run.run_id or command.payload.get("run_epoch") != run.run_epoch:
                return False
            if event.type is EventType.ACTION_REJECTED:
                if event.payload.get("reason") not in RETRYABLE_REJECTIONS:
                    return False
                if not command.request_id.startswith("proposal:"):
                    return False
                origin = await session.get(DecisionJob, command.request_id.removeprefix("proposal:"))
                if (origin is None or origin.run_id != run.run_id
                        or origin.run_epoch != run.run_epoch or origin.agent_id != actor.agent_id):
                    return False
                rejection_schedule_id = event.payload.get("schedule_id")
                rejection_count = 1
                if origin.input_context.get("rejection_schedule_id") == rejection_schedule_id:
                    rejection_count += origin.input_context.get("rejection_count", 0)
                if rejection_count >= 3:
                    return False
        elif event.payload.get("run_epoch") != run.run_epoch:
            return False
        context = {
            "source_event_seq": event.seq, "rejection_count": rejection_count,
            "rejection_schedule_id": rejection_schedule_id,
        }
        return await self._enqueue(
            session, run, actor, event, task_key("event", event.event_id, actor.agent_id), context,
            merge=True,
        )

    async def _enqueue(
        self, session: AsyncSession, run: Run, actor: AgentState, event: DomainEvent,
        key: str, context: dict, *, merge: bool,
    ) -> bool:
        job_id = f"job-{uuid4().hex}"
        values = dict(
            job_id=job_id, task_key=key, run_id=run.run_id, agent_id=actor.agent_id,
            source_event_id=event.event_id, run_epoch=run.run_epoch,
            agent_plan_version=actor.plan_version, context_event_seq=run.last_seq,
            input_context=context,
        )
        while True:
            inserted = await session.scalar(insert(DecisionJob).values(**values).on_conflict_do_nothing()
                                            .returning(DecisionJob.job_id))
            if inserted is not None:
                logger.info("Rule task queued run_id=%s agent_id=%s job_id=%s source_event_id=%s correlation_id=%s",
                            run.run_id, actor.agent_id, job_id, event.event_id, event.correlation_id)
                return True
            if not merge or await session.scalar(select(exists().where(DecisionJob.task_key == key))):
                return False
            active = await session.scalar(select(DecisionJob).where(
                DecisionJob.run_id == run.run_id, DecisionJob.agent_id == actor.agent_id,
                DecisionJob.status.in_(ACTIVE),
            ).with_for_update())
            if active is None:
                # The competing job committed while we waited on the unique index.
                continue
            previous = active.input_context.get("pending_stimulus", {})
            if event.seq > max(previous.get("event_seq", 0), active.input_context.get("source_event_seq", 0)):
                active.input_context = {
                    **active.input_context, "pending_stimulus": {
                        "event_id": event.event_id, "event_seq": event.seq, "correlation_id": event.correlation_id,
                    },
                }
                active.needs_reevaluation = True
            return False

    async def wake_due(self) -> int:
        due = cast(AgentState.plan["next_evaluation_at_sim_time_ms"].astext, BigInteger)
        async with self.sessions() as session:
            run_ids = (await session.scalars(select(Run.run_id).join(
                AgentState, AgentState.run_id == Run.run_id,
            ).where(
                Run.status == "RUNNING", Run.config_snapshot["schema_version"].astext.in_(("2", "3")),
                due <= Run.sim_time_ms,
            ).distinct().order_by(Run.run_id))).all()
        created = 0
        for run_id in run_ids:
            async with self.sessions.begin() as session:
                run = await _share_run(session, run_id)
                if run is None or run.status != "RUNNING" or not _rule_run(run):
                    continue
                actors = (await session.scalars(select(AgentState).where(
                    AgentState.run_id == run_id, due <= run.sim_time_ms,
                    ~_pending_proposal(run_id, AgentState.agent_id),
                ).order_by(AgentState.agent_id))).all()
                for actor in actors:
                    record = await session.scalar(select(EventRecord).where(
                        EventRecord.run_id == run_id, EventRecord.type == EventType.DECISION_RECORDED.value,
                        EventRecord.causation_id == actor.plan.get("last_proposal_command_id"),
                        EventRecord.payload["agent_id"].astext == actor.agent_id,
                    ).order_by(EventRecord.seq.desc()).limit(1))
                    if record is None:
                        continue
                    key = task_key("wake", run_id, run.run_epoch, actor.agent_id, actor.plan_version,
                                   actor.plan["next_evaluation_at_sim_time_ms"])
                    created += await self._enqueue(
                        session, run, actor, event_from_record(record), key,
                        {"source_event_seq": record.seq, "rejection_count": 0}, merge=False,
                    )
        return created

    async def claim(self) -> JobClaim | None:
        async with self.sessions() as session:
            candidates = (await session.execute(select(DecisionJob.job_id, DecisionJob.run_id).join(
                Run, Run.run_id == DecisionJob.run_id,
            ).where(
                Run.status == "RUNNING",
                or_(
                    (DecisionJob.status == "pending") & (DecisionJob.next_attempt_at <= func.now())
                    & ~_pending_proposal(DecisionJob.run_id, DecisionJob.agent_id),
                    (DecisionJob.status == "running") & (DecisionJob.lease_expires_at <= func.now()),
                ),
            ).order_by(DecisionJob.next_attempt_at, DecisionJob.created_at, DecisionJob.job_id).limit(50))).all()
        for job_id, run_id in candidates:
            async with self.sessions.begin() as session:
                run = await _share_run(session, run_id)
                if run is None or run.status != "RUNNING" or not _rule_run(run):
                    continue
                job = await session.scalar(select(DecisionJob).where(
                    DecisionJob.job_id == job_id,
                ).with_for_update(skip_locked=True))
                if job is None or job.status not in ACTIVE:
                    continue
                now = await session.scalar(select(func.clock_timestamp()))
                if job.run_epoch != run.run_epoch:
                    self._cancel(job, now, "stale_epoch")
                    continue
                if job.status == "running":
                    if job.lease_expires_at is not None and job.lease_expires_at <= now:
                        await self._retry(session, run, job, now, "lease_expired")
                    continue
                if job.next_attempt_at > now or await session.scalar(select(_pending_proposal(run_id, job.agent_id))):
                    continue
                job.attempts += 1
                job.status = "running"
                job.claimed_by = uuid4().hex
                job.lease_expires_at = now + LEASE
                job.error_code = None
                logger.info("Rule task claimed run_id=%s job_id=%s attempt=%s", run_id, job_id, job.attempts)
                return JobClaim(job_id, run_id, job.agent_id, job.run_epoch, job.claimed_by, job.attempts)
        return None

    async def _owned(self, session: AsyncSession, claim: JobClaim) -> tuple[Run, DecisionJob, datetime] | None:
        run = await _share_run(session, claim.run_id)
        if run is None:
            return None
        job = await session.scalar(select(DecisionJob).where(
            DecisionJob.job_id == claim.job_id, DecisionJob.run_id == claim.run_id,
        ).with_for_update())
        if job is None or job.status != "running" or job.claimed_by != claim.token or job.attempts != claim.attempt:
            return None
        now = await session.scalar(select(func.clock_timestamp()))
        if run.status in TERMINAL or run.run_epoch != claim.run_epoch:
            self._cancel(job, now, "run_terminal" if run.status in TERMINAL else "stale_epoch")
            return None
        if job.lease_expires_at is None or job.lease_expires_at <= now:
            return None
        return run, job, now

    @staticmethod
    def _cancel(job: DecisionJob, now: datetime, reason: str) -> None:
        job.status = "cancelled"
        job.error_code = reason
        job.claimed_by = job.lease_expires_at = None
        job.completed_at = now
        job.result = _result(error_code=reason)

    async def record_context(self, claim: JobClaim, context: DecisionContext) -> bool:
        async with self.sessions.begin() as session:
            owned = await self._owned(session, claim)
            if owned is None:
                return False
            _, job, _ = owned
            if (context.run_id, context.agent_id, context.run_epoch) != (claim.run_id, claim.agent_id, claim.run_epoch):
                raise ValueError("rule context does not match its claim")
            job.input_context = {**job.input_context, "context": context.model_dump(mode="json")}
            job.agent_plan_version = context.agent_plan_version
            job.context_event_seq = context.context_event_seq
            job.input_context_versions = {"resource_revisions": [list(entry) for entry in context.resource_revisions]}
            return True

    async def complete(self, claim: JobClaim, context: DecisionContext, proposal: ActionProposal) -> bool:
        async with self.sessions.begin() as session:
            owned = await self._owned(session, claim)
            if owned is None:
                return False
            run, job, now = owned
            if job.input_context.get("context") != context.model_dump(mode="json") or proposal.agent_id != claim.agent_id:
                raise ValueError("rule result does not match its recorded context")
            source = await session.get(EventRecord, job.source_event_id)
            if source is None:
                raise ValueError("rule task lacks a committed source event")
            item = context.next_schedule()
            proposal_data = proposal.model_dump(mode="json")
            command = CommandEnvelope(
                command_id=f"cmd-{uuid4().hex}", request_id=f"proposal:{job.job_id}",
                run_id=run.run_id, type=CommandKind.PROPOSE_ACTION,
                payload={
                    "run_epoch": context.run_epoch, "agent_plan_version": context.agent_plan_version,
                    "resource_revisions": [pair for pair in context.resource_revisions if pair[0] == proposal.target],
                    "proposal": proposal_data, "expires_at_sim_time_ms": context.sim_time_ms + PROPOSAL_VALIDITY_MS,
                    "schedule_id": item.schedule_id if item is not None else None,
                },
            )
            receipt = await PostgresTransactionalCommandWriter(session).append(
                command, source.correlation_id, source.event_id,
            )
            if item is not None and (proposal.action == ActionType.MOVE or (
                context.current_action is None and item.at_sim_time_ms <= context.sim_time_ms
                and item.target_location_id == context.location_id
            )):
                item = context.next_schedule(excluding=item.schedule_id)
            due = item.at_sim_time_ms if item is not None else None
            job.result = _result(proposal_data, receipt.command_id, due)
            job.status = "completed"
            job.completed_at = now
            job.error_code = None
            job.claimed_by = job.lease_expires_at = None
            await self._promote_stimulus(session, run, job)
            logger.info("Rule proposal persisted run_id=%s job_id=%s command_id=%s source_event_id=%s correlation_id=%s",
                        run.run_id, job.job_id, receipt.command_id, source.event_id, source.correlation_id)
            return True

    async def _promote_stimulus(self, session: AsyncSession, run: Run, job: DecisionJob) -> None:
        stimulus = job.input_context.get("pending_stimulus")
        if not job.needs_reevaluation or not stimulus:
            return
        job.needs_reevaluation = False
        job.input_context = {key: value for key, value in job.input_context.items() if key != "pending_stimulus"}
        if job.status == "completed" and stimulus["event_seq"] <= job.context_event_seq:
            return
        record = await session.get(EventRecord, stimulus["event_id"])
        actor = await session.get(AgentState, (run.run_id, job.agent_id))
        if record is not None and actor is not None:
            await session.flush()
            await self._event_task(session, run, actor, event_from_record(record))

    async def _retry(self, session: AsyncSession, run: Run, job: DecisionJob, now: datetime, reason: str) -> None:
        job.claimed_by = job.lease_expires_at = None
        job.error_code = reason
        if job.attempts < MAX_ATTEMPTS:
            job.status = "pending"
            job.next_attempt_at = now + timedelta(seconds=job.attempts)
        else:
            job.status = "failed"
            job.completed_at = now
            job.result = _result(error_code=reason)
            await self._promote_stimulus(session, run, job)

    async def fail(self, claim: JobClaim, error_code: str) -> bool:
        async with self.sessions.begin() as session:
            owned = await self._owned(session, claim)
            if owned is None:
                return False
            run, job, now = owned
            await self._retry(session, run, job, now, error_code)
            return True

    async def retry_failed(self, job_id: str) -> bool:
        async with self.sessions.begin() as session:
            run_id = await session.scalar(select(DecisionJob.run_id).where(DecisionJob.job_id == job_id))
            if run_id is None:
                return False
            run = await _share_run(session, run_id)
            job = await session.scalar(select(DecisionJob).where(DecisionJob.job_id == job_id).with_for_update())
            if run is None or job is None or not _rule_run(run) or job.status != "failed" or job.run_epoch != run.run_epoch:
                return False
            if await session.scalar(select(exists().where(
                CommandRecord.request_id == f"proposal:{job_id}",
            ))) or await session.scalar(select(exists().where(
                DecisionJob.run_id == run_id, DecisionJob.agent_id == job.agent_id, DecisionJob.status.in_(ACTIVE),
            ))):
                return False
            job.status = "pending"
            job.error_code = None
            job.attempts = 0
            job.result = None
            job.completed_at = None
            job.next_attempt_at = await session.scalar(select(func.clock_timestamp()))
            return True
