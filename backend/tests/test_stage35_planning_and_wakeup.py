"""Stage 3.5 offline unit tests: dynamic schedule planning, mid-action wakeup, and equal conversation-end wakeup."""
import ast
import json
from pathlib import Path
from types import SimpleNamespace

from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest

from app.cognition.decision_service import DecisionService
from app.cognition.llm_strategy import LLMDecisionStrategy
from app.cognition.prompts import (
    PLAN_PROMPT_VERSION, PROMPT_VERSION, build_decision_prompts, build_plan_prompts,
    parse_llm_decision, parse_llm_plan,
)
from app.simulation.campus_world import (
    CONVERSATION_REPLY_GRACE_MS, CampusWorld, MAX_DYNAMIC_SCHEDULE_ITEMS,
    MAX_SCHEDULE_HORIZON_MS, MIN_SCHEDULE_LEAD_MS, apply_schedule_updates_to_items,
)
from app.simulation.commands import CommandKind, CompleteActionCommand, ProposeActionCommand
from app.experiments.configuration import default_v3_config
from app.simulation.decisions import (
    ActionProposal, ActionType, ActiveConversationView, DecisionContext,
    KnownActivityView, KnownLocation, MemoryRefView, NearbyAgentView,
    OngoingStationaryAction, RuleScheduleItem, ScheduleUpdate,
)
from app.simulation.events import EventType
from app.maps.maps import load_map_manifest
from app.simulation.run_states import RunStatus
from app.simulation.world import AgentRuntime, ExecutionContext, LocationRuntime
from app.kernel.models import COMMAND_TYPES, EVENT_TYPES
from app.cognition.rule_context_store import _build_trigger_summary
from app.realtime.workbench_store import _pending_schedule_views, agent_view
from app.cognition.model_provider import FakeModelGateway
from app.cognition.model_gateway import ModelResponse, ModelTimeout


def _make_hybrid_world(*, mode: str = "hybrid") -> CampusWorld:
    cfg = default_v3_config("demo8_hybrid")
    cfg["simulation_mode"] = mode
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
    world = CampusWorld("run-s35", RunStatus.RUNNING, 0, 0, 0, tuple(agents), cfg, agents, locations)
    world.set_execution_context(ExecutionContext("cmd-init", "corr-init"))
    return world


def _propose(
    world: CampusWorld,
    agent_id: str,
    action: str,
    target: str | None = None,
    *,
    source: str = "model",
    command_id: str = "cmd-1",
    schedule_id: str | None = None,
    **extra,
) -> ProposeActionCommand:
    agent = world.agents[agent_id]
    revisions = ((target, world.locations[target].resource_version),) if (action == "MOVE" and target in world.locations) else ()
    return ProposeActionCommand(
        command_id=command_id,
        run_id=world.run_id,
        run_epoch=world.run_epoch,
        agent_plan_version=agent.plan_version,
        resource_revisions=revisions,
        expires_at_sim_time_ms=world.sim_time_ms + 60000,
        schedule_id=schedule_id,
        proposal=ActionProposal(
            agent_id=agent_id,
            action=ActionType(action),
            target=target,
            source=source,
            summary=extra.pop("summary", f"{action} {target or ''}".strip()),
            **extra,
        ),
    )


def _complete(world: CampusWorld, agent_id: str, *, command_id: str = "cmd-comp") -> CompleteActionCommand:
    agent = world.agents[agent_id]
    assert agent.action_id is not None and agent.action_ends_at_ms is not None
    return CompleteActionCommand(
        command_id=command_id,
        run_id=world.run_id,
        action_id=agent.action_id,
        agent_id=agent_id,
        run_epoch=world.run_epoch,
        agent_plan_version=agent.plan_version,
        due_sim_time_ms=agent.action_ends_at_ms,
    )


