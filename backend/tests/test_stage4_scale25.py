"""Stage 4 (5B) offline unit tests: dirty tracking, broadcast guard, worker/LLM decoupling, town25 preset, metrics API."""
import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace

from alembic.config import Config
from alembic.script import ScriptDirectory
import httpx

from app.api.main import app
from app.cognition.decision_service import DecisionService
from app.experiments.service import ExperimentService
from app.cognition.rule_jobs import JobClaim, RuleJobWorker
from app.realtime.queries import (
    DecisionMetricsView, ModelCallMetricsView, RunBudgetView, RunMetricsView, StreamGroupMetricsView,
)
from app.cognition.llm_strategy import LLMDecisionStrategy
from app.config import Settings
from app.simulation.campus_world import CampusWorld
from app.simulation.commands import (
    CompleteActionCommand, PauseRunCommand, ProposeActionCommand, PublishNoticeCommand,
    StartRunCommand, StopRunCommand,
)
from app.experiments.configuration import default_v3_config
from app.simulation.decisions import ActionProposal, ActionType, DecisionContext, KnownLocation
from app.simulation.events import EventType
from app.maps.maps import load_map_manifest
from app.simulation.run_states import RunStatus
from app.simulation.world import AgentRuntime, ExecutionContext, LocationRuntime
from app.cognition.rule_context_store import _should_allow_model, is_broadcast_notice
from app.cognition.model_gateway import ModelRequest, ModelResponse


def _make_town25_world(status: RunStatus = RunStatus.RUNNING) -> CampusWorld:
    cfg = default_v3_config("town25")
    manifest = load_map_manifest(cfg["map_id"])
    spots = manifest.spot_map()
    locations = {
        item["location_id"]: LocationRuntime(
            location_id=item["location_id"],
            position={"x": spots[item["location_id"]].position.x, "y": spots[item["location_id"]].position.y},
            state={
                "position": {"x": spots[item["location_id"]].position.x, "y": spots[item["location_id"]].position.y},
                "tile": {"x": spots[item["location_id"]].tile.x, "y": spots[item["location_id"]].tile.y},
                "sector_id": spots[item["location_id"]].sector_id,
                "arena_id": spots[item["location_id"]].arena_id,
                "object_name": spots[item["location_id"]].object_name,
                "notes": [],
            },
        )
        for item in cfg["locations"]
    }
    agents = {
        item["agent_id"]: AgentRuntime(
            agent_id=item["agent_id"],
            location_id=item["initial_location_id"],
            position={
                "x": spots[item["initial_location_id"]].position.x,
                "y": spots[item["initial_location_id"]].position.y,
                "tile_x": spots[item["initial_location_id"]].tile.x,
                "tile_y": spots[item["initial_location_id"]].tile.y,
                "arena_id": spots[item["initial_location_id"]].arena_id,
            },
            plan={"completed_schedule_ids": []},
        )
        for item in cfg["agents"]
    }
    world = CampusWorld("run-town25", status, 0, 0, 0, tuple(agents), cfg, agents, locations)
    world.set_execution_context(ExecutionContext("cmd-init", "corr-init"))
    return world


