"""Deterministic checks for the 36h+ surprise birthday party A/B experiment templates & analyzer."""
import pytest

from app.domain.campus_clock import clock_for
from app.stage10a_birthday import (
    IDS, PARTY_AT, PARTY_LOCATIONS, analyze_events, pair, storage_pair, verify_pair,
)


def test_birthday_pair_symmetry_secrets_and_overlapping_activities():
    a, b = pair()
    assert b == {**a, "cognition": {"version": 1, "budget_days": 2}}
    assert "cognition" not in a
    assert a["map_id"] == "tsinghua-grid-v1" and len(a["agents"]) == 17
    assert a["budget"]["max_model_requests"] == 3600
    assert IDS == ("stage10a-birthday-a-v2", "stage10a-birthday-b-v2")

    # Birthday party MUST NOT be in system activities; coffee corner has zero system activities
    acts = a["activities"]
    assert len(acts) == 8
    for act in acts:
        assert "生日" not in act["name"] and "生日" not in (act.get("description") or "")
        assert act["location_id"] not in PARTY_LOCATIONS
        assert not (set(act.get("participant_location_ids") or ()) & set(PARTY_LOCATIONS))

    # Each day has independent (09:00, 16:00) AND overlapping (14:00-15:15 vs 14:15-15:30) activities,
    # all ending well before 19:00 birthday party.
    clock = clock_for(a)
    party_ms = clock.at(PARTY_AT)
    for day in (1, 2):
        by_id = {act["activity_id"]: act for act in acts if act["activity_id"].startswith(f"d{day}-")}
        lec = by_id[f"d{day}-tsinghua-lecture"]
        tech = by_id[f"d{day}-xuetang-tech-seminar"]
        art = by_id[f"d{day}-lotus-art-salon"]
        lawn = by_id[f"d{day}-lawn-campus-meetup"]

        assert lec["ends_at_ms"] < tech["starts_at_ms"]
        assert tech["starts_at_ms"] < art["starts_at_ms"] < tech["ends_at_ms"] < art["ends_at_ms"]
        assert art["ends_at_ms"] < lawn["starts_at_ms"]
        assert lawn["activity_type"] == "open" and "host_agent_id" not in lawn
        if day == 2:
            assert lawn["ends_at_ms"] < party_ms

    # Only li-mu and lin-xia know about the surprise party; wang-yue only knows tomorrow is her birthday;
    # the other 14 start completely uninformed.
    planners = [ag["name"] for ag in a["agents"] if "惊喜生日会" in " ".join(ag["initial_memories"])]
    assert set(planners) == {"李沐", "林夏"}
    for ag in a["agents"]:
        joined = " ".join(ag["initial_memories"] + ag["goals"])
        assert "明天" not in joined and "明晚" not in joined
        if ag["name"] in {"李沐", "林夏"}:
            assert "aloud=true" in joined
        else:
            assert "aloud=true" not in joined
    wang = next(ag for ag in a["agents"] if ag["name"] == "王悦")
    assert "惊喜生日会" not in " ".join(wang["initial_memories"] + wang["goals"])
    uninformed = [ag for ag in a["agents"] if ag["name"] not in {"李沐", "林夏", "王悦"}]
    assert len(uninformed) == 14
    assert all("生日" not in " ".join(ag["initial_memories"] + ag["goals"]) for ag in uninformed)

    # Storage pair preserves exact match and binds all relationship keys to remapped agent IDs
    sa, sb = storage_pair()
    verify_pair(sa, sb)
    for cfg in (sa, sb):
        valid_ids = {ag["agent_id"] for ag in cfg["agents"]}
        for ag in cfg["agents"]:
            assert set(ag["relationships"]).issubset(valid_ids)

    sb["agents"][0]["goals"].append("extra")
    with pytest.raises(ValueError):
        verify_pair(sa, sb)


