"""Isolated Phase 1 acceptance. Run from backend with python -m scripts.phase1_day."""
import asyncio
from collections import Counter, defaultdict
import json
import sys
import time
from uuid import uuid4

from sqlalchemy import func, select

from app.application.scheduler import Scheduler
from app.bootstrap import build_processor, build_queries, build_resources
from app.config import Settings
from app.domain.commands import CommandEnvelope, CommandKind
from app.domain.configuration import default_v3_config
from app.infrastructure.postgres.experiments import build_experiment_service
from app.infrastructure.postgres.models import DecisionJob, EventRecord, Memory, ModelCall, Run
from app.infrastructure.postgres.repositories import PostgresCommandInbox
from app.infrastructure.postgres.runs import build_run_creation_service
from app.infrastructure.postgres.scheduler import PostgresSchedulerSource
from app.infrastructure.providers.model import OpenAICompatibleProviderAdapter
from app.workers.cognition import build_cognition_loops
from app.workers.outbox import run as dispatch


async def summary(resources, rid):
    async with resources.sessions() as session:
        data = (await session.execute(select(EventRecord.type, EventRecord.sim_time_ms, EventRecord.payload)
                                      .where(EventRecord.run_id == rid).order_by(EventRecord.seq))).all()
        calls = (await session.execute(select(DecisionJob.agent_id, ModelCall.prompt_version,
                                              ModelCall.input_tokens, ModelCall.output_tokens, ModelCall.error_code,
                                              ModelCall.call_id, DecisionJob.input_context["campus_calls"],
                                              ModelCall.latency_ms, ModelCall.request_status)
                    .join(DecisionJob, ModelCall.job_id == DecisionJob.job_id).where(ModelCall.run_id == rid))).all()
        memories = await session.scalar(select(func.count()).select_from(Memory).where(Memory.run_id == rid))
    totals = defaultdict(Counter)
    times = defaultdict(list)
    errors = Counter()
    for agent, prompt, inputs, outputs, error, call_id, metadata, latency, status in calls:
        info = (metadata or {}).get(call_id, {})
        purpose = "plan" if info.get("plan", "plan" in (prompt or "")) else "decision"
        totals[agent][purpose] += 1
        totals[agent][purpose + ("_failed" if error or status != "succeeded" else "_ok")] += 1
        if info.get("items") == 0:
            totals[agent]["empty_plan"] += 1
        totals[agent]["model_ms"] += latency or 0
        totals[agent]["input"] += inputs or 0
        totals[agent]["output"] += outputs or 0
        if error:
            errors[error] += 1
    for kind, ms, payload in data:
        agent = payload.get("agent_id")
        if kind == "ActionStarted":
            activity = payload.get("activity_kind") or payload.get("type")
            totals[agent][activity] += 1
            if activity in ("sleep", "meal", "wash"):
                times[agent].append([activity, ms, payload["ends_at_ms"]])
        if exp := payload.get("experience"):
            actual = exp.get("activity_kind") or exp["type"]
            result = "interrupted" if kind == "ActionInterrupted" else "completed"
            totals[agent][result + "_" + actual] += 1
            totals[agent]["elapsed_" + actual] += exp["ended_at_ms"] - exp["started_at_ms"]
        if kind == "DecisionRecorded":
            totals[agent][payload["source"]] += 1
            for entry in payload.get("schedule_delta", {}).get("upsert", []):
                totals[agent][entry["source"] + "_items"] += 1
        if kind == "ActionRejected":
            errors["reject_" + payload["reason"]] += 1
        if kind == "ActionInterrupted":
            errors["interrupt_" + payload["reason"]] += 1
    print(json.dumps({"per_agent": totals, "timelines_ms": times, "reasons": errors, "memories": memories}), flush=True)