def test_campus_world_dirty_tracking_marks_only_mutated_entities():
    world = _make_town25_world(RunStatus.READY)
    assert not world.dirty_agent_ids and not world.dirty_location_ids and not world.dirty_activity_ids

    # Lifecycle transitions mutate only Run fields -> zero dirty entities
    world.start_run(StartRunCommand(command_id="cmd-start", run_id=world.run_id))
    assert not world.dirty_agent_ids and not world.dirty_location_ids and not world.dirty_activity_ids

    # Sub-1000ms advance_time with 0 moving agents -> zero dirty entities
    assert world.advance_time(250)
    assert not world.dirty_agent_ids and not world.dirty_location_ids and not world.dirty_activity_ids

    # Timed WAIT with location_note marks only actor and actor's location
    chen = world.agents["chen-yu"]
    world.propose_action(ProposeActionCommand(
        command_id="cmd-wait",
        run_id=world.run_id,
        run_epoch=0,
        agent_plan_version=chen.plan_version,
        resource_revisions=(),
        proposal=ActionProposal(
            agent_id="chen-yu",
            action=ActionType.WAIT,
            target=None,
            source="model",
            summary="整理读书会提纲",
            duration_ms=10000,
            location_note="读书会改在静谧研习隔间",
        ),
        expires_at_sim_time_ms=60000,
    ))
    assert world.dirty_agent_ids == {"chen-yu"}
    assert world.dirty_location_ids == {"library-desk-1"}
    assert not world.dirty_activity_ids
    world.clear_dirty()

    # TALK marks both participants
    world.propose_action(ProposeActionCommand(
        command_id="cmd-talk",
        run_id=world.run_id,
        run_epoch=0,
        agent_plan_version=chen.plan_version,
        resource_revisions=(),
        proposal=ActionProposal(
            agent_id="chen-yu",
            action=ActionType.TALK,
            target="lin-xia",
            source="model",
            summary="告知改址",
            message="林夏，今天读书会改到静谧研习隔间了！",
            end_conversation=True,
        ),
        expires_at_sim_time_ms=60000,
    ))
    assert world.dirty_agent_ids == {"chen-yu", "lin-xia"}
    assert not world.dirty_location_ids
    world.clear_dirty()

    # MOVE + 250ms tick marks only the moving agent
    zhou = world.agents["zhou-ning"]
    world.propose_action(ProposeActionCommand(
        command_id="cmd-move",
        run_id=world.run_id,
        run_epoch=0,
        agent_plan_version=zhou.plan_version,
        resource_revisions=(("seminar-table", 0),),
        proposal=ActionProposal(
            agent_id="zhou-ning",
            action=ActionType.MOVE,
            target="seminar-table",
            source="model",
            summary="去研讨室",
        ),
        expires_at_sim_time_ms=60000,
    ))
    assert world.dirty_agent_ids == {"zhou-ning"}
    world.clear_dirty()

    assert world.advance_time(250)
    assert world.dirty_agent_ids == {"zhou-ning"}
    world.clear_dirty()

    # JOIN_ACTIVITY marks actor + activity
    sun = world.agents["sun-ke"]
    world.propose_action(ProposeActionCommand(
        command_id="cmd-join",
        run_id=world.run_id,
        run_epoch=0,
        agent_plan_version=sun.plan_version,
        resource_revisions=(),
        proposal=ActionProposal(
            agent_id="sun-ke",
            action=ActionType.JOIN_ACTIVITY,
            target="reading-club",
            source="model",
            summary="参与读书会",
            duration_ms=20000,
        ),
        expires_at_sim_time_ms=60000,
    ))
    assert world.dirty_agent_ids == {"sun-ke"}
    assert world.dirty_activity_ids == {"reading-club"}
    world.clear_dirty()

    # CompleteAction on TALK marks speaker + partner (unlocks conversation)
    assert world.advance_time(4000)
    world.clear_dirty()
    world.complete_action(CompleteActionCommand(
        command_id="cmd-comp",
        run_id=world.run_id,
        action_id=chen.action_id,
        agent_id="chen-yu",
        run_epoch=0,
        agent_plan_version=chen.plan_version,
        due_sim_time_ms=chen.action_ends_at_ms,
    ))
    assert {"chen-yu", "lin-xia"}.issubset(world.dirty_agent_ids)
    world.clear_dirty()

    # PauseRun mutates only Run status -> zero dirty entities
    world.pause_run(PauseRunCommand(command_id="cmd-pause", run_id=world.run_id))
    assert not world.dirty_agent_ids

    # StopRun marks only agents whose active actions/conversations were interrupted
    world.stop_run(StopRunCommand(command_id="cmd-stop", run_id=world.run_id))
    assert {"zhou-ning", "sun-ke"}.issubset(world.dirty_agent_ids)
    assert "he-ran" not in world.dirty_agent_ids


