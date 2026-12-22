"""Operator-only decision diagnostics. Run inside the backend container, never as an HTTP route."""
import argparse
import asyncio
import json

from sqlalchemy import and_, select, text

from app.bootstrap import build_resources
from app.config import Settings
from app.infrastructure.postgres.decision_reads import DecisionReadService, invalid_output_filter
from app.infrastructure.postgres.models import CommandRecord, DecisionJob, EventRecord, ModelCall, Run
from app.infrastructure.redis.diagnostics import OutputSamples


async def report(session, run_id: str) -> dict:
    status = await DecisionReadService._status(session, run_id)
    calls = await session.execute(select(
        ModelCall.call_id, ModelCall.job_id, DecisionJob.agent_id, ModelCall.prompt_version,
        ModelCall.error_code, ModelCall.request_status, ModelCall.latency_ms,
        DecisionJob.input_context["output_errors"][ModelCall.call_id].label("diagnostic"),
    ).join(DecisionJob, DecisionJob.job_id == ModelCall.job_id).where(
        ModelCall.run_id == run_id, invalid_output_filter(),
    ).order_by(ModelCall.started_at, ModelCall.call_id))
    rejected = await session.execute(select(
        CommandRecord.command_id, CommandRecord.rejection_reason, EventRecord.seq,
        EventRecord.sim_time_ms, DecisionJob.job_id, DecisionJob.agent_id,
        DecisionJob.result["proposal"]["source"].astext.label("source"),
        DecisionJob.result["proposal"]["action"].astext.label("action"),
        DecisionJob.result["rejection_timing"].label("timing"),
    ).outerjoin(DecisionJob, and_(
        DecisionJob.run_id == CommandRecord.run_id,
        DecisionJob.result["proposal_command_id"].astext == CommandRecord.command_id,
    )).outerjoin(EventRecord, EventRecord.event_id == CommandRecord.result_event_id).where(
        CommandRecord.run_id == run_id, CommandRecord.type == "ProposeAction", CommandRecord.status == "rejected",
    ).order_by(EventRecord.seq))
    failed = await session.execute(select(
        DecisionJob.job_id, DecisionJob.agent_id, DecisionJob.error_code, DecisionJob.attempts,
    ).where(DecisionJob.run_id == run_id, DecisionJob.status == "failed"))
    return dict(run_id=run_id, counts=status.model_dump(),
                invalid_outputs=[dict(r) for r in calls.mappings()],
                rejections=[dict(r) for r in rejected.mappings()],
                failed_jobs=[dict(r) for r in failed.mappings()])


async def run(command: str, run_id: str) -> dict:
    resources = build_resources(Settings())
    samples = OutputSamples(resources.redis)
    try:
        if command == "clear":
            await samples.clear(run_id)
            return {"cleared": True}
        async with resources.sessions() as session:
            await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            if not await session.scalar(select(Run.run_id).where(Run.run_id == run_id)):
                raise SystemExit("Run not found")
            if command == "report":
                return await report(session, run_id)
        if command == "enable":
            return {"remaining_seconds": await samples.enable(run_id)}
        return await samples.read(run_id)
    finally:
        await resources.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("report", "enable", "samples", "clear"))
    parser.add_argument("run_id")
    args = parser.parse_args()
    try:
        print(json.dumps(asyncio.run(run(args.command, args.run_id)), ensure_ascii=False, indent=2))
    except Exception as exc:
        raise SystemExit(f"Diagnostics unavailable ({type(exc).__name__})") from None
