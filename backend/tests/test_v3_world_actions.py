"""Stage 1 v3 CampusWorld tests: A* MOVE, TALK two-layer lock, timed WAIT, JOIN_ACTIVITY, notes & freeze."""
from copy import deepcopy

import pytest

from app.simulation.campus_world import CONVERSATION_REPLY_GRACE_MS, CampusWorld
from app.simulation.commands import (
    CompleteActionCommand, PauseRunCommand, ProposeActionCommand, ResumeRunCommand,
    StopRunCommand, ValidateConfigCommand,
)
from app.experiments.configuration import default_v3_config
from app.simulation.errors import CommandRejected
from app.simulation.events import EventType
from app.maps.maps import load_map_manifest
from app.simulation.run_states import RunStatus
from app.simulation.world import AgentRuntime, LocationRuntime


def make_v3_world(status: RunStatus = RunStatus.RUNNING) -> CampusWorld:
    cfg = default_v3_config()
    manifest = load_map_manifest(cfg["map_id"])
    spots = manifest.spot_map()
    locations = {}
    for item in cfg["locations"]:
        spot = spots[item["location_id"]]
        locations[item["location_id"]] = LocationRuntime(
            location_id=item["location_id"],
            position={"x": spot.position.x, "y": spot.position.y},
            state={
                "position": {"x": spot.position.x, "y": spot.position.y},
                "tile": {"x": spot.tile.x, "y": spot.tile.y},
                "sector_id": spot.sector_id,
                "arena_id": spot.arena_id,
                "object_name": spot.object_name,
                "notes": [],
            },
        )
    agents = {}
    for item in cfg["agents"]:
        spot = spots[item["initial_location_id"]]
        agents[item["agent_id"]] = AgentRuntime(
            agent_id=item["agent_id"],
            location_id=item["initial_location_id"],
            position={
                "x": spot.position.x,
                "y": spot.position.y,
                "tile_x": spot.tile.x,
                "tile_y": spot.tile.y,
                "arena_id": spot.arena_id,
            },
            plan={"completed_schedule_ids": []},
        )
    return CampusWorld(
        run_id="run-v3",
        status=status,
        sim_time_ms=0,
        run_epoch=0,
        last_seq=0,
        agent_ids=tuple(agents),
        config_snapshot=cfg,
        agents=agents,
        locations=locations,
        has_started=status == RunStatus.RUNNING,
    )


def place_agent(world: CampusWorld, agent_id: str, location_id: str) -> None:
    loc = world.locations[location_id]
    agent = world.agents[agent_id]
    agent.location_id = location_id
    agent.position = {
        "x": loc.position["x"],
        "y": loc.position["y"],
        "tile_x": loc.tile[0],
        "tile_y": loc.tile[1],
        "arena_id": loc.arena_id,
    }


def propose(
    world: CampusWorld,
    agent_id: str,
    action: str,
    target: str | None = None,
    *,
    source: str = "model",
    summary: str = "模型自主决策",
    command_id: str = "cmd-1",
    resource_revisions: list[tuple[str, int]] | None = None,
    schedule_id: str | None = None,
    **extra_proposal,
) -> ProposeActionCommand:
    agent = world.agents[agent_id]
    if resource_revisions is None:
        if action == "MOVE" and target in world.locations:
            resource_revisions = [(target, world.locations[target].resource_version)]
        else:
            resource_revisions = []
    return ProposeActionCommand.model_validate({
        "command_id": command_id,
        "run_id": world.run_id,
        "run_epoch": world.run_epoch,
        "agent_plan_version": agent.plan_version,
        "resource_revisions": resource_revisions,
        "proposal": {
            "agent_id": agent_id,
            "action": action,
            "target": target,
            "source": source,
            "summary": summary,
            "memory_refs": [],
            **extra_proposal,
        },
        "expires_at_sim_time_ms": world.sim_time_ms + 60000,
        "schedule_id": schedule_id,
    })


def complete(world: CampusWorld, agent_id: str, command_id: str = "complete-1") -> CompleteActionCommand:
    agent = world.agents[agent_id]
    return CompleteActionCommand(
        command_id=command_id,
        run_id=world.run_id,
        agent_id=agent_id,
        action_id=agent.action_id,
        run_epoch=world.run_epoch,
        agent_plan_version=agent.plan_version,
        due_sim_time_ms=agent.action_ends_at_ms,
    )