def _sample_context(**overrides) -> DecisionContext:
    base = dict(
        run_id="run-s35",
        agent_id="zhou-ning",
        agent_name="周宁",
        biography="学生活动中心干事",
        interests=("社团统筹", "阅读"),
        goals=("整理活动室物资并关注读书会动态",),
        relationships={"chen-yu": "读书会搭档"},
        run_epoch=0,
        agent_plan_version=1,
        visible_facts=(),
        model_allowed=True,
        sim_time_ms=10000,
        context_event_seq=5,
        location_id="activity-table",
        location_name="活动室社团圆桌",
        arena_id="activity-room",
        arena_name="学生活动室",
        tile=(51, 10),
        schedule=(),
        known_locations=(
            KnownLocation(location_id="activity-table", name="活动室社团圆桌", position={"x": 1648, "y": 336}, is_open=True, arena_id="activity-room"),
            KnownLocation(location_id="library-carrel", name="静谧研习隔间", position={"x": 1200, "y": 272}, is_open=True, arena_id="library-study-room"),
            KnownLocation(location_id="cafeteria-table-1", name="食堂西区餐桌", position={"x": 600, "y": 900}, is_open=True, arena_id="cafeteria-dining"),
            KnownLocation(location_id="plaza-fountain", name="中心广场喷泉长椅", position={"x": 900, "y": 600}, is_open=True, arena_id="central-plaza"),
            KnownLocation(location_id="closed-lab", name="关闭实验室", position={"x": 100, "y": 100}, is_open=False, arena_id="closed"),
        ),
        nearby_agents=(
            NearbyAgentView(agent_id="chen-yu", name="陈宇", status="idle", distance_tiles=3.0),
        ),
        known_activities=(
            KnownActivityView(
                activity_id="reading-club", name="社团读书会",
                location_id="library-carrel", location_name="静谧研习隔间",
                arena_id="library-study-room", starts_at_ms=30000, ends_at_ms=180000,
            ),
        ),
        retrieved_memories=(
            MemoryRefView(memory_id="mem-1", sim_time_ms=0, content="物业说活动室稍后检修电路", importance=7, is_new=True),
        ),
        simulation_mode="hybrid",
        agent_tier="core",
    )
    base.update(overrides)
    return DecisionContext(**base)


def test_apply_schedule_updates_bounds_cap_and_immutability():
    original = [
        {"schedule_id": "s-1", "at_sim_time_ms": 40000, "target_location_id": "library-carrel", "description": "看书", "priority": "normal", "source": "initial"},
    ]
    open_ids = {"library-carrel", "cafeteria-table-1", "plaza-fountain"}

    updates = [
        # Clamp too-close & too-far times
        ScheduleUpdate(op="add", schedule_id="dyn-a", at_sim_time_ms=10500, target_location_id="plaza-fountain", description="拍照" * 50, priority="high", source="plan"),
        ScheduleUpdate(op="add", schedule_id="dyn-b", at_sim_time_ms=9_999_999, target_location_id="cafeteria-table-1", description="吃饭", priority="low", source="plan"),
        # Closed/unknown location silently dropped
        ScheduleUpdate(op="add", schedule_id="dyn-bad", at_sim_time_ms=50000, target_location_id="closed-lab", description="非法", priority="high"),
        # Update existing item
        ScheduleUpdate(op="update", schedule_id="s-1", at_sim_time_ms=80000, priority="high", description="参加读书会"),
    ]
    merged = apply_schedule_updates_to_items(original, updates, sim_time_ms=10000, open_location_ids=open_ids)
    assert original[0]["priority"] == "normal"  # input untouched
    by_id = {item["schedule_id"]: item for item in merged}
    assert set(by_id) == {"dyn-a", "s-1", "dyn-b"}
    assert by_id["dyn-a"]["at_sim_time_ms"] == 10000 + MIN_SCHEDULE_LEAD_MS
    assert len(by_id["dyn-a"]["description"]) == 80
    assert by_id["dyn-b"]["at_sim_time_ms"] == 10000 + MAX_SCHEDULE_HORIZON_MS
    assert by_id["s-1"]["priority"] == "high" and by_id["s-1"]["source"] == "adjusted"

    # Cap at MAX_DYNAMIC_SCHEDULE_ITEMS (8), keeping higher priority items first
    many_adds = [
        ScheduleUpdate(
            op="add",
            schedule_id=f"dyn-extra-{i}",
            at_sim_time_ms=30000 + i * 10000,
            target_location_id="plaza-fountain",
            priority="low" if i < 6 else "high",
            source="plan",
        )
        for i in range(12)
    ]
    capped = apply_schedule_updates_to_items([], many_adds, sim_time_ms=10000, open_location_ids=open_ids)
    assert len(capped) == MAX_DYNAMIC_SCHEDULE_ITEMS
    high_ids = {item["schedule_id"] for item in capped if item["priority"] == "high"}
    assert len(high_ids) == 6  # all 6 high-priority items retained


