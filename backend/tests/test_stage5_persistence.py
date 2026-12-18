"""Real PostgreSQL (+ Redis) integration tests for Stage 5:
- Automatic snapshots on interval & RunStopped + ReplayService parity (0 LLM calls)
- Spoiler-free historical memories via /replay/agents/{id}
- Safe transactional cascade DELETE across all 11 child tables without touching experiments
- Redis Streams consumer poison-pill hardening after run deletion
"""
from __future__ import annotations

import os
from uuid import uuid4

import pytest
import pytest_asyncio
from redis.asyncio import Redis
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.simulation.command_processor import CommandProcessor, ProcessStatus
from app.replay.replay_service import ReplayService
from app.cognition.observers import CognitionObserver, RuleDecisionObserver
from app.config import Settings
from app.simulation.commands import CommandEnvelope, CommandKind
from app.experiments.configuration import default_v3_config
from app.simulation.events import DomainEvent, EventType
from app.simulation.archive_store import PostgresRunArchiveStore
from app.experiments.store import build_experiment_service
from app.kernel.models import (
    Activity,
    AgentProfile,
    AgentState,
    CommandRecord,
    ConsumerReceipt,
    DecisionJob,
    EventRecord,
    Experiment,
    LocationState,
    Memory,
    ModelCall,
    OutboxRecord,
    Run,
    Snapshot,
)
from app.cognition.observations_store import PostgresObservationStore
from app.replay.replay_store import PostgresReplayStore
from app.simulation.snapshots_store import PostgresSnapshotStore
from app.simulation.repositories import (
    PostgresCommandInbox,
    PostgresTransactionalCommandWriter,
    PostgresUnitOfWork,
    RuntimeCommandCodec,
)
from app.simulation.errors import RunNotFound, RunRunningDeleteForbidden
from app.cognition.rule_jobs_store import PostgresRuleJobStore
from app.simulation.runs_store import build_run_creation_service
from app.realtime.workbench_store import PostgresWorkbenchQueries
from app.realtime.realtime import ConnectionManager, RealtimeObserver
from app.platform.transport import EventHub, RedisStreamTransport