def test_v3_validate_config_and_model_free_move_with_midflight_redirect():
    draft = make_v3_world(RunStatus.DRAFT)
    events = ValidateConfigCommand(command_id="val-1", run_id="run-v3").execute(draft)
    assert events[0].type == EventType.CONFIG_VALIDATED

    world = make_v3_world()
    # Model-initiated free MOVE with schedule_id=None
    events = propose(world, "lin-xia", "MOVE", "cafeteria-table-1", source="model", emoji="🚶").execute(world)
    assert [e.type for e in events] == [EventType.DECISION_RECORDED, EventType.ACTION_STARTED]
    assert events[0].payload["source"] == "model"
    assert events[1].payload["segments"][0]["route_id"] == "grid:campus-grid-v1"

    lin = world.agents["lin-xia"]
    first_action_id = lin.action_id
    halfway = (lin.action_ends_at_ms - lin.action_started_at_ms) // 2
    world.advance_time(halfway)
    assert "tile_x" in lin.position and "tile_y" in lin.position and "arena_id" in lin.position
    turn_pos = deepcopy(lin.position)

    # Mid-flight model redirect to activity-table
    redirected = propose(world, "lin-xia", "MOVE", "activity-table", command_id="cmd-2").execute(world)
    assert [e.type for e in redirected] == [
        EventType.DECISION_RECORDED, EventType.ACTION_INTERRUPTED, EventType.ACTION_STARTED,
    ]
    assert redirected[1].payload["action_id"] == first_action_id
    assert redirected[2].payload["replaces_action_id"] == first_action_id
    assert redirected[2].payload["segments"][0]["path"][0] == {"x": turn_pos["x"], "y": turn_pos["y"]}

    # Advance to arrival
    remaining = lin.action_ends_at_ms - world.sim_time_ms
    world.advance_time(remaining)
    (arrived,) = complete(world, "lin-xia").execute(world)
    assert arrived.type == EventType.AGENT_ARRIVED
    assert lin.location_id == "activity-table"
    assert lin.position["arena_id"] == "activity-room"
    assert lin.action_id is None


def test_talk_spatial_and_message_validations():
    world = make_v3_world()
    # lin-xia is at library-desk-1 (27,8, library-hall); sun-ke is at library-desk-2 (31,8, library-hall) -> dist=4 <= 6
    # Blank message rejected with invalid_message
    with pytest.raises(CommandRejected, match="invalid_message"):
        propose(world, "lin-xia", "TALK", "sun-ke", message="   ").execute(world)

    # Too long message (>160 chars) rejected with invalid_message
    with pytest.raises(CommandRejected, match="invalid_message"):
        propose(world, "lin-xia", "TALK", "sun-ke", message="你好" * 90).execute(world)

    # Across wall within 6 tiles (library-desk-2 (31,8) vs library-carrel (37,8), different arena_id) -> not_nearby
    place_agent(world, "chen-yu", "library-carrel")
    with pytest.raises(CommandRejected, match="not_nearby"):
        propose(world, "sun-ke", "TALK", "chen-yu", message="隔墙能听到吗？").execute(world)

    # Same arena_id but beyond vision_radius_tiles (lecture-podium (7,5) vs lecture-seats-back (7,13), dist=8 > 6) -> not_nearby
    place_agent(world, "chen-yu", "lecture-podium")
    place_agent(world, "wang-yue", "lecture-seats-back")
    with pytest.raises(CommandRejected, match="not_nearby"):
        propose(world, "chen-yu", "TALK", "wang-yue", message="后排听得清吗？").execute(world)

    # Self-talk rejected
    with pytest.raises(CommandRejected, match="invalid_target"):
        propose(world, "lin-xia", "TALK", "lin-xia", message="自言自语").execute(world)