def test_campus_world_dynamic_schedule_isolation_talk_preservation_and_stationary_replace():
    world = _make_hybrid_world(mode="hybrid")

    # 1. Pure validate() with schedule_updates does NOT mutate agent.plan
    bad_cmd = _propose(
        world, "zhou-ning", "MOVE", "nonexistent-spot",
        schedule_updates=(
            ScheduleUpdate(op="add", schedule_id="dyn-1", at_sim_time_ms=45000, target_location_id="library-carrel", description="去研习隔间", priority="high", source="plan"),
        ),
    )
    assert not world.validate(bad_cmd).allowed
    assert "dynamic_schedule" not in world.agents["zhou-ning"].plan

    # 2. Core hybrid agent applies schedule_updates atomically via WAIT and updates next_evaluation
    wait_cmd = _propose(
        world, "zhou-ning", "WAIT", None,
        command_id="cmd-w1",
        activity_description="整理讲义",
        duration_ms=40000,
        schedule_updates=(
            ScheduleUpdate(op="add", schedule_id="dyn-1", at_sim_time_ms=30000, target_location_id="library-carrel", description="去研习隔间", priority="high", source="plan"),
            ScheduleUpdate(op="add", schedule_id="dyn-2", at_sim_time_ms=90000, target_location_id="plaza-fountain", description="去广场透透气", priority="low", source="plan"),
        ),
    )
    wait_events = wait_cmd.execute(world)
    assert wait_events[-1].type == EventType.ACTION_STARTED
    zhou = world.agents["zhou-ning"]
    assert [i["schedule_id"] for i in zhou.plan["dynamic_schedule"]] == ["dyn-1", "dyn-2"]
    assert zhou.plan["next_evaluation_at_sim_time_ms"] == 30000

    # 3. At t=30000ms (while WAIT 0..40000ms is STILL ongoing!), model chooses to continue WAIT (no actor_busy!),
    #    which interrupts old WAIT, starts new WAIT, settles past-due dyn-1, and advances next_evaluation to 90000!
    world.advance_time(30000)
    cont_wait = _propose(
        world, "zhou-ning", "WAIT", None,
        command_id="cmd-w2",
        activity_description="继续整理最后一批讲义",
        duration_ms=15000,
    )
    cont_events = cont_wait.execute(world)
    assert [e.type for e in cont_events] == [
        EventType.DECISION_RECORDED, EventType.ACTION_INTERRUPTED, EventType.ACTION_STARTED,
    ]
    assert cont_events[1].payload["reason"] == "action_replaced"
    assert "dyn-1" in zhou.plan["superseded_schedule_ids"]
    assert [i["schedule_id"] for i in zhou.plan["dynamic_schedule"]] == ["dyn-2"]
    assert zhou.plan["next_evaluation_at_sim_time_ms"] == 90000

    # 4. TALK must NEVER auto-supersede a due schedule mid-conversation!
    world_talk = _make_hybrid_world(mode="hybrid")
    # lin-xia has initial schedule lin-xia-1 at t=15000 -> activity-table; advance to t=20000
    world_talk.advance_time(20000)
    _propose(
        world_talk, "lin-xia", "TALK", "chen-yu",
        command_id="cmd-t1", message="陈宇你刚说读书会改哪里了？",
        schedule_updates=(
            ScheduleUpdate(op="add", schedule_id="dyn-later", at_sim_time_ms=80000, target_location_id="library-carrel", description="参加读书会", priority="high"),
        ),
    ).execute(world_talk)
    lin = world_talk.agents["lin-xia"]
    assert "lin-xia-1" not in lin.plan.get("superseded_schedule_ids", [])
    assert any(item["schedule_id"] == "lin-xia-1" for item in lin.plan["dynamic_schedule"])
    assert any(item["schedule_id"] == "dyn-later" for item in lin.plan["dynamic_schedule"])

    # 5. Background agent and rule-mode world ignore schedule_updates (never create dynamic_schedule)
    world_bg = _make_hybrid_world(mode="hybrid")
    _propose(
        world_bg, "zhao-hang", "WAIT", None,
        command_id="cmd-bg",
        duration_ms=10000,
        schedule_updates=(
            ScheduleUpdate(op="add", schedule_id="dyn-bg", at_sim_time_ms=50000, target_location_id="plaza-fountain"),
        ),
    ).execute(world_bg)
    assert "dynamic_schedule" not in world_bg.agents["zhao-hang"].plan

    world_rule = _make_hybrid_world(mode="rule")
    _propose(
        world_rule, "zhou-ning", "WAIT", None,
        source="rule",
        command_id="cmd-rule",
        schedule_updates=(
            ScheduleUpdate(op="add", schedule_id="dyn-r", at_sim_time_ms=50000, target_location_id="plaza-fountain"),
        ),
    ).execute(world_rule)
    assert "dynamic_schedule" not in world_rule.agents["zhou-ning"].plan