def test_birthday_analyzer_tracks_propagation_secrecy_convergence_and_overlap():
    a, _ = pair()
    clock = clock_for(a)
    party_ms = clock.at(PARTY_AT)
    by_name = {ag["name"]: ag["agent_id"] for ag in a["agents"]}

    events = [
        # Planner invites Gu Ze twice (tests repeat-invite detection)
        {"seq": 1, "type": "MessageDelivered", "sim_time_ms": clock.at("2026-09-07T10:20"), "payload": {
            "from_agent_id": by_name["李沐"], "to_agent_id": by_name["顾泽"],
            "message": "明天19:00在紫荆咖啡角给王悦办惊喜生日会，记得保密！", "location_id": "auditorium-seats",
        }},
        {"seq": 2, "type": "MessageDelivered", "sim_time_ms": clock.at("2026-09-07T12:10"), "payload": {
            "from_agent_id": by_name["李沐"], "to_agent_id": by_name["顾泽"],
            "message": "再提醒一下明晚19:00紫荆咖啡角给王悦庆生别忘了！", "location_id": "canteen-dining-tables",
        }},
        # Natural cover excuse to birthday person (no spoiler)
        {"seq": 3, "type": "MessageDelivered", "sim_time_ms": clock.at("2026-09-07T18:00"), "payload": {
            "from_agent_id": by_name["李沐"], "to_agent_id": by_name["王悦"],
            "message": "明晚七点去紫荆咖啡角一起看看秋日写生配图吧？", "location_id": "dorm-301-desk",
        }},
        # Overlapping afternoon interest choices on Day 1
        {"seq": 4, "type": "ActionStarted", "sim_time_ms": clock.at("2026-09-07T14:05"), "payload": {
            "agent_id": by_name["苏晴"], "type": "JOIN_ACTIVITY", "activity_id": "d1-xuetang-tech-seminar",
        }},
        {"seq": 5, "type": "ActionStarted", "sim_time_ms": clock.at("2026-09-07T14:20"), "payload": {
            "agent_id": by_name["宋琪"], "type": "JOIN_ACTIVITY", "activity_id": "d1-lotus-art-salon",
        }},
        # Spontaneous convergence & celebration on Day 2 at 19:00
        {"seq": 6, "type": "AgentArrived", "sim_time_ms": party_ms - 5000, "payload": {
            "agent_id": by_name["顾泽"], "location_id": "canteen-coffee-lounge",
        }},
        {"seq": 7, "type": "AgentArrived", "sim_time_ms": party_ms, "payload": {
            "agent_id": by_name["王悦"], "location_id": "canteen-coffee-lounge",
        }},
        {"seq": 8, "type": "MessageDelivered", "sim_time_ms": party_ms + 2000, "payload": {
            "from_agent_id": by_name["顾泽"], "to_agent_id": by_name["王悦"], "aloud": True,
            "overheard_agent_ids": [by_name["李沐"]],
            "message": "王悦生日快乐！大家都在咖啡角等你呢！", "location_id": "canteen-coffee-lounge",
        }},
        {"seq": 9, "type": "ActionStarted", "sim_time_ms": party_ms + 4000, "payload": {
            "agent_id": by_name["顾泽"], "type": "WAIT", "location_id": "canteen-coffee-lounge",
            "description": "一起在咖啡角为王悦庆生聊天", "activity_kind": "leisure",
        }},
    ]
    report = analyze_events(a, events)
    assert report["propagation"]["newly_informed_count"] == 1
    assert report["propagation"]["repeat_invite_pairs"] == {"李沐->顾泽": 2}
    assert report["secrecy"]["spoiler_count_to_birthday"] == 0
    assert report["secrecy"]["cover_excuse_count"] == 1
    assert report["convergence"]["birthday_person_arrived"] is True
    assert report["convergence"]["attendee_count"] == 2
    assert report["convergence"]["celebration_talks"] == 1
    assert report["convergence"]["aloud_party_talks"] == 1
    assert report["convergence"]["celebration_waits"] == 1
    assert report["activity_interest_selection"]["day1"]["tech_interest_match"] == 1
    assert report["activity_interest_selection"]["day1"]["art_interest_match"] == 1