async def run(resources, live, rules_factor=None, *, campaign=None):
    sessions = resources.sessions
    resume = campaign is not None and campaign.resume
    async with sessions() as session:
        count = await session.scalar(select(func.count()).select_from(Run))
        if resume:
            saved = await session.get(Run, campaign.run_id)
            if (count != 1 or not saved or saved.status != "PAUSED" or saved.model_requests_reserved
                    or not 0 < saved.sim_time_ms < campaign.seconds * 1000
                    or saved.model_requests_used != campaign.spent() or saved.max_model_requests != campaign.limit):
                raise RuntimeError("paused run and durable HTTP ledger do not match")
        elif count or await resources.redis.dbsize():
            raise RuntimeError("requires empty test services")
    rid = campaign.run_id if campaign else "test-day-" + uuid4().hex
    eid = "test-exp-" + uuid4().hex
    cfg = default_v3_config("tsinghua17_hybrid" if live else "tsinghua17")
    if campaign:
        cfg = campaign.config()
    if rules_factor:
        cfg["campus_clock"]["time_multiplier"] = rules_factor
        for activity in cfg["activities"]:
            for field in ("starts_at_ms", "ends_at_ms"):
                activity[field] = activity[field] * 60 // rules_factor
    if not resume:
        await build_experiment_service(sessions).create(eid, "Phase 1 day" if not campaign else rid, cfg)
        await build_run_creation_service(sessions).create(rid, eid)
    inbox = PostgresCommandInbox(sessions)
    source = PostgresSchedulerSource(sessions)
    scheduler = Scheduler(source, build_processor(resources))
    queries = build_queries(resources)
    stop = asyncio.Event()
    gateway = campaign.gateway(resources.settings) if campaign else OpenAICompatibleProviderAdapter(
        base_url=resources.settings.llm_base_url, model=resources.settings.llm_model,
        api_key=resources.settings.llm_api_key.get_secret_value(), max_http_requests=3000,
    ) if live else None
    consumer, worker = build_cognition_loops(resources, adapter=gateway)
    tasks = [asyncio.create_task(loop(resources, stop)) for loop in (dispatch, consumer, worker)]

    async def enqueue(kind):
        await inbox.append(CommandEnvelope(run_id=rid, type=kind, command_id=uuid4().hex,
                                           request_id=uuid4().hex, payload={}))

    try:
        if resume:
            await enqueue(CommandKind.RESUME)
        else:
            await enqueue(CommandKind.VALIDATE_CONFIG)
            await enqueue(CommandKind.START)
        start = sample = time.monotonic()
        # Allow the last offset sleeper to wake up after the second morning.
        seconds = (2901 * 60 / rules_factor) if rules_factor else (1440 if live else 10)
        if campaign:
            seconds = campaign.seconds
        restarted = False
        while True:
            await scheduler.tick()
            async with sessions() as session:
                ms = await session.scalar(select(Run.sim_time_ms).where(Run.run_id == rid))
            if rules_factor and not restarted and ms >= 1080000 * 60 // rules_factor:
                await enqueue(CommandKind.PAUSE)
                await scheduler.tick()
                before = await queries.state(rid)
                if before.status != "PAUSED" or not all(a.is_sleeping for a in before.agents):
                    raise RuntimeError("expected paused sleeping campus at midnight")
                await asyncio.sleep(1)
                scheduler = Scheduler(source, build_processor(resources))
                await scheduler.recover()
                if (await queries.state(rid)).sim_time_ms != before.sim_time_ms:
                    raise RuntimeError("paused clock drift")
                await enqueue(CommandKind.RESUME)
                await scheduler.tick()
                print("NIGHT_RECOVERED", before.sim_time_ms, flush=True)
                restarted = True
            if campaign and gateway.blocked:
                campaign.halt()
            if gateway and gateway.blocked:
                break
            if time.monotonic() >= sample:
                metrics = await queries.metrics(rid)
                print(metrics.model_dump_json(), gateway.http_requests if gateway else 0, flush=True)
                if campaign:
                    if campaign.unsafe(metrics, gateway):
                        campaign.halt()
                        break
                sample += 60
                if live and metrics.model_calls.total >= 30 and not metrics.model_calls.succeeded:
                    break
            if ms >= seconds*1000 or time.monotonic()-start > seconds+90 or any(t.done() for t in tasks):
                break
            await asyncio.sleep(0.2)
        await enqueue(CommandKind.STOP)
        await scheduler.tick()
        for _ in range(100):
            await asyncio.sleep(0.25)
            stats = await queries.metrics(rid)
            if not stats.budget.reserved and not stats.outbox_unpublished and not stats.decisions.running_jobs:
                break
        await asyncio.sleep(3)
        metrics = await queries.metrics(rid)
        print(metrics.model_dump_json(), gateway.http_requests if gateway else 0, flush=True)
        await summary(resources, rid)
        if ((gateway and gateway.blocked) or metrics.sim_time_ms < seconds*1000 or metrics.budget.reserved or metrics.decisions.failed_jobs
                or (live and not metrics.model_calls.succeeded) or metrics.status != "FINISHED"):
            raise RuntimeError("incomplete run")
        if rules_factor and (not restarted or metrics.model_calls.total):
            raise RuntimeError("rule-only run invariants violated")
        if campaign:
            await campaign.report(sessions)
        print("RULES_COMPLETE" if rules_factor else "DAY_COMPLETE" if live else "SMOKE_COMPLETE", flush=True)
    finally:
        stop.set()
        await asyncio.gather(*tasks)


async def main():
    if sys.argv[1:] not in (["--live"], ["--smoke"], ["--rules60"], ["--rules120"]):
        raise SystemExit("choose --smoke, --rules60, --rules120 or --live")
    live = sys.argv[1] == "--live"
    settings = Settings(_env_file=None, llm_enabled=live, embedding_enabled=False,
                        llm_base_url="https://api.deepseek.com", llm_model="deepseek-flash",
                        event_stream="phase1:test:events")
    if "test" not in (settings.sqlalchemy_url.database or "").lower():
        raise RuntimeError("requires isolated test database")
    if live and not settings.llm_api_key.get_secret_value():
        raise RuntimeError("missing backend model configuration")
    resources = build_resources(settings)
    try:
        await run(resources, live, {"--rules60": 60, "--rules120": 120}.get(sys.argv[1]))
    finally:
        await resources.close()


if __name__ == "__main__":
    asyncio.run(main())