def test_campus_world_all_three_conversation_end_paths_and_cooldown_refresh():
    # Path 1: end_conversation=True -> single ActionCompleted with partner_agent_id + bidirectional cooldown refresh
    world = _make_hybrid_world(mode="hybrid")
    cooldown_ms = world.config_snapshot["perception"]["encounter_cooldown_ms"]
    t1 = _propose(world, "chen-yu", "TALK", "lin-xia", command_id="p1-t1", message="读书会改隔间啦", end_conversation=True).execute(world)
    conv_id = t1[-1].payload["conversation_id"]
    world.advance_time(4000)
    comp = _complete(world, "chen-yu", command_id="p1-comp").execute(world)
    assert len(comp) == 1
    assert comp[0].type == EventType.ACTION_COMPLETED
    assert comp[0].payload["conversation_ended"] is True
    assert comp[0].payload["partner_agent_id"] == "lin-xia"
    assert comp[0].payload["end_reason"] == "completed"
    assert comp[0].payload["conversation_id"] == conv_id
    assert world.agents["chen-yu"].state["encounter_cooldowns"]["lin-xia"] >= 4000 + cooldown_ms
    assert world.agents["lin-xia"].state["encounter_cooldowns"]["chen-yu"] >= 4000 + cooldown_ms

    # Path 2: responder MOVE in inter-turn gap -> ActionInterrupted(conversation_partner_left) BEFORE ActionStarted + cooldown
    world2 = _make_hybrid_world(mode="hybrid")
    t2 = _propose(world2, "chen-yu", "TALK", "lin-xia", command_id="p2-t1", message="你在吗？", end_conversation=False).execute(world2)
    conv2 = t2[-1].payload["conversation_id"]
    world2.advance_time(4000)
    _complete(world2, "chen-yu", command_id="p2-c1").execute(world2)
    move_evts = _propose(world2, "lin-xia", "MOVE", "library-carrel", command_id="p2-move").execute(world2)
    assert move_evts[-1].type == EventType.ACTION_STARTED
    interrupted = [e for e in move_evts if e.type == EventType.ACTION_INTERRUPTED and e.payload.get("reason") == "conversation_partner_left"]
    assert len(interrupted) == 1
    assert interrupted[0].payload["agent_id"] == "chen-yu"
    assert interrupted[0].payload["partner_agent_id"] == "lin-xia"
    assert interrupted[0].payload["conversation_id"] == conv2
    assert interrupted[0].payload["run_epoch"] == world2.run_epoch
    assert world2.agents["chen-yu"].state["encounter_cooldowns"]["lin-xia"] >= 4000 + cooldown_ms
    assert world2.agents["lin-xia"].state["encounter_cooldowns"]["chen-yu"] >= 4000 + cooldown_ms

    # Path 3: 25s lease timeout -> clock draft ActionInterrupted(conversation_timeout) once + cooldown prevents same-tick AgentObserved
    world3 = _make_hybrid_world(mode="hybrid")
    t3 = _propose(world3, "chen-yu", "TALK", "lin-xia", command_id="p3-t1", message="等下一起走？", end_conversation=False).execute(world3)
    conv3 = t3[-1].payload["conversation_id"]
    world3.advance_time(4000)
    _complete(world3, "chen-yu", command_id="p3-c1").execute(world3)
    world3.consume_clock_events()
    world3.advance_time(CONVERSATION_REPLY_GRACE_MS)
    drafts = world3.consume_clock_events()
    timeouts = [d for d in drafts if d.type == EventType.ACTION_INTERRUPTED and d.payload.get("reason") == "conversation_timeout"]
    assert len(timeouts) == 1
    assert {timeouts[0].payload["agent_id"], timeouts[0].payload["partner_agent_id"]} == {"chen-yu", "lin-xia"}
    assert timeouts[0].payload["conversation_id"] == conv3
    assert timeouts[0].payload["run_epoch"] == world3.run_epoch
    # Cooldown refreshed before _scan_perception so chen-yu & lin-xia don't emit AgentObserved for each other on the same tick!
    observed_pairs = {
        (d.payload["agent_id"], peer)
        for d in drafts
        if d.type == EventType.AGENT_OBSERVED
        for peer in d.payload.get("observed_agent_ids", ())
    }
    assert ("chen-yu", "lin-xia") not in observed_pairs
    assert ("lin-xia", "chen-yu") not in observed_pairs