def test_broadcast_vs_targeted_notice_contract_and_background_guard():
    world = _make_town25_world(RunStatus.RUNNING)
    all_ids = world.agent_ids
    assert len(all_ids) == 25

    (broadcast_evt,) = world.publish_notice(PublishNoticeCommand(
        command_id="cmd-bcast",
        run_id=world.run_id,
        content="校园广播：今天下午 3 点图书馆有读书会",
    ))
    assert broadcast_evt.type is EventType.NOTICE_PUBLISHED
    assert broadcast_evt.payload["is_broadcast"] is True
    assert len(broadcast_evt.payload["recipient_agent_ids"]) == 25
    # Verify both FrozenJsonObject (Mapping) and plain dict payloads work identically
    assert is_broadcast_notice(broadcast_evt.payload, all_ids) is True
    assert is_broadcast_notice(broadcast_evt.payload.to_dict(), all_ids) is True

    # Broadcast allows core, blocks background
    assert _should_allow_model(
        llm_enabled=True, schema_version=3, simulation_mode="hybrid",
        agent_tier="core", agent_id="chen-yu",
        trigger_event_type="NoticePublished", trigger_payload=broadcast_evt.payload.to_dict(),
        all_agent_ids=all_ids,
    ) is True
    assert _should_allow_model(
        llm_enabled=True, schema_version=3, simulation_mode="hybrid",
        agent_tier="background", agent_id="zhao-hang",
        trigger_event_type="NoticePublished", trigger_payload=broadcast_evt.payload.to_dict(),
        all_agent_ids=all_ids,
    ) is False

    # Legacy broadcast event (missing is_broadcast, full roster expanded) also blocks background
    legacy_broadcast = {"content": "旧广播", "recipient_agent_ids": list(all_ids)}
    assert is_broadcast_notice(legacy_broadcast, all_ids) is True
    assert _should_allow_model(
        llm_enabled=True, schema_version=3, simulation_mode="hybrid",
        agent_tier="background", agent_id="zhao-hang",
        trigger_event_type="NoticePublished", trigger_payload=legacy_broadcast,
        all_agent_ids=all_ids,
    ) is False

    # Targeted notice to specific background agent sets is_broadcast=False and escalates to LLM
    (targeted_evt,) = world.publish_notice(PublishNoticeCommand(
        command_id="cmd-target",
        run_id=world.run_id,
        content="请赵航前往研讨室协助调试投影仪",
        recipient_agent_ids=("zhao-hang",),
    ))
    assert targeted_evt.payload["is_broadcast"] is False
    assert targeted_evt.payload["recipient_agent_ids"] == ("zhao-hang",)
    assert is_broadcast_notice(targeted_evt.payload.to_dict(), all_ids) is False
    assert _should_allow_model(
        llm_enabled=True, schema_version=3, simulation_mode="hybrid",
        agent_tier="background", agent_id="zhao-hang",
        trigger_event_type="NoticePublished", trigger_payload=targeted_evt.payload.to_dict(),
        all_agent_ids=all_ids,
    ) is True
    # Other background agents not targeted remain blocked
    assert _should_allow_model(
        llm_enabled=True, schema_version=3, simulation_mode="hybrid",
        agent_tier="background", agent_id="xu-an",
        trigger_event_type="NoticePublished", trigger_payload=targeted_evt.payload.to_dict(),
        all_agent_ids=all_ids,
    ) is False


async def test_decoupled_worker_and_llm_semaphore_prevents_background_starvation():
    llm_active = 0
    llm_peak = 0
    two_llm_busy = asyncio.Event()
    release_llm = asyncio.Event()
    bg_all_done = asyncio.Event()
    completed: list[str] = []

    claims = [
        JobClaim("job-c1", "run-1", "core-1", 0, "t-c1", 1),
        JobClaim("job-c2", "run-1", "core-2", 0, "t-c2", 1),
        JobClaim("job-c3", "run-1", "core-3", 0, "t-c3", 1),
        *[JobClaim(f"job-bg{i}", "run-1", f"bg-{i}", 0, f"t-bg{i}", 1) for i in range(5)],
    ]

    class Store:
        async def wake_due(self):
            return 0

        async def claim(self):
            return claims.pop(0) if claims else None

        async def record_context(self, claim, context):
            return True

        async def complete(self, claim, context, proposal):
            completed.append(claim.agent_id)
            if len([aid for aid in completed if aid.startswith("bg-")]) == 5:
                bg_all_done.set()
            return True

        async def fail(self, claim, error_code):
            return True

    class Reader:
        async def load(self, run_id, agent_id, **_):
            is_core = agent_id.startswith("core-")
            return DecisionContext(
                run_id=run_id,
                agent_id=agent_id,
                run_epoch=0,
                agent_plan_version=0,
                visible_facts=(),
                model_allowed=is_core,
                simulation_mode="hybrid",
                agent_tier="core" if is_core else "background",
                known_locations=(
                    KnownLocation(location_id="library-desk-1", name="书桌", position={"x": 880, "y": 272}, is_open=True),
                ),
            )

    class SlowGateway:
        async def generate(self, request: ModelRequest) -> ModelResponse:
            nonlocal llm_active, llm_peak
            llm_active += 1
            llm_peak = max(llm_peak, llm_active)
            try:
                if llm_active >= 2:
                    two_llm_busy.set()
                await release_llm.wait()
                return ModelResponse(
                    text='{"action":"WAIT","target":null,"summary":"稍作休息","duration_ms":20000}',
                    input_tokens=100,
                    output_tokens=30,
                    model_name="stub",
                    latency_ms=50,
                )
            finally:
                llm_active -= 1

    # LLM semaphore capped at 2, while worker in-flight slots = 8 -> background rule jobs must never starve!
    decisions = DecisionService(
        preferred=LLMDecisionStrategy(gateway=SlowGateway()),
        llm_max_concurrency=2,
        max_retries=0,
    )
    worker = RuleJobWorker(Store(), Reader(), decisions, max_concurrency=8)

    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(stop, poll_interval_seconds=0.01))
    try:
        await asyncio.wait_for(two_llm_busy.wait(), timeout=2.0)
        # All 5 background rule jobs MUST complete while the 2 slow LLM slots are saturated!
        await asyncio.wait_for(bg_all_done.wait(), timeout=2.0)
        assert llm_peak == 2
        assert not any(aid.startswith("core-") for aid in completed)
        release_llm.set()
        for _ in range(100):
            if len(completed) == 8:
                break
            await asyncio.sleep(0.01)
        assert len(completed) == 8
        assert llm_peak <= 2
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=2.0)


