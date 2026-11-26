"""Orchestrate one durable claim without holding locks during rule calculation."""
from dataclasses import dataclass
import logging
from typing import Protocol

from app.application.decision_service import DecisionService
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


class RuleJobStore(Protocol):
    async def wake_due(self) -> int: ...
    async def claim(self) -> JobClaim | None: ...
    async def record_context(self, claim: JobClaim, context: DecisionContext) -> bool: ...
    async def complete(self, claim: JobClaim, context: DecisionContext, proposal: ActionProposal) -> bool: ...
    async def fail(self, claim: JobClaim, error_code: str) -> bool: ...


class RuleJobWorker:
    def __init__(self, jobs: RuleJobStore, reader: RuleContextReader, decisions: DecisionService) -> None:
        self.jobs = jobs
        self.reader = reader
        self.decisions = decisions

    async def process_once(self, limit: int = 16) -> int:
        await self.jobs.wake_due()
        processed = 0
        for _ in range(limit):
            claim = await self.jobs.claim()
            if claim is None:
                break
            try:
                context = await self.reader.load(claim.run_id, claim.agent_id)
                if await self.jobs.record_context(claim, context):
                    proposal = await self.decisions.decide(context)
                    await self.jobs.complete(claim, context, proposal)
            except Exception:
                logger.exception("Rule task failed run_id=%s job_id=%s attempt=%s",
                                 claim.run_id, claim.job_id, claim.attempt)
                await self.jobs.fail(claim, "rule_execution_failed")
            processed += 1
        return processed