def test_prompts_and_parsers_fixed_schedule_board_ongoing_action_and_schedule_updates():
    ctx = _sample_context(
        ongoing_action=OngoingStationaryAction(
            action_id="act-1", type="WAIT", description="整理读书会海报",
            emoji="📋", started_at_ms=0, ends_at_ms=30000,
        ),
        schedule=(
            RuleScheduleItem(schedule_id="s-due", at_sim_time_ms=10000, target_location_id="library-carrel", description="参加读书会", priority="high"),
            RuleScheduleItem(schedule_id="s-future", at_sim_time_ms=70000, target_location_id="cafeteria-table-1", description="吃午饭", priority="normal"),
        ),
    )
    sys_p, user_p = build_decision_prompts(ctx)
    assert PROMPT_VERSION == "campus-v3-unified-2"
    assert "schedule_updates" in sys_p
    assert "【我的后续日程" in user_p
    assert user_p.index("【我的后续日程") < user_p.index("【相关记忆（Top-K）】")
    assert "已到点" in user_p and "约60秒后" in user_p and "优先级:高" in user_p
    assert "整理读书会海报" in user_p and "约剩20秒结束" in user_p

    # Plan prompt + tolerant plan parser
    plan_sys, plan_user = build_plan_prompts(ctx)
    assert "schedule_items" in plan_sys and "社团读书会" in plan_user
    plan_updates = parse_llm_plan(json.dumps({
        "schedule_items": [
            {"after_seconds": 5, "target_location_id": "library-carrel", "description": "提前去隔间", "priority": "high"},
            {"at_sim_time_ms": 130000, "target_location_id": "plaza-fountain", "description": "去广场散步", "priority": "low"},
            {"after_seconds": 40, "target_location_id": "closed-lab", "description": "非法关闭地点"},
        ]
    }), ctx)
    assert len(plan_updates) == 2
    assert plan_updates[0].at_sim_time_ms == 10000 + 15000  # clamped to min +15s
    assert plan_updates[0].source == "plan" and plan_updates[0].schedule_id.startswith("dyn-")
    assert plan_updates[1].at_sim_time_ms == 130000 and plan_updates[1].priority == "low"

    # Unified decision parser with mixed valid & invalid schedule_updates (invalid silently ignored)
    parsed = parse_llm_decision(json.dumps({
        "action": "WAIT",
        "target": None,
        "summary": "先处理完手头海报并推迟去食堂",
        "activity_description": "收尾海报",
        "duration_ms": 15000,
        "schedule_updates": [
            {"op": "update", "schedule_id": "s-future", "after_seconds": 120, "priority": "high"},
            {"op": "cancel", "schedule_id": "s-due"},
            {"op": "cancel", "schedule_id": "nonexistent-id"},
            {"op": "add", "after_seconds": 90, "target_location_id": "plaza-fountain", "description": "去广场采风"},
            {"op": "add", "after_seconds": 90, "target_location_id": "closed-lab", "description": "坏地点"},
        ],
    }), ctx)
    assert parsed.proposal.action == ActionType.WAIT
    assert [u.op for u in parsed.proposal.schedule_updates] == ["update", "cancel", "add"]
    assert parsed.proposal.schedule_updates[0].at_sim_time_ms == 10000 + 120000
    assert parsed.proposal.schedule_updates[2].target_location_id == "plaza-fountain"


