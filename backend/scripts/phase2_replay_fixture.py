"""Seed a paused long replay in a dedicated local test DB with runtime workers stopped."""
import asyncio
from uuid import uuid4

from app.application.command_processor import ProcessStatus
from app.bootstrap import build_processor, build_queries, build_resources
from app.config import Settings
from app.domain.commands import CommandEnvelope, CommandKind
from app.domain.configuration import default_v3_config
from app.infrastructure.postgres.experiments import build_experiment_service
from app.infrastructure.postgres.repositories import PostgresCommandInbox
from app.infrastructure.postgres.runs import build_run_creation_service
from app.infrastructure.postgres.scheduler import PostgresSchedulerSource


async def seed(resources):
    config = default_v3_config("tsinghua17_hybrid")
    config["perception"]["encounter_cooldown_ms"] = 0
    for actor in config["agents"]:
        actor["initial_location_id"] = {
            "沈知行": "auditorium-stage", "陈宇": "auditorium-seats", "李沐": "auditorium-seats",
        }.get(actor["name"], "auditorium-hearth")
    lecture = config["activities"][0]
    lecture.update(starts_at_ms=1000, ends_at_ms=91000)
    eid, rid = "browser-" + uuid4().hex, "browser-" + uuid4().hex
    await build_experiment_service(resources.sessions).create(eid, "浏览器受控验证", config)
    await build_run_creation_service(resources.sessions).create(rid, eid)
    queries = build_queries(resources)
    inbox = PostgresCommandInbox(resources.sessions)
    processor = build_processor(resources)

    async def process():
        if (await processor.process_next(rid)).status != ProcessStatus.APPLIED:
            raise RuntimeError("unexpected command result, check for competing workers")

    async def send(kind, **payload):
        await inbox.append(CommandEnvelope(
            command_id=uuid4().hex, request_id=uuid4().hex, run_id=rid, type=kind, payload=payload))
        await process()

    await send(CommandKind.VALIDATE_CONFIG)
    await send(CommandKind.START)
    await processor.advance_time(rid, 1000)
    view = await queries.state(rid)
    for name in ("沈知行", "陈宇", "林夏"):
        actor = next(x for x in view.agents if x.name == name)
        action = dict(action="JOIN_ACTIVITY", target=lecture["activity_id"])
        if name == "沈知行":
            action["message"] = "青梧47 <b>纯文本</b>"
        elif name == "林夏":
            action = dict(action="WAIT", target=None, activity_kind="sleep", duration_ms=80000)
        await send(CommandKind.PROPOSE_ACTION, run_epoch=view.run_epoch, agent_plan_version=actor.plan_version,
                   expires_at_sim_time_ms=99999, resource_revisions=[],
                   proposal=dict(agent_id=actor.agent_id, source="model", summary="现场验证", **action))
    source = PostgresSchedulerSource(resources.sessions)
    for tick in range(1220):
        await processor.advance_time(rid, 1000)
        if tick in (79, 89):
            for due in await source.due_actions(rid):
                await source.enqueue_completion(due)
                await process()
    await send(CommandKind.PAUSE)
    last = (await queries.state(rid)).last_seq
    if last <= 20000:
        raise RuntimeError("fixture too short for remote replay")
    print(rid, last)


async def main():
    settings = Settings(_env_file=None, llm_enabled=False, embedding_enabled=False)
    url = settings.sqlalchemy_url
    if url.host not in ("localhost", "127.0.0.1") or "test" not in (url.database or "").lower():
        raise SystemExit("requires an isolated local test database")
    resources = build_resources(settings)
    try:
        await seed(resources)
    finally:
        await resources.close()


if __name__ == "__main__":
    asyncio.run(main())