async def test_town25_preset_completeness_settings_and_http_endpoint(monkeypatch):
    for key in (
        "LLM_MAX_CONCURRENCY", "DECISION_WORKER_CONCURRENCY", "DB_POOL_SIZE",
        "SCHEDULER_COMMAND_BATCH_SIZE", "OUTBOX_BATCH_SIZE", "STREAM_CONSUME_BATCH_SIZE",
    ):
        monkeypatch.delenv(key, raising=False)
    settings = Settings(_env_file=None)
    assert settings.llm_max_concurrency == 8
    assert settings.effective_worker_concurrency == 16
    assert settings.db_pool_size == 10
    assert settings.scheduler_command_batch_size == 64
    assert settings.outbox_batch_size == 100
    assert settings.stream_consume_batch_size == 100

    cfg = default_v3_config("town25")
    manifest = load_map_manifest("campus-grid-v1")
    all_spot_ids = {spot.location_id for spot in manifest.spots}
    assert len(all_spot_ids) == 26
    assert cfg["schema_version"] == 3
    assert cfg["simulation_mode"] == "hybrid"
    assert cfg["budget"]["max_model_requests"] == 1200
    assert len(cfg["agents"]) == 25
    assert len(cfg["activities"]) == 4

    core_agents = [a for a in cfg["agents"] if a["tier"] == "core"]
    bg_agents = [a for a in cfg["agents"] if a["tier"] == "background"]
    assert len(core_agents) == 8 and len(bg_agents) == 17

    # Every agent has a unique student-1..student-25 sprite
    sprite_keys = {a["sprite_key"] for a in cfg["agents"]}
    assert sprite_keys == {f"student-{i}" for i in range(1, 26)}

    # Combined initial locations + schedules visit all 26/26 map spots, and background hops span 0..900s
    covered_spots = {a["initial_location_id"] for a in cfg["agents"]}
    for a in cfg["agents"]:
        for item in a["schedule"]:
            covered_spots.add(item["target_location_id"])
    assert covered_spots == all_spot_ids

    for bg in bg_agents:
        assert len(bg["schedule"]) >= 8
        assert bg["schedule"][-1]["at_sim_time_ms"] >= 800000

    from app.experiments.api import experiments as dep_experiments

    app.dependency_overrides[dep_experiments] = lambda: ExperimentService(SimpleNamespace())
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver",
        ) as client:
            resp = await client.get("/templates/campus-v3?preset=town25")
            assert resp.status_code == 200
            body = resp.json()
            assert body["template_id"] == "campus-v3"
            assert len(body["config"]["agents"]) == 25
    finally:
        app.dependency_overrides.clear()