async def test_decision_service_two_stage_planning_budget_guard_and_fallback_preservation():
    class TrackingBudget:
        def __init__(self, max_calls: int):
            self.max_calls = max_calls
            self.used = 0
            self.reserved = 0
            self.calls: list[dict] = []

        async def reserve(self, run_id, job_id, *, attempt, provider, model_name, prompt_version, min_remaining=1):
            if self.used + self.reserved + min_remaining > self.max_calls:
                return None
            self.reserved += 1
            cid = f"call-{len(self.calls) + 1}"
            self.calls.append({"call_id": cid, "prompt_version": prompt_version, "min_remaining": min_remaining, "status": "running"})
            return cid

        async def settle(self, call_id, run_id, *, request_status, latency_ms, input_tokens, output_tokens, error_code=None, **_):
            self.reserved -= 1
            self.used += 1
            next(c for c in self.calls if c["call_id"] == call_id)["status"] = request_status
            return True

        async def mark_invalid_output(self, call_id, error_code="invalid_model_output"):
            next(c for c in self.calls if c["call_id"] == call_id)["error"] = error_code

    # 1. Empty future schedule + sufficient budget (>=2) -> Stage 1 plan runs, merges into Stage 2 prompt, attaches updates, original context untouched!
    ctx = _sample_context(schedule=())
    original_dump = ctx.model_dump(mode="json")
    budget = TrackingBudget(max_calls=5)
    gw = FakeModelGateway([
        ModelResponse(text=json.dumps({
            "schedule_items": [
                {"after_seconds": 40, "target_location_id": "library-carrel", "description": "参加读书会", "priority": "high"},
                {"after_seconds": 120, "target_location_id": "plaza-fountain", "description": "去广场休息", "priority": "normal"},
            ]
        }), input_tokens=120, output_tokens=50),
        ModelResponse(text=json.dumps({
            "action": "WAIT", "target": None, "summary": "先整理几秒再按新日程出发",
            "activity_description": "整理讲义", "duration_ms": 15000,
        }), input_tokens=180, output_tokens=40),
    ])
    svc = DecisionService(preferred=LLMDecisionStrategy(gw), budget=budget, max_retries=0, retry_backoff_seconds=0.0)
    prop = await svc.decide(ctx, job_id="job-1")
    assert ctx.model_dump(mode="json") == original_dump  # NEVER mutated
    assert len(gw.requests) == 2
    assert "参加读书会" in gw.requests[1].prompt  # Stage 2 sees Stage 1's fresh schedule!
    assert [c["prompt_version"] for c in budget.calls] == [PLAN_PROMPT_VERSION, PROMPT_VERSION]
    assert prop.source == "model" and len(prop.schedule_updates) == 2

    # 2. Tight budget (only 1 remaining) -> Stage 1 skipped (min_remaining=2), Stage 2 still gets the last request!
    tight_budget = TrackingBudget(max_calls=1)
    gw_tight = FakeModelGateway([
        ModelResponse(text=json.dumps({"action": "MOVE", "target": "library-carrel", "summary": "直接去隔间"}), input_tokens=150, output_tokens=30),
    ])
    svc_tight = DecisionService(preferred=LLMDecisionStrategy(gw_tight), budget=tight_budget, max_retries=0, retry_backoff_seconds=0.0)
    prop_tight = await svc_tight.decide(ctx, job_id="job-2")
    assert prop_tight.source == "model" and prop_tight.action == ActionType.MOVE
    assert len(gw_tight.requests) == 1
    assert tight_budget.used == 1 and tight_budget.calls[0]["prompt_version"] == PROMPT_VERSION

    # 3. Stage 1 succeeds, Stage 2 times out -> falls back to RuleDecisionStrategy while PRESERVING Stage 1 plan_updates!
    budget_fb = TrackingBudget(max_calls=5)
    gw_fb = FakeModelGateway([
        ModelResponse(text=json.dumps({
            "schedule_items": [
                {"after_seconds": 60, "target_location_id": "library-carrel", "description": "去隔间看书", "priority": "high"},
            ]
        }), input_tokens=110, output_tokens=35),
        ModelTimeout("stage2 timeout"),
    ])
    svc_fb = DecisionService(preferred=LLMDecisionStrategy(gw_fb), budget=budget_fb, max_retries=0, retry_backoff_seconds=0.0)
    prop_fb = await svc_fb.decide(ctx, job_id="job-3")
    assert prop_fb.source == "rule" and prop_fb.action == ActionType.WAIT
    assert len(prop_fb.schedule_updates) == 1
    assert prop_fb.schedule_updates[0].target_location_id == "library-carrel"

    # 4. Mid-conversation -> Stage 1 MUST NOT trigger even when future schedule is empty!
    conv_ctx = _sample_context(
        schedule=(),
        active_conversation=ActiveConversationView(
            conversation_id="c1", partner_agent_id="chen-yu", partner_name="陈宇", turn=1, max_turns=4,
        ),
    )
    gw_conv = FakeModelGateway([
        ModelResponse(text=json.dumps({"action": "TALK", "target": "chen-yu", "message": "收到！", "end_conversation": True, "summary": "回复"}), input_tokens=140, output_tokens=35),
    ])
    svc_conv = DecisionService(preferred=LLMDecisionStrategy(gw_conv), budget=TrackingBudget(5), max_retries=0, retry_backoff_seconds=0.0)
    prop_conv = await svc_conv.decide(conv_ctx, job_id="job-4")
    assert len(gw_conv.requests) == 1 and prop_conv.action == ActionType.TALK