if os.getenv("RUN_POSTGRES_TESTS") != "1":
    pytest.skip("requires RUN_POSTGRES_TESTS=1 and an independent migrated test DB", allow_module_level=True)

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def stage5_sandbox():
    settings = Settings()
    url = settings.sqlalchemy_url
    if not url.database or "test" not in url.database.lower():
        pytest.fail("Stage 5 persistence tests require an independent test database containing 'test'")
    engine = create_async_engine(url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    redis_client = None
    if os.getenv("RUN_REDIS_TESTS") == "1":
        redis_client = Redis.from_url(settings.redis_url.get_secret_value(), decode_responses=True)

    prefix = f"stage5-{uuid4().hex[:10]}"
    created_runs: list[str] = []
    created_exps: list[str] = []

    async def create_run(*, preset: str = "demo8_hybrid"):
        exp_id = f"{prefix}-exp-{len(created_exps)}"
        run_id = f"{prefix}-run-{len(created_runs)}"
        config = default_v3_config(preset=preset)
        exp_svc = build_experiment_service(sessions)
        await exp_svc.create(exp_id, f"Stage5测试-{len(created_exps)}", config)
        created_exps.append(exp_id)
        run_svc = build_run_creation_service(sessions)
        await run_svc.create(run_id, exp_id)
        created_runs.append(run_id)
        return exp_id, run_id

    yield sessions, redis_client, create_run, prefix

    # Clean up any remaining test runs & experiments
    archive = PostgresRunArchiveStore(sessions)
    for rid in reversed(created_runs):
        async with sessions() as session, session.begin():
            run = await session.get(Run, rid)
            if run is not None and run.status == "RUNNING":
                run.status = "FINISHED"
        try:
            await archive.delete_run(rid)
        except RunNotFound:
            pass
    async with sessions() as session, session.begin():
        for eid in reversed(created_exps):
            await session.execute(delete(AgentProfile).where(AgentProfile.experiment_id == eid))
            await session.execute(delete(Experiment).where(Experiment.experiment_id == eid))
    if redis_client is not None:
        await redis_client.aclose()
    await engine.dispose()


async def test_snapshots_replay_parity_spoiler_free_and_zero_llm_calls(stage5_sandbox):
    sessions, _redis, create_run, _prefix = stage5_sandbox
    _exp_id, run_id = await create_run()
    inbox = PostgresCommandInbox(sessions)
    processor = CommandProcessor(
        lambda: PostgresUnitOfWork(sessions),
        RuntimeCommandCodec(),
        snapshot_interval=2,
    )
    obs_store = PostgresObservationStore(sessions)
    replay = ReplayService.from_source(PostgresReplayStore(sessions, snapshot_store_factory=lambda s: PostgresSnapshotStore(s)))
    queries = PostgresWorkbenchQueries(sessions)

    async def send(kind: CommandKind, payload: dict | None = None):
        await inbox.append(CommandEnvelope(
            command_id=f"cmd-{uuid4().hex}",
            request_id=f"req-{uuid4().hex}",
            run_id=run_id,
            type=kind,
            payload=payload or {},
        ))
        return await processor.process_next(run_id)

    assert (await send(CommandKind.VALIDATE_CONFIG)).status == ProcessStatus.APPLIED
    assert (await send(CommandKind.START)).status == ProcessStatus.APPLIED
    assert await processor.advance_time(run_id, 1000)
    assert (await send(CommandKind.PUBLISH_NOTICE, {"content": "公告A", "recipient_agent_ids": []})).status == ProcessStatus.APPLIED

    # Exercise instant WAIT (duration_ms=None), timed WAIT, and JOIN_ACTIVITY with location_note
    live_before_notes = await queries.state(run_id)
    bg_agent = next(a for a in live_before_notes.agents if a.tier == "background")
    note_loc_id = bg_agent.location_id
    assert note_loc_id is not None

    # 1. Instant WAIT with location_note (no ActionStarted emitted)
    res_instant = await send(CommandKind.PROPOSE_ACTION, {
        "run_epoch": live_before_notes.run_epoch,
        "agent_plan_version": bg_agent.plan_version,
        "resource_revisions": [],
        "expires_at_sim_time_ms": 60_000,
        "proposal": {
            "agent_id": bg_agent.agent_id,
            "action": "WAIT",
            "target": None,
            "source": "model",
            "summary": "PG即时便签",
            "duration_ms": None,
            "location_note": "PG即时便签内容",
        },
    })
    assert res_instant.status == ProcessStatus.APPLIED

    # 2. Timed WAIT with location_note (DecisionRecorded + ActionStarted share authoritative note_id)
    live_after_instant = await queries.state(run_id)
    bg_agent_2 = next(a for a in live_after_instant.agents if a.agent_id == bg_agent.agent_id)
    res_timed = await send(CommandKind.PROPOSE_ACTION, {
        "run_epoch": live_after_instant.run_epoch,
        "agent_plan_version": bg_agent_2.plan_version,
        "resource_revisions": [],
        "expires_at_sim_time_ms": 60_000,
        "proposal": {
            "agent_id": bg_agent_2.agent_id,
            "action": "WAIT",
            "target": None,
            "source": "model",
            "summary": "PG定时便签",
            "activity_description": "写读书笔记",
            "emoji": "📝",
            "duration_ms": 5_000,
            "location_note": "PG定时便签内容",
        },
    })
    assert res_timed.status == ProcessStatus.APPLIED

    # 3. JOIN_ACTIVITY with location_note (pick any agent already in an activity's location/arena)
    join_activity_loc: str | None = None
    for act in live_after_instant.activities:
        act_loc_view = next((l for l in live_after_instant.locations if l.location_id == act.location_id), None)
        candidate = next(
            (
                a for a in live_after_instant.agents
                if a.agent_id != bg_agent.agent_id
                and a.tier == "background"
                and (
                    a.location_id == act.location_id
                    or (act_loc_view and act_loc_view.arena_id and a.arena_id == act_loc_view.arena_id)
                )
            ),
            None,
        )
        if candidate is not None:
            res_join = await send(CommandKind.PROPOSE_ACTION, {
                "run_epoch": live_after_instant.run_epoch,
                "agent_plan_version": candidate.plan_version,
                "resource_revisions": [],
                "expires_at_sim_time_ms": 60_000,
                "proposal": {
                    "agent_id": candidate.agent_id,
                    "action": "JOIN_ACTIVITY",
                    "target": act.activity_id,
                    "source": "model",
                    "summary": "PG参加活动留言",
                    "duration_ms": 10_000,
                    "location_note": "PG活动便签内容",
                },
            })
            assert res_join.status == ProcessStatus.APPLIED
            join_activity_loc = candidate.location_id or act.location_id
            break

    assert await processor.advance_time(run_id, 2000)
    assert (await send(CommandKind.PUBLISH_NOTICE, {"content": "公告B", "recipient_agent_ids": []})).status == ProcessStatus.APPLIED
    assert (await send(CommandKind.STOP)).status == ProcessStatus.APPLIED

    # Materialize observation memories for the two notices
    async with sessions() as session:
        evs = (await session.scalars(
            select(EventRecord).where(EventRecord.run_id == run_id).order_by(EventRecord.seq)
        )).all()
    for row in evs:
        if row.type == EventType.NOTICE_PUBLISHED.value:
            ev = DomainEvent.model_validate(row, from_attributes=True)
            await obs_store.record(ev, tuple(ev.payload["recipient_agent_ids"]))

    # Verify automatic snapshots were persisted
    meta = await replay.bootstrap(run_id)
    assert len(meta.snapshot_cursors) >= 2
    assert meta.total_seq == len(evs)
    assert meta.duration_ms == 3000

    live_end = await queries.state(run_id)
    replayed_with_snap = await replay.view_at(run_id)
    assert replayed_with_snap.snapshot_seq_used is not None
    assert replayed_with_snap.state.status == live_end.status == "FINISHED"
    assert len(replayed_with_snap.state.agents) == len(live_end.agents)

    # Clear snapshots and confirm identical state reconstruction from seq=0 (including notes[*].note_id!)
    async with sessions() as session, session.begin():
        await session.execute(delete(Snapshot).where(Snapshot.run_id == run_id))
    replayed_no_snap = await replay.view_at(run_id)
    assert replayed_no_snap.snapshot_seq_used is None
    assert replayed_no_snap.state.model_dump(exclude={"sampled_at"}) == replayed_with_snap.state.model_dump(exclude={"sampled_at"})

    loc_live = {loc.location_id: loc for loc in live_end.locations}
    loc_snap = {loc.location_id: loc for loc in replayed_with_snap.state.locations}
    loc_raw = {loc.location_id: loc for loc in replayed_no_snap.state.locations}
    assert [n.text for n in loc_raw[note_loc_id].notes] == ["PG即时便签内容", "PG定时便签内容"]
    assert [n.note_id for n in loc_raw[note_loc_id].notes] == [n.note_id for n in loc_snap[note_loc_id].notes]
    assert [n.note_id for n in loc_raw[note_loc_id].notes] == [n.note_id for n in loc_live[note_loc_id].notes]
    if join_activity_loc is not None:
        assert [n.note_id for n in loc_raw[join_activity_loc].notes] == [n.note_id for n in loc_live[join_activity_loc].notes]

    # Spoiler-free historical memories
    notice_seqs = [row.seq for row in evs if row.type == EventType.NOTICE_PUBLISHED.value]
    assert len(notice_seqs) == 2
    first_agent = live_end.agents[0].agent_id
    early_detail = await replay.agent_at(run_id, first_agent, at_seq=notice_seqs[0])
    late_detail = await replay.agent_at(run_id, first_agent, at_seq=notice_seqs[1])
    assert any("公告A" in m.content for m in early_detail.memories)
    assert not any("公告B" in m.content for m in early_detail.memories)
    assert any("公告B" in m.content for m in late_detail.memories)

    # Verify zero model_calls were created during replay
    async with sessions() as session:
        model_call_count = await session.scalar(select(func.count(ModelCall.call_id)).where(ModelCall.run_id == run_id))
    assert model_call_count == 0


async def test_safe_cascade_delete_protects_running_and_preserves_experiment_and_hardens_consumers(stage5_sandbox):
    sessions, redis_client, create_run, prefix = stage5_sandbox
    exp_id, run_id = await create_run()
    inbox = PostgresCommandInbox(sessions)
    processor = CommandProcessor(
        lambda: PostgresUnitOfWork(sessions),
        RuntimeCommandCodec(),
        snapshot_interval=1,
    )
    archive = PostgresRunArchiveStore(sessions)
    queries = PostgresWorkbenchQueries(sessions)

    async def send(kind: CommandKind, payload: dict | None = None):
        await inbox.append(CommandEnvelope(
            command_id=f"cmd-{uuid4().hex}",
            request_id=f"req-{uuid4().hex}",
            run_id=run_id,
            type=kind,
            payload=payload or {},
        ))
        return await processor.process_next(run_id)

    assert (await send(CommandKind.VALIDATE_CONFIG)).status == ProcessStatus.APPLIED
    assert (await send(CommandKind.START)).status == ProcessStatus.APPLIED
    assert (await send(CommandKind.PUBLISH_NOTICE, {"content": "删除测试通知", "recipient_agent_ids": []})).status == ProcessStatus.APPLIED

    # Capture a committed event before deletion to simulate stale Redis Stream delivery
    async with sessions() as session:
        notice_row = await session.scalar(
            select(EventRecord).where(EventRecord.run_id == run_id, EventRecord.type == "NoticePublished")
        )
        assert notice_row is not None
        stale_event = DomainEvent.model_validate(notice_row, from_attributes=True)
        # Also populate memories & consumer receipts to verify full 11-table cascade
        exp_profiles_before = await session.scalar(
            select(func.count(AgentProfile.agent_id)).where(AgentProfile.experiment_id == exp_id)
        )
    assert exp_profiles_before == 8
    await PostgresObservationStore(sessions).record(stale_event, tuple(stale_event.payload["recipient_agent_ids"]))

    # RUNNING run MUST refuse deletion with RunRunningDeleteForbidden
    with pytest.raises(RunRunningDeleteForbidden):
        await archive.delete_run(run_id)

    # Filtered list_runs finds our run by status, map_id, and keyword
    listed = await queries.list_runs(status="RUNNING", map_id="campus-grid-v1", q=run_id)
    assert listed.total == 1 and listed.items[0].run_id == run_id
    listed_wrong_map = await queries.list_runs(map_id="nonexistent-map-v99", q=run_id)
    assert listed_wrong_map.total == 0

    # Anti-forgery negative assertions WHILE Run STILL EXISTS:
    # Both a non-existent event_id and a tampered payload for an existing Run MUST raise ValueError!
    forged_missing_event = stale_event.model_copy(update={"event_id": f"evt-forged-{uuid4().hex}"})
    tampered_payload_event = stale_event.model_copy(update={
        "payload": {**stale_event.payload.to_dict(), "content": "被篡改的伪造通知"},
    })
    for bad_event in (forged_missing_event, tampered_payload_event):
        with pytest.raises(ValueError):
            await RealtimeObserver(sessions, ConnectionManager()).on_event(bad_event)
        with pytest.raises(ValueError):
            await PostgresObservationStore(sessions).record(bad_event, ())
        with pytest.raises(ValueError):
            await PostgresRuleJobStore(sessions, command_writer_factory=lambda s: PostgresTransactionalCommandWriter(s)).observe(bad_event)

    # Pause then delete -> allowed!
    assert (await send(CommandKind.PAUSE)).status == ProcessStatus.APPLIED
    assert await archive.delete_run(run_id) == run_id

    # Every single child table + runs must have 0 rows for run_id, while Experiment & AgentProfiles remain intact
    async with sessions() as session:
        for model in (
            Run, ModelCall, DecisionJob, Memory, OutboxRecord, ConsumerReceipt,
            CommandRecord, EventRecord, Snapshot, AgentState, Activity, LocationState,
        ):
            count = await session.scalar(select(func.count()).select_from(model).where(model.run_id == run_id))
            assert count == 0, f"{model.__tablename__} leaked rows after delete_run"
        assert await session.get(Experiment, exp_id) is not None
        exp_profiles_after = await session.scalar(
            select(func.count(AgentProfile.agent_id)).where(AgentProfile.experiment_id == exp_id)
        )
        assert exp_profiles_after == exp_profiles_before

    # Deleting again raises RunNotFound
    with pytest.raises(RunNotFound):
        await archive.delete_run(run_id)

    # Consumer poison-pill hardening: stale event for deleted run skips cleanly without raising
    await RealtimeObserver(sessions, ConnectionManager()).on_event(stale_event)
    assert await PostgresObservationStore(sessions).record(stale_event, ()) is False
    assert await PostgresRuleJobStore(sessions, command_writer_factory=lambda s: PostgresTransactionalCommandWriter(s)).observe(stale_event) is False

    # If Redis tests are enabled, verify Redis Stream XACK clears pending to 0
    if redis_client is not None:
        stream_name = f"campus:test:{prefix}"
        group_name = f"display-{prefix}"
        transport = RedisStreamTransport(redis_client, stream_name=stream_name)
        await transport.publish(stale_event)
        hub = EventHub()
        hub.subscribe(EventType.NOTICE_PUBLISHED, RealtimeObserver(sessions, ConnectionManager()))
        hub.subscribe(EventType.NOTICE_PUBLISHED, CognitionObserver(PostgresObservationStore(sessions)))
        hub.subscribe(EventType.NOTICE_PUBLISHED, RuleDecisionObserver(PostgresRuleJobStore(sessions, command_writer_factory=lambda s: PostgresTransactionalCommandWriter(s))))
        acked = await transport.consume_once(group_name, "consumer-1", hub, count=10)
        assert acked == 1
        groups = await redis_client.xinfo_groups(stream_name)
        assert groups[0]["pending"] == 0
        await redis_client.delete(stream_name)
