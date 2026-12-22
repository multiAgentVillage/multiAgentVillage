"""Read rule-task status without inferring authoritative movement from suggestions."""
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.application.decision_service import DecisionStatus, RuleStatus
from app.infrastructure.postgres.models import CommandRecord, DecisionJob, ModelCall, Run


def invalid_output_filter():
    return or_(ModelCall.error_code == "invalid_model_output",
               ModelCall.error_code.startswith("invalid_model_output.", autoescape=True))


def rejected_count(run_id: str):
    return select(func.count(CommandRecord.command_id)).where(
        CommandRecord.run_id == run_id, CommandRecord.type == "ProposeAction",
        CommandRecord.status == "rejected",
    )


def _status_from_record(record) -> DecisionStatus:
    error = record.error_code
    if record.proposal_status == "rejected":
        error = record.rejection_reason
    failed = record.status == "failed" or record.proposal_status == "rejected"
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
    if source not in ("rule", "model", "human"):
        source = "rule"
    return DecisionStatus(
        status=status,
        source=source,
        summary=proposal.get("summary"),
        error_code=error if failed else None,
    )


class DecisionReadService:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    @staticmethod
    def _latest_query(run_id: str):
        return (
            select(
                DecisionJob.agent_id,
                DecisionJob.status,
                DecisionJob.result,
                DecisionJob.error_code,
                CommandRecord.status.label("proposal_status"),
                CommandRecord.rejection_reason,
            )
            .outerjoin(CommandRecord, and_(
                CommandRecord.run_id == DecisionJob.run_id,
                CommandRecord.command_id == DecisionJob.result["proposal_command_id"].astext,
            ))
            .where(DecisionJob.run_id == run_id)
        )

    @staticmethod
    async def _status(session: AsyncSession, run_id: str) -> RuleStatus:
        # Independent denominators. A job may have several calls and one rejected fallback.
        failed = select(func.count()).select_from(DecisionJob).where(
            DecisionJob.run_id == run_id, DecisionJob.status == "failed")
        invalid = select(func.count()).select_from(ModelCall).where(
            ModelCall.run_id == run_id, invalid_output_filter())
        row = (await session.execute(select(
            Run.config_snapshot["simulation_mode"].astext, failed.scalar_subquery(),
            rejected_count(run_id).scalar_subquery(), invalid.scalar_subquery(),
        ).where(Run.run_id == run_id))).one_or_none()
        if row is None:
            return RuleStatus()
        mode, failures, rejected, errors = row
        return RuleStatus(
            mode="hybrid" if mode == "hybrid" else "rule",
            status="degraded" if failures else "ok", failed_jobs=failures,
            rejected_proposals=rejected, invalid_output=errors,
            message="有决策任务执行失败" if failures else None,
        )

    async def run_summaries(self, run_id: str) -> tuple[RuleStatus, dict[str, DecisionStatus]]:
        async with self.sessions() as session:
            rule = await self._status(session, run_id)
            # DISTINCT ON returns at most 1 latest row per agent, keeping 500ms /state O(agents).
            records = (await session.execute(
                self._latest_query(run_id)
                .distinct(DecisionJob.agent_id)
                .order_by(DecisionJob.agent_id, DecisionJob.created_at.desc(), DecisionJob.job_id.desc())
            )).all()
        summaries = {record.agent_id: _status_from_record(record) for record in records}
        return rule, summaries

    async def agent_status(self, run_id: str, agent_id: str) -> DecisionStatus:
        async with self.sessions() as session:
            record = (await session.execute(
                self._latest_query(run_id)
                .where(DecisionJob.agent_id == agent_id)
                .order_by(DecisionJob.created_at.desc(), DecisionJob.job_id.desc())
                .limit(1)
            )).first()
        if record is None:
            return DecisionStatus()
        return _status_from_record(record)

    async def run_status(self, run_id: str) -> RuleStatus:
        async with self.sessions() as session:
            return await self._status(session, run_id)