def test_talk_two_layer_lock_blocks_inter_turn_intrusion_and_releases_on_end():
    world = make_v3_world()
    # Place 3 agents in library-hall within 6 tiles
    place_agent(world, "lin-xia", "library-desk-1")
    place_agent(world, "sun-ke", "library-desk-2")
    place_agent(world, "chen-yu", "library-stacks")

    # Turn 1: lin-xia -> sun-ke (end_conversation=False)
    events = propose(
        world, "lin-xia", "TALK", "sun-ke",
        message="读书会改到图书馆阅览大厅了", end_conversation=False, emoji="📚",
    ).execute(world)
    assert [e.type for e in events] == [
        EventType.DECISION_RECORDED, EventType.ACTION_STARTED, EventType.MESSAGE_DELIVERED,
    ]
    delivered = events[2].payload
    conv_id = delivered["conversation_id"]
    assert delivered["turn"] == 1
    assert delivered["arena_id"] == "library-hall"
    assert delivered["emoji"] == "📚"
    assert world.agents["lin-xia"].state["chatting_with"] == "sun-ke"
    assert world.agents["sun-ke"].state["chatting_with"] == "lin-xia"

    # During Turn 1 active window, third party chen-yu cannot intrude on either participant
    with pytest.raises(CommandRejected, match="target_busy"):
        propose(world, "chen-yu", "TALK", "lin-xia", message="插句话", command_id="c-1").execute(world)
    with pytest.raises(CommandRejected, match="target_busy"):
        propose(world, "chen-yu", "TALK", "sun-ke", message="插句话", command_id="c-2").execute(world)
    # lin-xia cannot MOVE while speaking
    with pytest.raises(CommandRejected, match="actor_busy"):
        propose(world, "lin-xia", "MOVE", "cafe-bar", command_id="m-1").execute(world)

    # Turn 1 completes at t=4000ms -> ActionCompleted emitted, BUT inter-turn lock MUST stay held!
    world.advance_time(4000)
    done_t1 = complete(world, "lin-xia", command_id="comp-t1")
    (completed_evt,) = done_t1.execute(world)
    assert completed_evt.type == EventType.ACTION_COMPLETED
    assert completed_evt.payload["type"] == "TALK"
    assert completed_evt.payload["conversation_id"] == conv_id
    assert world.agents["lin-xia"].action_id is None
    assert world.agents["lin-xia"].state["chatting_with"] == "sun-ke"
    assert world.agents["sun-ke"].state["chatting_with"] == "lin-xia"

    # Idempotent replay 10x produces no extra event
    for _ in range(10):
        assert done_t1.execute(world) == ()
        assert world.result_reason == "already_completed"

    # In the inter-turn gap (t=6000ms while sun-ke is thinking), chen-yu STILL cannot intrude!
    world.advance_time(2000)
    with pytest.raises(CommandRejected, match="target_busy"):
        propose(world, "chen-yu", "TALK", "lin-xia", message="现在能插话吗", command_id="c-3").execute(world)
    with pytest.raises(CommandRejected, match="target_busy"):
        propose(world, "chen-yu", "TALK", "sun-ke", message="现在能插话吗", command_id="c-4").execute(world)
    # Speaker lin-xia cannot abandon the conversation early or talk to chen-yu
    with pytest.raises(CommandRejected, match="actor_busy"):
        propose(world, "lin-xia", "MOVE", "cafe-bar", command_id="m-2").execute(world)
    with pytest.raises(CommandRejected, match="actor_busy"):
        propose(world, "lin-xia", "TALK", "chen-yu", message="换人聊", command_id="c-5").execute(world)

    # Turn 2: sun-ke replies with end_conversation=True
    reply_events = propose(
        world, "sun-ke", "TALK", "lin-xia",
        conversation_id=conv_id, message="收到，那我们现在就在这里开始吧！",
        end_conversation=True, command_id="cmd-t2",
    ).execute(world)
    assert reply_events[-1].payload["turn"] == 2
    assert reply_events[-1].payload["end_conversation"] is True

    # Complete Turn 2 -> lock immediately released on both agents
    world.advance_time(4000)
    (comp_t2,) = complete(world, "sun-ke", command_id="comp-t2").execute(world)
    assert comp_t2.type == EventType.ACTION_COMPLETED
    assert world.agents["lin-xia"].state["chatting_with"] is None
    assert world.agents["sun-ke"].state["chatting_with"] is None

    # Further turns on ended conversation_id rejected with dialogue_turn_limit
    with pytest.raises(CommandRejected, match="dialogue_turn_limit"):
        propose(world, "lin-xia", "TALK", "sun-ke", conversation_id=conv_id, message="再来一句", command_id="c-6").execute(world)

    # Now chen-yu CAN start a fresh conversation with lin-xia
    fresh = propose(world, "chen-yu", "TALK", "lin-xia", message="你们聊完了吗？", command_id="c-7").execute(world)
    assert fresh[-1].type == EventType.MESSAGE_DELIVERED


