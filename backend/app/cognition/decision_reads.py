"""Read rule-task status without inferring authoritative movement from suggestions. 规范位置：app.cognition.decision_reads。"""
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cognition.decision_service import DecisionStatus, RuleStatus
from app.kernel.models import CommandRecord, DecisionJob, Run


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
    if source not in ("rule", "model"):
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

    async def _run_mode_and_failures(self, session: AsyncSession, run_id: str) -> tuple[str, int]:
        run = await session.get(Run, run_id)
        mode = (run.config_snapshot.get("simulation_mode", "rule") if run is not None else "rule")
        if mode not in ("rule", "hybrid"):
            mode = "rule"
        failures = int(await session.scalar(
            select(func.count(DecisionJob.job_id))
            .outerjoin(CommandRecord, and_(
                CommandRecord.run_id == DecisionJob.run_id,
                CommandRecord.command_id == DecisionJob.result["proposal_command_id"].astext,
            ))
            .where(
                DecisionJob.run_id == run_id,
                or_(DecisionJob.status == "failed", CommandRecord.status == "rejected"),
            )
        ) or 0)
        return mode, failures

    async def run_summaries(self, run_id: str) -> tuple[RuleStatus, dict[str, DecisionStatus]]:
        async with self.sessions() as session:
            mode, failures = await self._run_mode_and_failures(session, run_id)
            # DISTINCT ON returns at most 1 latest row per agent, keeping 500ms /state O(agents).
            records = (await session.execute(
                self._latest_query(run_id)
                .distinct(DecisionJob.agent_id)
                .order_by(DecisionJob.agent_id, DecisionJob.created_at.desc(), DecisionJob.job_id.desc())
            )).all()
        summaries = {record.agent_id: _status_from_record(record) for record in records}
        rule = RuleStatus(
            mode=mode,
            status="degraded" if failures else "ok",
            failed_jobs=failures,
            message="有规则任务失败或提案被拒绝" if failures else None,
        )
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
            mode, failures = await self._run_mode_and_failures(session, run_id)
        return RuleStatus(
            mode=mode,
            status="degraded" if failures else "ok",
            failed_jobs=failures,
            message="有规则任务失败或提案被拒绝" if failures else None,
        )