def test_trigger_summaries_for_schedule_due_and_all_conversation_end_paths():
    profiles = {"chen-yu": {"name": "陈宇"}, "lin-xia": {"name": "林夏"}}
    locations = {"library-carrel": SimpleNamespace(name="静谧研习隔间")}
    sched = RuleScheduleItem(
        schedule_id="dyn-1", at_sim_time_ms=30000, target_location_id="library-carrel",
        description="参加读书会", priority="high",
    )

    due_summary = _build_trigger_summary("ScheduleDue", None, profiles, locations, actor_id="lin-xia", next_schedule=sched)
    assert "静谧研习隔间" in due_summary and "参加读书会" in due_summary and "优先级：高" in due_summary

    # Perspective-aware partner names for Path 1 (ActionCompleted TALK ended)
    end_payload = {"type": "TALK", "agent_id": "chen-yu", "partner_agent_id": "lin-xia", "conversation_ended": True}
    s_a = _build_trigger_summary("ActionCompleted", end_payload, profiles, locations, actor_id="chen-yu")
    s_b = _build_trigger_summary("ActionCompleted", end_payload, profiles, locations, actor_id="lin-xia")
    assert "林夏" in s_a and "避免原地重复搭话" in s_a
    assert "陈宇" in s_b and "避免原地重复搭话" in s_b

    # Path 2 (partner left) & Path 3 (timeout)
    left_s = _build_trigger_summary(
        "ActionInterrupted",
        {"reason": "conversation_partner_left", "agent_id": "chen-yu", "partner_agent_id": "lin-xia"},
        profiles, locations, actor_id="chen-yu",
    )
    assert "林夏" in left_s and "离开" in left_s

    timeout_a = _build_trigger_summary(
        "ActionInterrupted",
        {"reason": "conversation_timeout", "agent_id": "chen-yu", "partner_agent_id": "lin-xia"},
        profiles, locations, actor_id="chen-yu",
    )
    timeout_b = _build_trigger_summary(
        "ActionInterrupted",
        {"reason": "conversation_timeout", "agent_id": "chen-yu", "partner_agent_id": "lin-xia"},
        profiles, locations, actor_id="lin-xia",
    )
    assert "林夏" in timeout_a and "超时" in timeout_a
    assert "陈宇" in timeout_b and "超时" in timeout_b