def test_talk_overlap_completion_does_not_clear_active_reply_lock():
    world = make_v3_world()
    place_agent(world, "lin-xia", "library-desk-1")
    place_agent(world, "sun-ke", "library-desk-2")
    place_agent(world, "chen-yu", "library-stacks")

    # t=0: A speaks Turn 1 (ends at 4000)
    t1 = propose(world, "lin-xia", "TALK", "sun-ke", message="第一句", command_id="t1").execute(world)
    conv_id = t1[-1].payload["conversation_id"]
    comp_t1 = complete(world, "lin-xia", command_id="comp-t1")

    # t=2000: B replies Turn 2 BEFORE A's Turn 1 finishes (ends at 6000)
    world.advance_time(2000)
    propose(world, "sun-ke", "TALK", "lin-xia", conversation_id=conv_id, message="秒回第二句",
            end_conversation=True, command_id="t2").execute(world)
    comp_t2 = complete(world, "sun-ke", command_id="comp-t2")

    # t=4000: A's Turn 1 completes while B's Turn 2 is still active -> lock MUST NOT clear!
    world.advance_time(2000)
    comp_t1.execute(world)
    assert world.agents["lin-xia"].state["chatting_with"] == "sun-ke"
    assert world.agents["sun-ke"].state["chatting_with"] == "lin-xia"
    with pytest.raises(CommandRejected, match="target_busy"):
        propose(world, "chen-yu", "TALK", "lin-xia", message="趁机插话", command_id="c-int").execute(world)

    # t=6000: B's final Turn 2 completes -> now lock releases cleanly on both
    world.advance_time(2000)
    comp_t2.execute(world)
    assert world.agents["lin-xia"].state["chatting_with"] is None
    assert world.agents["sun-ke"].state["chatting_with"] is None


def test_talk_responder_move_releases_lock_and_pause_preserves_timeout_lease():
    world = make_v3_world()
    place_agent(world, "lin-xia", "library-desk-1")
    place_agent(world, "sun-ke", "library-desk-2")

    # Scenario A: Responder sun-ke moves in inter-turn gap -> ends conversation & frees lin-xia
    propose(world, "lin-xia", "TALK", "sun-ke", message="去咖啡角吧", command_id="t1").execute(world)
    # While lin-xia is still speaking (t=1000), sun-ke cannot bolt mid-sentence
    world.advance_time(1000)
    with pytest.raises(CommandRejected, match="actor_busy"):
        propose(world, "sun-ke", "MOVE", "cafe-bar", command_id="m-early").execute(world)
    world.advance_time(3000)
    complete(world, "lin-xia", command_id="c-t1").execute(world)
    # Now in inter-turn gap, sun-ke chooses MOVE -> succeeds & unlocks both
    move_events = propose(world, "sun-ke", "MOVE", "cafe-bar", command_id="m-go").execute(world)
    assert move_events[-1].type == EventType.ACTION_STARTED
    assert world.agents["lin-xia"].state["chatting_with"] is None
    assert world.agents["sun-ke"].state["chatting_with"] is None

    # Scenario B: Anti-deadlock timeout lease freezes on PauseRun and expires after ResumeRun
    place_agent(world, "chen-yu", "library-desk-2")
    propose(world, "lin-xia", "TALK", "chen-yu", message="你在吗？", command_id="t-timeout").execute(world)
    world.advance_time(4000)
    complete(world, "lin-xia", command_id="c-timeout").execute(world)
    assert world.agents["lin-xia"].state["chatting_with"] == "chen-yu"

    # Pause freezes simulation clock and conversation lease
    PauseRunCommand(command_id="p1", run_id="run-v3").execute(world)
    assert not world.advance_time(120000)
    ResumeRunCommand(command_id="r1", run_id="run-v3").execute(world)
    assert world.agents["lin-xia"].state["chatting_with"] == "chen-yu"

    # Advance past CONVERSATION_REPLY_GRACE_MS -> auto-released
    world.advance_time(CONVERSATION_REPLY_GRACE_MS)
    assert world.agents["lin-xia"].state["chatting_with"] is None
    assert world.agents["chen-yu"].state["chatting_with"] is None