async def test_metrics_http_endpoint_contract_and_zero_migrations_domain_purity():
    # 1. Alembic head is 0006_memory_vectors (pgvector semantic pre-filter migration)
    backend_dir = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    assert ScriptDirectory.from_config(cfg).get_heads() == ["0006_memory_vectors"]

    # 2. Domain layer AST purity audit
    forbidden = ("fastapi", "sqlalchemy", "redis", "asyncpg", "openai", "anthropic", "app.platform")
    adapter_files = {"repositories.py", "runs_store.py", "scheduler_store.py", "api.py", "projection.py", "archive_store.py", "snapshots_store.py"}
    sim_dir = backend_dir / "app" / "simulation"
    for py_file in sim_dir.glob("*.py"):
        if py_file.name in adapter_files:
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(forbidden), f"{py_file.name} imports {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(forbidden), f"{py_file.name} imports from {node.module}"

    # 3. GET /runs/{run_id}/metrics HTTP contract
    from app.realtime.workbench_api import queries as dep_queries

    sample = RunMetricsView(
        run_id="run-25",
        status=RunStatus.RUNNING,
        sim_time_ms=120000,
        last_seq=480,
        simulation_mode="hybrid",
        agent_count=25,
        core_agent_count=8,
        background_agent_count=17,
        moving_agents=6,
        active_conversations=2,
        budget=RunBudgetView(used=42, reserved=1, max=1200),
        model_calls=ModelCallMetricsView(
            total=43, succeeded=41, failed=1, timed_out=0, cancelled=0, running=1,
            invalid_output=1, avg_latency_ms=1120.5, p95_latency_ms=2350.0,
            total_input_tokens=45000, total_output_tokens=6200,
        ),
        decisions=DecisionMetricsView(
            model_decisions=38, rule_decisions=120, rule_fallbacks=2,
            pending_jobs=0, running_jobs=1, completed_jobs=158, failed_jobs=0,
            cancelled_jobs=3, rejected_proposals=4,
        ),
        outbox_unpublished=0,
        streams=(
            StreamGroupMetricsView(name="cognition", consumers=1, pending=0, lag=0),
            StreamGroupMetricsView(name="display", consumers=1, pending=0, lag=0),
        ),
        redis_available=True,
    )

    class FakeQueries:
        async def metrics(self, run_id: str) -> RunMetricsView:
            assert run_id == "run-25"
            return sample

    app.dependency_overrides[dep_queries] = lambda: FakeQueries()
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver",
        ) as client:
            resp = await client.get("/runs/run-25/metrics")
            assert resp.status_code == 200
            data = resp.json()
            assert data["agent_count"] == 25
            assert data["budget"] == {"used": 42, "reserved": 1, "max": 1200}
            assert data["decisions"]["rule_fallbacks"] == 2
            assert data["model_calls"]["invalid_output"] == 1
            assert data["outbox_unpublished"] == 0
            assert len(data["streams"]) == 2
    finally:
        app.dependency_overrides.clear()


async def test_outbox_dispatcher_drain_preserves_order_and_clears_single_run_burst():
    from datetime import datetime, timezone
    from app.platform.outbox_dispatcher import OutboxDispatcher
    from app.simulation.events import DomainEvent
    from app.platform.dispatch_port import DispatchItem

    now = datetime.now(timezone.utc)
    events = [
        DomainEvent(
            event_id=f"evt-{i}",
            run_id="run-25",
            seq=i,
            type=EventType.AGENT_ARRIVED,
            sim_time_ms=i * 1000,
            occurred_at=now,
            correlation_id=f"corr-{i}",
            causation_id=f"cause-{i}",
            payload={"agent_id": "chen-yu"},
        )
        for i in range(1, 9)
    ]

    class OrderedSinglePerRunQueue:
        """Mimics PostgresDispatchQueue: claims at most 1 unpublished head event per run per claim()."""

        def __init__(self) -> None:
            self.pending = list(events)
            self.retries: list[tuple[str, float]] = []
            self.claim_calls = 0

        async def claim(self, limit: int) -> tuple[DispatchItem, ...]:
            self.claim_calls += 1
            if not self.pending or limit <= 0:
                return ()
            head = self.pending[0]
            return (DispatchItem(f"out-{head.seq}", 1, head),)

        async def sent(self, key: str) -> None:
            assert self.pending and f"out-{self.pending[0].seq}" == key
            self.pending.pop(0)

        async def retry(self, key: str, seconds: float) -> None:
            self.retries.append((key, seconds))

    class FlakyOnFivePublisher:
        def __init__(self) -> None:
            self.published_seqs: list[int] = []
            self.fail_seq = 5

        async def publish(self, event: DomainEvent) -> None:
            if event.seq == self.fail_seq:
                self.fail_seq = -1
                raise ConnectionError("redis hiccup on seq=5")
            self.published_seqs.append(event.seq)

    queue = OrderedSinglePerRunQueue()
    publisher = FlakyOnFivePublisher()
    dispatcher = OutboxDispatcher(queue, publisher)

    # First drain publishes seq 1..4 in one tick, then stops immediately when seq 5 fails
    assert await dispatcher.drain(max_events=100) == 4
    assert publisher.published_seqs == [1, 2, 3, 4]
    assert queue.retries == [("out-5", 1)]
    assert [e.seq for e in queue.pending] == [5, 6, 7, 8]

    # Next tick drains remaining seq 5..8 in strict order within a single drain() call
    assert await dispatcher.drain(max_events=100) == 4
    assert publisher.published_seqs == [1, 2, 3, 4, 5, 6, 7, 8]
    assert queue.pending == []


