"""Stage 3 unit tests for CampusWorld perception scan, 5A concurrent worker pool, and demo8_hybrid preset."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import httpx

from app.api.main import app
from app.simulation.command_processor import CommandProcessor, ProcessStatus
from app.cognition.decision_service import DecisionService
from app.experiments.service import ExperimentService
from app.cognition.rule_jobs import JobClaim, RuleJobWorker
from app.simulation.campus_world import CampusWorld
from app.simulation.commands import CommandEnvelope, ProposeActionCommand
from app.experiments.configuration import default_v3_config
from app.simulation.decisions import ActionProposal, ActionType, DecisionContext
from app.simulation.events import DomainEvent, EventType
from app.maps.maps import load_map_manifest
from app.simulation.run_states import RunStatus
from app.simulation.world import AgentRuntime, ExecutionContext, LocationRuntime
from app.simulation.repositories import RuntimeCommandCodec


def _make_hybrid_world() -> CampusWorld:
    cfg = default_v3_config("demo8_hybrid")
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
    world = CampusWorld("run-hybrid", RunStatus.RUNNING, 0, 0, 0, tuple(agents), cfg, agents, locations)
    world.set_execution_context(ExecutionContext("tick-0", "tick-0"))
    return world


def test_campus_world_perception_1000ms_bucket_cooldown_and_wall_isolation():
    world = _make_hybrid_world()

    # Sub-1000ms advance produces zero AgentObserved events
    assert world.advance_time(500)
    assert world.consume_clock_events() == ()

    # Crossing 1000ms bucket detects stationary pairs in library-hall (chen-yu <-> lin-xia)
    # and cafeteria-dining (li-mu <-> wang-yue), while sun-ke in library-study-room is wall-separated!
    assert world.advance_time(500)
    drafts = world.consume_clock_events()
    by_observer = {d.payload["agent_id"]: d.payload for d in drafts if d.type == EventType.AGENT_OBSERVED}
    assert "lin-xia" in by_observer["chen-yu"]["observed_agent_ids"]
    assert "chen-yu" in by_observer["lin-xia"]["observed_agent_ids"]
    assert "sun-ke" not in by_observer["chen-yu"]["observed_agent_ids"]
    assert "sun-ke" not in by_observer  # isolated in library-study-room
    assert "wang-yue" in by_observer["li-mu"]["observed_agent_ids"]
    assert "li-mu" in by_observer["wang-yue"]["observed_agent_ids"]

    # Within cooldown (45000ms), crossing another 1000ms bucket does NOT spam AgentObserved
    assert world.advance_time(5000)
    assert world.consume_clock_events() == ()

    # Adding a new public location_note in library-hall triggers AgentObserved for new note once only
    world.locations["library-desk-1"].append_note("chen-yu", "读书会改至静谧研习隔间", world.sim_time_ms)
    assert world.advance_time(1000)
    note_drafts = world.consume_clock_events()
    note_observers = {d.payload["agent_id"]: d.payload["observed_notes"] for d in note_drafts}
    assert "读书会改至静谧研习隔间" in note_observers["lin-xia"]
    assert world.advance_time(1000)
    assert world.consume_clock_events() == ()  # already seen!

    # Rule-mode v3 world never emits periodic AgentObserved
    rule_world = _make_hybrid_world()
    rule_world.config_snapshot["simulation_mode"] = "rule"
    assert rule_world.advance_time(2000)
    assert rule_world.consume_clock_events() == ()


async def test_command_processor_advance_time_commits_observed_events_and_outbox():
    world = _make_hybrid_world()
    events_log: list[DomainEvent] = []
    outbox_log: list[DomainEvent] = []

    class FakeUow:
        async def __aenter__(self):
            self.w = deepcopy(world)
            self.worlds = SimpleNamespace(load=self._load, save=self._save)
            self.events = SimpleNamespace(append_with_seq=self._append)
            self.outbox = SimpleNamespace(add=self._outbox)
            self.snapshots = None
            self._ev: list[DomainEvent] = []
            self._ob: list[DomainEvent] = []
            return self

        async def __aexit__(self, *_):
            pass

        async def _load(self, *_args, **_kwargs):
            return self.w

        async def _save(self, updated):
            self.w = updated

        async def _append(self, _, drafts):
            created = []
            for d in drafts:
                self.w.last_seq += 1
                created.append(DomainEvent(**d.model_dump(), event_id=f"evt-{uuid4().hex}", seq=self.w.last_seq))
            self._ev.extend(created)
            return tuple(created)

        async def _outbox(self, events):
            self._ob.extend(events)

        async def commit(self):
            nonlocal world
            world = self.w
            events_log.extend(self._ev)
            outbox_log.extend(self._ob)

    processor = CommandProcessor(FakeUow, RuntimeCommandCodec())
    assert await processor.advance_time("run-hybrid", 1000)
    assert len(events_log) >= 4
    assert all(e.type == EventType.AGENT_OBSERVED for e in events_log)
    assert len(outbox_log) == len(events_log)


async def test_concurrent_worker_pool_slow_task_never_blocks_free_slots():
    slow_started = asyncio.Event()
    release_slow = asyncio.Event()
    fast_completed = asyncio.Event()
    active_count = 0
    max_observed_concurrency = 0
    reclaim_called = 0
    completed_agents: list[str] = []

    pending_claims = [
        JobClaim(f"job-{i}", "run-1", f"agent-{i}", 0, f"tok-{i}", 1)
        for i in range(4)
    ]

    class FakeStore:
        async def wake_due(self):
            return 0

        async def claim(self):
            return pending_claims.pop(0) if pending_claims else None

        async def record_context(self, claim, context):
            return True

        async def complete(self, claim, context, proposal):
            completed_agents.append(claim.agent_id)
            if len([a for a in completed_agents if a != "agent-0"]) == 3:
                fast_completed.set()
            return True

        async def fail(self, claim, error_code):
            return True

    class FakeReader:
        async def load(self, run_id, agent_id, **_):
            return DecisionContext(
                run_id=run_id, agent_id=agent_id, run_epoch=0,
                agent_plan_version=0, visible_facts=(), model_allowed=True,
            )

    class ConcurrencyTrackingStrategy:
        async def decide(self, context: DecisionContext) -> ActionProposal:
            nonlocal active_count, max_observed_concurrency
            active_count += 1
            max_observed_concurrency = max(max_observed_concurrency, active_count)
            try:
                if context.agent_id == "agent-0":
                    slow_started.set()
                    await release_slow.wait()
                else:
                    await asyncio.sleep(0.01)
                return ActionProposal(
                    agent_id=context.agent_id, action=ActionType.WAIT, target=None,
                    source="rule", summary="ok",
                )
            finally:
                active_count -= 1

    async def reclaim():
        nonlocal reclaim_called
        reclaim_called += 1
        return 0

    worker = RuleJobWorker(
        FakeStore(),
        FakeReader(),
        DecisionService(preferred=ConcurrencyTrackingStrategy()),
        max_concurrency=3,
        reclaim_orphans=reclaim,
    )
    stop = asyncio.Event()
    runner = asyncio.create_task(worker.run(stop, poll_interval_seconds=0.02))
    try:
        await asyncio.wait_for(slow_started.wait(), timeout=2.0)
        # All 3 fast agents must finish while agent-0 is STILL blocked!
        await asyncio.wait_for(fast_completed.wait(), timeout=2.0)
        assert "agent-0" not in completed_agents
        assert len(completed_agents) == 3
        assert max_observed_concurrency <= 3
        assert max_observed_concurrency >= 2
        release_slow.set()
        for _ in range(50):
            if "agent-0" in completed_agents:
                break
            await asyncio.sleep(0.01)
        assert "agent-0" in completed_agents
    finally:
        stop.set()
        await asyncio.wait_for(runner, timeout=2.0)
    assert reclaim_called == 1


async def test_demo8_hybrid_preset_config_and_http_endpoint():
    cfg = default_v3_config("demo8_hybrid")
    assert cfg["schema_version"] == 3
    assert cfg["simulation_mode"] == "hybrid"
    assert len(cfg["agents"]) == 8
    core_count = sum(1 for a in cfg["agents"] if a["tier"] == "core")
    bg_count = sum(1 for a in cfg["agents"] if a["tier"] == "background")
    assert core_count == 6 and bg_count == 2
    assert any(a["initial_memories"] for a in cfg["agents"])

    from app.experiments.api import experiments as dep_experiments

    app.dependency_overrides[dep_experiments] = lambda: ExperimentService(SimpleNamespace())
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver",
        ) as client:
            resp = await client.get("/templates/campus-v3?preset=demo8_hybrid")
            assert resp.status_code == 200
            body = resp.json()
            assert body["template_id"] == "campus-v3"
            assert body["config"]["simulation_mode"] == "hybrid"
            assert len(body["config"]["agents"]) == 8
    finally:
        app.dependency_overrides.clear()


def test_model_actions_settle_past_due_schedules_and_advance_next_evaluation():
    # Case 1: Model deviates via MOVE / WAIT / JOIN_ACTIVITY after due time -> superseded, future preserved
    world = _make_hybrid_world()
    lin_cfg = next(a for a in world.config_snapshot["agents"] if a["agent_id"] == "lin-xia")
    lin_cfg["schedule"] = [
        {"schedule_id": "lin-due", "at_sim_time_ms": 15000, "target_location_id": "activity-table"},
        {"schedule_id": "lin-future", "at_sim_time_ms": 90000, "target_location_id": "dorm-lounge"},
    ]
    world.sim_time_ms = 16000
    lin = world.agents["lin-xia"]
    cmd_move = ProposeActionCommand(
        command_id="cmd-1",
        run_id=world.run_id,
        run_epoch=0,
        agent_plan_version=lin.plan_version,
        resource_revisions=(("library-carrel", 0),),
        proposal=ActionProposal(
            agent_id="lin-xia",
            action=ActionType.MOVE,
            target="library-carrel",
            source="model",
            summary="改道去静谧研习隔间",
        ),
        expires_at_sim_time_ms=60000,
        schedule_id=None,
    )
    world.propose_action(cmd_move)
    assert "lin-due" in lin.plan.get("superseded_schedule_ids", [])
    assert "lin-future" not in lin.plan.get("superseded_schedule_ids", [])
    assert lin.plan["next_evaluation_at_sim_time_ms"] == 90000

    # Case 2: Model chooses timed WAIT when already at the scheduled target -> completed_schedule_ids
    world2 = _make_hybrid_world()
    lin2 = world2.agents["lin-xia"]
    loc = world2.locations["activity-table"]
    lin2.location_id = "activity-table"
    lin2.position = {
        "x": loc.position["x"], "y": loc.position["y"],
        "tile_x": loc.tile[0], "tile_y": loc.tile[1], "arena_id": loc.arena_id,
    }
    world2.sim_time_ms = 20000
    cmd_wait = ProposeActionCommand(
        command_id="cmd-2",
        run_id=world2.run_id,
        run_epoch=0,
        agent_plan_version=lin2.plan_version,
        resource_revisions=(),
        proposal=ActionProposal(
            agent_id="lin-xia",
            action=ActionType.WAIT,
            target=None,
            source="model",
            summary="在活动室整理资料",
            duration_ms=20000,
        ),
        expires_at_sim_time_ms=80000,
        schedule_id=None,
    )
    world2.propose_action(cmd_wait)
    assert "lin-xia-1" in lin2.plan.get("completed_schedule_ids", [])
    assert lin2.plan["next_evaluation_at_sim_time_ms"] is None

    # Case 3: Model chooses JOIN_ACTIVITY after due time elsewhere -> superseded & next_evaluation_at_sim_time_ms=None
    world3 = _make_hybrid_world()
    lin3 = world3.agents["lin-xia"]
    carrel = world3.locations["library-carrel"]
    lin3.location_id = "library-carrel"
    lin3.position = {
        "x": carrel.position["x"], "y": carrel.position["y"],
        "tile_x": carrel.tile[0], "tile_y": carrel.tile[1], "arena_id": carrel.arena_id,
    }
    world3.sim_time_ms = 35000
    cmd_join = ProposeActionCommand(
        command_id="cmd-3",
        run_id=world3.run_id,
        run_epoch=0,
        agent_plan_version=lin3.plan_version,
        resource_revisions=(),
        proposal=ActionProposal(
            agent_id="lin-xia",
            action=ActionType.JOIN_ACTIVITY,
            target="reading-club",
            source="model",
            summary="参加静谧研习隔间读书会",
            duration_ms=30000,
        ),
        expires_at_sim_time_ms=95000,
        schedule_id=None,
    )
    world3.propose_action(cmd_join)
    assert "lin-xia-1" in lin3.plan.get("superseded_schedule_ids", [])
    assert lin3.plan["next_evaluation_at_sim_time_ms"] is None
