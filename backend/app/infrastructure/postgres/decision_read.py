"""PostgreSQL read queries behind DecisionReadService; no world writes here."""
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.application.decision_read import DecisionResourceNotFound
from app.domain.decisions import DecisionStatusView, RuleStatusView
from app.infrastructure.postgres.models import AgentState, CommandRecord, DecisionJob, Run


class PostgresDecisionReadQueries:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def agent_status(self, run_id: str, agent_id: str) -> DecisionStatusView:
        async with self.sessions() as session:
            run = await session.get(Run, run_id)
            if run is None:
                raise DecisionResourceNotFound("run")
            if await session.get(AgentState, (run_id, agent_id)) is None:
                raise DecisionResourceNotFound("agent")
            job = (await session.scalars(select(DecisionJob).where(
                DecisionJob.run_id == run_id, DecisionJob.agent_id == agent_id,
            ).order_by(DecisionJob.created_at.desc(), DecisionJob.job_id.desc()).limit(1))).one_or_none()
            if job is None:
                return DecisionStatusView(status="idle", source="rule")
            if job.status in ("pending", "running"):
                return DecisionStatusView(
                    status="running" if job.status == "running" else "pending",
                    source="rule", job_status=job.status,
                )
            if job.status == "failed":
                return DecisionStatusView(
                    status="failed", source="rule", error_code=job.error_code, job_status="failed",
                )
            if job.status == "cancelled":
                return DecisionStatusView(status="idle", source="rule", job_status="cancelled")
            # completed: the proposal's world result decides what to display.
            result = job.result if isinstance(job.result, dict) else {}
            proposal = result.get("proposal") if isinstance(result, dict) else None
            summary = proposal.get("summary") if isinstance(proposal, dict) else None
            command_id = result.get("proposal_command_id")
            if not command_id:
                return DecisionStatusView(
                    status="failed", source="rule", error_code="missing_proposal_command",
                    job_status="completed",
                )
            command = await session.get(CommandRecord, command_id)
            if command is None:
                return DecisionStatusView(
                    status="failed", source="rule", error_code="missing_proposal_command",
                    job_status="completed",
                )
            if command.status == "pending":
                return DecisionStatusView(
                    status="pending", source="rule", summary=summary, job_status="completed",
                )
            if command.status == "rejected":
                return DecisionStatusView(
                    status="failed", source="rule", summary=summary,
                    error_code=command.rejection_reason, job_status="completed",
                )
            return DecisionStatusView(status="idle", source="rule", summary=summary, job_status="completed")

    async def run_status(self, run_id: str) -> RuleStatusView:
        async with self.sessions() as session:
            if await session.get(Run, run_id) is None:
                raise DecisionResourceNotFound("run")
            failed = (await session.scalar(select(func.count()).select_from(DecisionJob).where(
                DecisionJob.run_id == run_id, DecisionJob.status == "failed",
            ))) or 0
            if failed:
                return RuleStatusView(status="degraded", failed_jobs=failed, message=f"{failed}个决策任务失败")
            return RuleStatusView(status="ok", failed_jobs=0)