def test_timed_wait_with_location_notes_cap_20_and_target_interruption():
    world = make_v3_world()
    place_agent(world, "lin-xia", "library-desk-1")
    place_agent(world, "sun-ke", "library-desk-2")
    loc = world.locations["library-desk-1"]

    # Timed WAIT with description, emoji, duration_ms, location_note
    events = propose(
        world, "lin-xia", "WAIT", None,
        activity_description="整理读书会笔记", emoji="✍️", duration_ms=10000,
        location_note="桌面放着社团读书会签到表", command_id="w-1",
    ).execute(world)
    assert [e.type for e in events] == [EventType.DECISION_RECORDED, EventType.ACTION_STARTED]
    assert events[1].payload["type"] == "WAIT"
    assert events[1].payload["emoji"] == "✍️"
    assert events[1].payload["description"] == "整理读书会笔记"
    assert loc.resource_version == 1
    assert len(loc.state["notes"]) == 1
    assert loc.state["notes"][0]["text"] == "桌面放着社团读书会签到表"

    # Position remains stationary while advancing time
    before_pos = deepcopy(world.agents["lin-xia"].position)
    world.advance_time(5000)
    assert world.agents["lin-xia"].position == before_pos

    # Complete timed WAIT -> ActionCompleted
    world.advance_time(5000)
    (comp,) = complete(world, "lin-xia", command_id="w-done").execute(world)
    assert comp.type == EventType.ACTION_COMPLETED and comp.payload["type"] == "WAIT"
    assert world.agents["lin-xia"].action_id is None

    # Writing 25 notes retains only latest 20 and increments resource_version each time
    for idx in range(25):
        propose(
            world, "lin-xia", "WAIT", None,
            location_note=f"痕迹-{idx}", command_id=f"note-{idx}",
        ).execute(world)
    assert len(loc.state["notes"]) == 20
    assert loc.state["notes"][0]["text"] == "痕迹-5"
    assert loc.state["notes"][-1]["text"] == "痕迹-24"
    assert loc.resource_version == 26

    # Stationary WAIT on target is gracefully interrupted when spoken to
    propose(world, "sun-ke", "WAIT", None, duration_ms=15000, activity_description="看书", command_id="w-sun").execute(world)
    sun_old_plan = world.agents["sun-ke"].plan_version
    talk_events = propose(world, "lin-xia", "TALK", "sun-ke", message="打扰一下！", command_id="t-int").execute(world)
    assert [e.type for e in talk_events] == [
        EventType.DECISION_RECORDED, EventType.ACTION_INTERRUPTED,
        EventType.ACTION_STARTED, EventType.MESSAGE_DELIVERED,
    ]
    assert talk_events[1].payload["agent_id"] == "sun-ke"
    assert talk_events[1].payload["reason"] == "conversation_started"
    assert world.agents["sun-ke"].plan_version == sun_old_plan + 1


def test_join_activity_and_stop_run_interrupts_all_active_v3_actions():
    world = make_v3_world()
    # reading-club is at activity-table (activity-room). lin-xia is in library -> not_nearby
    with pytest.raises(CommandRejected, match="not_nearby"):
        propose(world, "lin-xia", "JOIN_ACTIVITY", "reading-club", command_id="j-far").execute(world)

    # zhou-ning is at activity-table, xu-an is at activity-corner (same arena: activity-room)
    events = propose(
        world, "zhou-ning", "JOIN_ACTIVITY", "reading-club",
        activity_description="主持社团读书会", emoji="📖", duration_ms=12000,
        location_note="活动室已摆好圆桌与茶水", command_id="j-1",
    ).execute(world)
    assert [e.type for e in events] == [EventType.DECISION_RECORDED, EventType.ACTION_STARTED]
    assert events[1].payload["type"] == "JOIN_ACTIVITY"
    assert events[1].payload["activity_id"] == "reading-club"
    assert world.agents["zhou-ning"].activity_id == "reading-club"
    assert world.activities["reading-club"].participants == ["zhou-ning"]

    # xu-an joins by location_id in same arena_id
    propose(world, "xu-an", "JOIN_ACTIVITY", "activity-table", duration_ms=8000, command_id="j-2").execute(world)
    assert world.activities["reading-club"].participants == ["zhou-ning", "xu-an"]

    # xu-an completes JOIN_ACTIVITY
    world.advance_time(8000)
    (comp,) = complete(world, "xu-an", command_id="j-done").execute(world)
    assert comp.type == EventType.ACTION_COMPLETED and comp.payload["type"] == "JOIN_ACTIVITY"
    assert world.agents["xu-an"].activity_id is None

    # Idempotent rejoin keeps participant list deduplicated
    propose(world, "xu-an", "JOIN_ACTIVITY", "reading-club", duration_ms=5000, command_id="j-rejoin").execute(world)
    assert world.activities["reading-club"].participants == ["zhou-ning", "xu-an"]

    # Start TALK and timed WAIT on other agents, then StopRun interrupts all cleanly
    propose(world, "lin-xia", "TALK", "sun-ke", message="再见前聊两句", command_id="t-stop").execute(world)
    propose(world, "wang-yue", "WAIT", None, duration_ms=20000, command_id="w-stop").execute(world)

    stopped = StopRunCommand(command_id="stop-1", run_id="run-v3").execute(world)
    assert stopped[0].type == EventType.RUN_STOPPED
    interrupted_agents = {e.payload["agent_id"] for e in stopped[1:] if e.type == EventType.ACTION_INTERRUPTED}
    assert interrupted_agents == {"zhou-ning", "xu-an", "lin-xia", "wang-yue"}
    for agent in world.agents.values():
        assert agent.action_id is None
        assert agent.activity_id is None
        assert agent.state.get("chatting_with") is None
        assert agent.state.get("active_conversation") is None
