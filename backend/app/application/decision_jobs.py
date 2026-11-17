"""Persistent decision job execution: claim, evaluate, propose, commit together.

A job's result (MOVE or WAIT), its completed status and the unique
ProposeAction command are saved in one transaction through A's
transaction-scoped writer port. A stale lease claim cannot commit; transient
execution failures retry with the contract's 1/2 second backoff and the third
attempt fails the job.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
import logging
from typing import TYPE_CHECKING
from uuid import uuid4

from app.domain.commands import CommandEnvelope, CommandKind
from app.domain.contract_types import FrozenJsonObject
from app.domain.decisions import DecisionContext, JobResult
from app.domain.strategies import (
    driving_schedule_id, next_evaluation_at_sim_time_ms, proposal_request_id,
)
from app.ports.jobs import (
    ClaimedJob, DecisionJobStore, RuleContextReader, StaleClaimError,
    TransactionalCommandWriter,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    WriterFactory = Callable[[AsyncSession], TransactionalCommandWriter]

logger = logging.getLogger(__name__)


class DecisionJobRunner:
    def __init__(
        self, store: DecisionJobStore, context_reader: RuleContextReader,
        decision_service: object, writer_factory: WriterFactory,
        sessions: async_sessionmaker[AsyncSession], *,
        lease_seconds: float = 15.0, max_attempts: int = 3,
        backoff_seconds: tuple[float, ...] = (1.0, 2.0),
    ) -> None:
        self.store = store
        self.context_reader = context_reader
        self.decisions = decision_service
        self.writer_factory = writer_factory
        self.sessions = sessions
        self.lease_seconds = lease_seconds
        self.max_attempts = max_attempts
        self.backoff_seconds = backoff_seconds

    async def process_once(self, limit: int = 10) -> int:
        now = datetime.now(timezone.utc)
        jobs = await self.store.claim(limit, lease_seconds=self.lease_seconds, now=now)
        processed = 0
        for job in jobs:
            try:
                await self._execute(job)
                processed += 1
            except StaleClaimError:
                # Another worker reclaimed the expired lease; its commit wins.
                logger.warning("stale claim commit dropped job=%s", job.job_id)
            except Exception as exc:
                logger.exception("decision job failed job=%s attempt=%s", job.job_id, job.attempts)
                if job.attempts >= self.max_attempts:
                    await self.store.fail(job.job_id, job.claim_token, job.attempts, "execution_failed")
                else:
                    delay = (
                        self.backoff_seconds[job.attempts - 1]
                        if job.attempts - 1 < len(self.backoff_seconds)
                        else self.backoff_seconds[-1]
                    )
                    await self.store.retry(
                        job.job_id, job.claim_token, job.attempts, delay_seconds=delay,
                        error_code=None,
                    )
        return processed

    async def _execute(self, job: ClaimedJob) -> None:
        context: DecisionContext = await self.context_reader.load(job.run_id, job.agent_id)
        proposal = await self.decisions.decide(context)
        payload = {
            "run_epoch": context.run_epoch,
            "agent_plan_version": context.agent_plan_version,
            "resource_revisions": [[resource_id, version] for resource_id, version in context.resource_revisions],
            "proposal": proposal.model_dump(mode="json"),
            # Contract section 6: validity is fixed at context creation time.
            "expires_at_sim_time_ms": context.sim_time_ms + 60000,
            "schedule_id": driving_schedule_id(context),
        }
        envelope = CommandEnvelope(
            command_id=f"cmd-{uuid4().hex}", request_id=proposal_request_id(job.job_id),
            run_id=job.run_id, type=CommandKind.PROPOSE_ACTION, schema_version=1,
            payload=FrozenJsonObject(payload),
        )
        result = JobResult(
            proposal=proposal, proposal_command_id=None,
            next_evaluation_at_sim_time_ms=next_evaluation_at_sim_time_ms(context, proposal),
            error_code=None,
        )
        async with self.sessions.begin() as session:
            # Contract section 6 order: run shared lock, job lock, then the
            # command write; a stale lease claim fails before any write.
            await self.store.lock(job.job_id, job.claim_token, job.attempts, session=session)
            writer = self.writer_factory(session)
            receipt = await writer.append(envelope, job.source_correlation_id, job.source_event_id)
            completed = result.model_copy(update={"proposal_command_id": receipt.command_id})
            await self.store.complete(
                job.job_id, job.claim_token, job.attempts, completed.model_dump(mode="json"),
                session=session,
            )
        logger.info(
            "decision job completed job=%s run=%s agent=%s action=%s command=%s",
            job.job_id, job.run_id, job.agent_id, proposal.action.value, receipt.command_id,
        )