def test_stage35_rule_fallback_with_stage1_plan_updates_join_activity_replace_and_workbench_views():
    world = _make_hybrid_world(mode="hybrid")

    # 1. Stage 1 produces future dyn-1, Stage 2 falls back to RuleDecisionStrategy (source="rule", action=WAIT, schedule_id="dyn-1")
    plan_updates = (
        ScheduleUpdate(
            op="add",
            schedule_id="dyn-fb1",
            at_sim_time_ms=45000,
            target_location_id="library-carrel",
            description="去隔间自习",
            priority="high",
            source="plan",
        ),
    )
    fallback_cmd = _propose(
        world, "zhou-ning", "WAIT", None,
        source="rule",
        command_id="cmd-fb",
        schedule_id="dyn-fb1",
        summary="等待日程开始",
        schedule_updates=plan_updates,
    )
    assert world.validate(fallback_cmd).allowed
    assert "dynamic_schedule" not in world.agents["zhou-ning"].plan  # validate stays pure
    fb_events = fallback_cmd.execute(world)
    assert fb_events[0].type == EventType.DECISION_RECORDED
    assert world.agents["zhou-ning"].plan["next_evaluation_at_sim_time_ms"] == 45000
    assert [i["schedule_id"] for i in world.agents["zhou-ning"].plan["dynamic_schedule"]] == ["dyn-fb1"]

    # 2. Mid-JOIN_ACTIVITY ScheduleDue -> model can continue/replace JOIN_ACTIVITY without actor_busy!
    # sun-ke starts at library-carrel where reading-club activity lives
    join1 = _propose(
        world, "sun-ke", "JOIN_ACTIVITY", "reading-club",
        command_id="cmd-j1",
        duration_ms=40000,
        schedule_updates=(
            ScheduleUpdate(op="add", schedule_id="dyn-sk1", at_sim_time_ms=20000, target_location_id="plaza-fountain", description="去广场", priority="low", source="plan"),
        ),
    )
    join1.execute(world)
    world.advance_time(20000)
    join2 = _propose(
        world, "sun-ke", "JOIN_ACTIVITY", "reading-club",
        command_id="cmd-j2",
        activity_description="继续深入讨论书单",
        duration_ms=20000,
    )
    j2_events = join2.execute(world)
    assert [e.type for e in j2_events] == [
        EventType.DECISION_RECORDED, EventType.ACTION_INTERRUPTED, EventType.ACTION_STARTED,
    ]
    assert j2_events[1].payload["reason"] == "action_replaced"
    assert "dyn-sk1" in world.agents["sun-ke"].plan["superseded_schedule_ids"]
    assert world.agents["sun-ke"].plan["dynamic_schedule"] == []

    # 3. Workbench _pending_schedule_views & agent_view prefer dynamic_schedule and expose target_location_name
    zhou_runtime = world.agents["zhou-ning"]
    fake_row = SimpleNamespace(
        agent_id="zhou-ning",
        location_id=zhou_runtime.location_id,
        position=zhou_runtime.position,
        plan=zhou_runtime.plan,
        plan_version=zhou_runtime.plan_version,
        action_id=zhou_runtime.action_id,
        action_type=zhou_runtime.action_type,
        action_payload=zhou_runtime.action_payload,
        action_started_at_ms=zhou_runtime.action_started_at_ms,
        action_ends_at_ms=zhou_runtime.action_ends_at_ms,
        state=zhou_runtime.state,
    )
    loc_configs = {loc["location_id"]: loc for loc in world.config_snapshot["locations"]}
    profile = next(a for a in world.config_snapshot["agents"] if a["agent_id"] == "zhou-ning")
    views = _pending_schedule_views(fake_row, profile, loc_configs)
    assert len(views) == 1
    assert views[0].schedule_id == "dyn-fb1"
    assert views[0].target_location_name == loc_configs["library-carrel"]["name"]
    assert views[0].priority == "high" and views[0].description == "去隔间自习"
    av = agent_view(fake_row, profile, None, loc_configs, world.sim_time_ms, rule_enabled=True)
    assert av.current_goal == "library-carrel"


def test_stage35_invariants_zero_migrations_zero_new_enums_and_domain_purity():
    # 1. Alembic head is 0006_memory_vectors (pgvector semantic pre-filter migration)
    backend_dir = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    assert ScriptDirectory.from_config(cfg).get_heads() == ["0006_memory_vectors"]

    # 2. EventType & CommandKind enums remain identical to frozen DB CHECK constraints
    assert set(EVENT_TYPES) == {e.value for e in EventType}
    assert set(COMMAND_TYPES) == {c.value for c in CommandKind}

    # 3. Domain layer purity preserved
    forbidden = {"fastapi", "sqlalchemy", "redis", "asyncpg", "httpx", "openai", "anthropic"}
    adapter_files = {"repositories.py", "runs_store.py", "scheduler_store.py", "api.py", "projection.py", "archive_store.py", "snapshots_store.py"}
    sim_dir = backend_dir / "app" / "simulation"
    for py_file in sim_dir.glob("*.py"):
        if py_file.name in adapter_files:
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden
                    assert not alias.name.startswith("app.platform")
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden
                assert not node.module.startswith("app.platform")