@pytest.mark.asyncio
async def test_aloud_talk_world_overheard_perception_memory_and_wait_wakeup():
    from types import SimpleNamespace
    from app.cognition.perception import PerceptionService
    from app.domain.decisions import ActionProposal, ActionType
    from app.infrastructure.postgres.observations import ensure_event_memories
    from app.infrastructure.postgres.rule_context import _build_trigger_summary
    from app.infrastructure.postgres.rule_jobs import PostgresRuleJobStore
    from test_stage7_time_routine import World, waiting

    sim = World()
    w = sim.world
    manifest = w._grid_manifest()
    lounge = manifest.spot("canteen-coffee-lounge")
    bar = manifest.spot("canteen-coffee-bar")
    dining = manifest.spot("canteen-dining-tables")

    def place(aid, spot, slot_idx=0):
        slot = spot.effective_slots()[slot_idx % len(spot.effective_slots())]
        ag = w.agents[aid]
        ag.location_id = spot.location_id
        ag.position = manifest.enrich_position(
            slot.x * manifest.tile_size_px + manifest.tile_size_px / 2,
            slot.y * manifest.tile_size_px + manifest.tile_size_px / 2,
        )

    # Speaker (li-mu) & target (wang-yue) at coffee lounge; gu-ze waiting at coffee bar (same arena!);
    # chen-yu sleeping at coffee lounge; zhao-hang at dining tables (different arena!).
    place("li-mu", lounge, 0)
    place("wang-yue", lounge, 1)
    place("gu-ze", bar, 0)
    place("chen-yu", lounge, 2)
    place("zhao-hang", dining, 0)
    sim.propose(waiting(agent_id="gu-ze", activity_kind="leisure", activity_description="喝咖啡等朋友", duration_ms=60000))
    sim.propose(waiting(agent_id="chen-yu", activity_kind="sleep", duration_ms=60000))

    # 1. Private TALK (default aloud=False) does NOT broadcast overheard_agent_ids
    priv_events = sim.propose(ActionProposal(
        agent_id="li-mu", action=ActionType.TALK, target="wang-yue", source="model",
        summary="打招呼", message="你来啦", end_conversation=True,
    ))
    priv_msg = next(e for e in priv_events if e.type.value == "MessageDelivered")
    assert "aloud" not in priv_msg.payload and "overheard_agent_ids" not in priv_msg.payload
    assert PerceptionService().visible_agents(priv_msg) == ("li-mu", "wang-yue")
    sim.advance(1500)
    sim.finish(w.agents["li-mu"])

    # 2. Aloud TALK reaches awake same-arena peer (gu-ze at coffee bar), excludes sleeping (chen-yu) & other arena (zhao-hang)
    aloud_events = sim.propose(ActionProposal(
        agent_id="li-mu", action=ActionType.TALK, target="wang-yue", source="model",
        summary="当众招呼", message="大家快看，王悦来啦！", aloud=True, end_conversation=False,
    ))
    aloud_msg = next(e for e in aloud_events if e.type.value == "MessageDelivered")
    assert aloud_msg.payload["aloud"] is True
    assert aloud_msg.payload["overheard_agent_ids"] == ("gu-ze",)
    assert PerceptionService().visible_agents(aloud_msg) == ("li-mu", "wang-yue", "gu-ze")

    # 3. Trigger summary distinguishes direct recipient vs overheard bystander
    profiles = {a["agent_id"]: a for a in sim.cfg["agents"]}
    assert _build_trigger_summary("MessageDelivered", aloud_msg.payload, profiles, {}, actor_id="wang-yue").startswith("收到李沐发来的消息：")
    overheard_summary = _build_trigger_summary("MessageDelivered", aloud_msg.payload, profiles, {}, actor_id="gu-ze")
    assert overheard_summary == "在同区域听到李沐当众对王悦说：大家快看，王悦来啦！"

    # 4. ensure_event_memories persists overheard memory row for gu-ze alongside speaker & recipient
    inserted_rows = []

    class CapturingObsSession:
        async def scalars(self, stmt):
            sql = str(stmt)
            if "INSERT INTO memories" in sql:
                normalized = [
                    {(k.name if hasattr(k, "name") else k): v for k, v in row.items()}
                    for row in stmt._multi_values[0]
                ]
                inserted_rows.extend(normalized)
                return SimpleNamespace(all=lambda: [r["memory_id"] for r in normalized])
            return SimpleNamespace(all=lambda: ["li-mu", "wang-yue", "gu-ze"])

        async def flush(self):
            return None

    run_stub = SimpleNamespace(config_snapshot=sim.cfg, run_id=w.run_id, sim_time_ms=w.sim_time_ms, run_epoch=w.run_epoch, last_seq=w.last_seq)
    count = await ensure_event_memories(CapturingObsSession(), run_stub, aloud_msg)
    assert count == 3
    overheard_mem = next(r for r in inserted_rows if r["agent_id"] == "gu-ze")
    assert overheard_mem["content"] == "在同区域听到李沐当众对王悦说：「大家快看，王悦来啦！」"
    assert "aloud" in overheard_mem["topics"] and overheard_mem["importance"] == 6

    # 5. RuleJobStore wakes waiting overheard peer once, skips moving/host/active-conv, and throttles echo storm
    store = PostgresRuleJobStore(None)
    enqueued = []

    async def fake_enqueue(session, run, actor, event, key, context, *, merge):
        enqueued.append((actor.agent_id, context, merge))
        return True

    store._enqueue = fake_enqueue

    class FakeJobSession:
        def __init__(self, last_overheard=None):
            self.last_overheard = last_overheard
            self.calls = 0

        async def get(self, model, key):
            return None

        async def scalar(self, stmt):
            self.calls += 1
            if self.calls == 1:
                return False  # no active job
            return self.last_overheard

    gu_state = SimpleNamespace(
        agent_id="gu-ze", action_id="act-wait", action_type="WAIT",
        action_payload={"activity_kind": "leisure"}, state={}, plan={},
    )
    assert await store._event_task(FakeJobSession(last_overheard=None), run_stub, gu_state, aloud_msg) is True
    assert enqueued[-1][0] == "gu-ze" and enqueued[-1][1]["overheard"] is True and enqueued[-1][2] is False
    # Within 5-minute cooldown -> throttled (prevents broadcast storm)
    assert await store._event_task(FakeJobSession(last_overheard=aloud_msg.sim_time_ms - 1000), run_stub, gu_state, aloud_msg) is False
    # Moving or hosting peer -> skipped
    moving_state = SimpleNamespace(agent_id="gu-ze", action_id="act-m", action_type="MOVE", action_payload={}, state={}, plan={})
    host_state = SimpleNamespace(agent_id="gu-ze", action_id="act-h", action_type="JOIN_ACTIVITY", action_payload={"activity_role": "host"}, state={}, plan={})
    assert await store._event_task(FakeJobSession(), run_stub, moving_state, aloud_msg) is False
    assert await store._event_task(FakeJobSession(), run_stub, host_state, aloud_msg) is False
