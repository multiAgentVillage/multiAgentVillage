"""Read rule-task status without inferring authoritative movement from suggestions."""
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.application.decision_service import DecisionStatus, RuleStatus
from app.infrastructure.postgres.models import CommandRecord, DecisionJob, Run


class DecisionReadService:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def run_summaries(self, run_id: str) -> tuple[RuleStatus, dict[str, DecisionStatus]]:
        async with self.sessions() as session:
            run = await session.get(Run, run_id)
            mode = (run.config_snapshot.get("simulation_mode", "rule") if run is not None else "rule")
            if mode not in ("rule", "hybrid"):
                mode = "rule"
            records = (await session.execute(select(
                DecisionJob.agent_id, DecisionJob.status, DecisionJob.result, DecisionJob.error_code,
                CommandRecord.status.label("proposal_status"), CommandRecord.rejection_reason,
            ).outerjoin(CommandRecord, and_(
                CommandRecord.run_id == DecisionJob.run_id,
                CommandRecord.command_id == DecisionJob.result["proposal_command_id"].astext,
            )).where(DecisionJob.run_id == run_id).order_by(
                DecisionJob.created_at.desc(), DecisionJob.job_id.desc(),
            ))).all()
        summaries = {}
        failures = 0
        for record in records:
            error = record.error_code
            if record.proposal_status == "rejected":
                error = record.rejection_reason
            failed = record.status == "failed" or record.proposal_status == "rejected"
            failures += failed
            if record.agent_id in summaries:
                continue
            result = record.result or {}
            proposal = result.get("proposal") or {}
            if failed:
                status = "failed"
            elif record.status in ("pending", "running"):
                status = record.status
            elif record.proposal_status == "pending":
                status = "pending"
            else:
                status = "idle"
            source = proposal.get("source")
            if source not in ("rule", "model"):
                source = "rule"
            summaries[record.agent_id] = DecisionStatus(
                status=status, source=source, summary=proposal.get("summary"), error_code=error if failed else None,
            )
        rule = RuleStatus(
            mode=mode,
            status="degraded" if failures else "ok", failed_jobs=failures,
            message="有规则任务失败或提案被拒绝" if failures else None,
        )
        return rule, summaries

    async def agent_status(self, run_id: str, agent_id: str) -> DecisionStatus:
        _, summaries = await self.run_summaries(run_id)
        return summaries.get(agent_id, DecisionStatus())

    async def run_status(self, run_id: str) -> RuleStatus:
        rule, _ = await self.run_summaries(run_id)
        return rule