def test_decision_worker_concurrency_accepts_blank_env_and_explicit_integer(monkeypatch):
    monkeypatch.setenv("LLM_MAX_CONCURRENCY", "10")
    monkeypatch.setenv("DECISION_WORKER_CONCURRENCY", "")
    settings_empty = Settings(_env_file=None)
    assert settings_empty.decision_worker_concurrency is None
    assert settings_empty.effective_worker_concurrency == 20

    monkeypatch.setenv("DECISION_WORKER_CONCURRENCY", "   ")
    settings_blank = Settings(_env_file=None)
    assert settings_blank.decision_worker_concurrency is None
    assert settings_blank.effective_worker_concurrency == 20

    monkeypatch.setenv("DECISION_WORKER_CONCURRENCY", "24")
    settings_explicit = Settings(_env_file=None)
    assert settings_explicit.decision_worker_concurrency == 24
    assert settings_explicit.effective_worker_concurrency == 24


def test_soak_broadcast_filter_excludes_talk_addressed_bg_and_catches_unprovoked():
    import importlib.util
    import pytest

    script_path = Path(__file__).resolve().parents[2] / "scripts" / "soak_test_25.py"
    if not script_path.exists():
        pytest.skip("scripts/soak_test_25.py is outside backend container context")

    spec = importlib.util.spec_from_file_location("soak_test_25_mod", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    bg_ids = {"bg-xuan", "bg-zhaohang", "bg-yeqing"}

    # Case 1: bg-xuan was legitimately addressed by MessageDelivered(to_agent_id="bg-xuan") before broadcast,
    # even >30 events earlier (seq=240 vs broadcast=305), and replies via model at seq=316 -> excluded (0 unprovoked).
    events_healthy = [
        {"seq": 240, "type": "MessageDelivered", "payload": {"from_agent_id": "core-1", "to_agent_id": "bg-xuan"}},
        {"seq": 306, "type": "NoticePublished", "payload": {"is_broadcast": True}},
        {"seq": 310, "type": "DecisionRecorded", "payload": {"agent_id": "core-1", "source": "model"}},
        {"seq": 316, "type": "DecisionRecorded", "payload": {"agent_id": "bg-xuan", "source": "model"}},
        {"seq": 318, "type": "DecisionRecorded", "payload": {"agent_id": "bg-yeqing", "source": "rule"}},
    ]
    unprovoked, excluded = mod.count_unprovoked_broadcast_bg_model_decisions(
        events_healthy,
        broadcast_sent_seq=305,
        bg_agent_ids=bg_ids,
    )
    assert unprovoked == 0
    assert excluded == {"bg-xuan"}
    assert mod.BROADCAST_LOOKBACK_EVENTS >= 100

    # Case 2: bg-zhaohang triggers a model decision after broadcast WITHOUT prior MessageDelivered
    # (or only receives a MessageDelivered AFTER seq=312) -> MUST be caught (> 0).
    events_avalanche = [
        *events_healthy,
        {"seq": 312, "type": "DecisionRecorded", "payload": {"agent_id": "bg-zhaohang", "source": "model"}},
        {"seq": 325, "type": "MessageDelivered", "payload": {"from_agent_id": "core-1", "to_agent_id": "bg-zhaohang"}},
    ]
    unprovoked_bad, excluded_bad = mod.count_unprovoked_broadcast_bg_model_decisions(
        events_avalanche,
        broadcast_sent_seq=305,
        bg_agent_ids=bg_ids,
    )
    assert unprovoked_bad == 1
    assert excluded_bad == {"bg-xuan"}
