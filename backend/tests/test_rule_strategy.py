"""Rule strategy decisions and the contract's task/proposal key derivations."""
import pytest

from app.domain.decisions import ActionProposal, ActionType, DecisionContext, ScheduleItem
from app.domain.strategies import (
    driving_schedule_id, event_task_key, next_evaluation_at_sim_time_ms,
    pending_schedule_items, proposal_request_id, RuleDecisionStrategy, wake_task_key,
)


def context(**changes) -> DecisionContext:
    return DecisionContext.model_validate({
        "run_id": "run-1", "agent_id": "agent-chen", "run_epoch": 0,
        "agent_plan_version": 0, "visible_facts": [], "model_allowed": False,
        "sim_time_ms": 5000, "context_event_seq": 3, "location_id": "teaching-building",
        "schedule": [
            {"schedule_id": "s-1", "at_sim_time_ms": 5000, "target_location_id": "activity-room"},
            {"schedule_id": "s-2", "at_sim_time_ms": 20000, "target_location_id": "library"},
        ],
        "known_locations": [
            {"location_id": "teaching-building", "name": "教学楼", "position": {"x": 100, "y": 100}},
            {"location_id": "activity-room", "name": "活动室", "position": {"x": 600, "y": 100}},
        ],
        **changes,
    })


@pytest.mark.asyncio
async def test_due_schedule_at_another_location_proposes_move():
    proposal = await RuleDecisionStrategy().decide(context())
    assert proposal == ActionProposal(
        agent_id="agent-chen", action=ActionType.MOVE, target="activity-room",
        source="rule", summary="按日程前往活动室",
    )


@pytest.mark.asyncio
async def test_schedule_not_due_yet_proposes_wait():
    proposal = await RuleDecisionStrategy().decide(context(sim_time_ms=1000))
    assert proposal.action is ActionType.WAIT
    assert proposal.target is None and proposal.source == "rule"
    assert "日程未到" in proposal.summary


@pytest.mark.asyncio
async def test_due_schedule_already_at_target_proposes_wait():
    proposal = await RuleDecisionStrategy().decide(context(location_id="activity-room"))
    assert proposal.action is ActionType.WAIT and proposal.target is None


@pytest.mark.asyncio
async def test_no_remaining_schedule_proposes_wait_without_self_trigger():
    proposal = await RuleDecisionStrategy().decide(context(schedule=(), completed_schedule_ids=()))
    assert proposal.action is ActionType.WAIT and "无待办日程" in proposal.summary


@pytest.mark.asyncio
async def test_completed_items_are_skipped_and_next_drives():
    proposal = await RuleDecisionStrategy().decide(context(
        sim_time_ms=20000, completed_schedule_ids=("s-1",),
    ))
    assert proposal.action is ActionType.MOVE and proposal.target == "library"


@pytest.mark.asyncio
async def test_active_action_defensively_waits_instead_of_racing():
    proposal = await RuleDecisionStrategy().decide(context(current_action={
        "action_id": "act-1", "type": "MOVE", "from_location_id": "teaching-building",
        "to_location_id": "activity-room", "segments": [], "started_at_ms": 5000, "ends_at_ms": 15000,
    }))
    assert proposal.action is ActionType.WAIT and "进行中" in proposal.summary


def test_old_callers_keep_working_with_w1_context_fields():
    legacy = DecisionContext.model_validate({
        "run_id": "run-1", "agent_id": "agent-1", "run_epoch": 0,
        "agent_plan_version": 0, "visible_facts": ["一条通知"], "model_allowed": True,
    })
    assert legacy.schedule == () and legacy.location_id is None
    assert legacy.sim_time_ms == 0 and legacy.completed_schedule_ids == ()


def test_pending_items_are_ordered_by_time_then_schedule_id():
    result = pending_schedule_items(context(schedule=[
        {"schedule_id": "s-b", "at_sim_time_ms": 200, "target_location_id": "library"},
        {"schedule_id": "s-a", "at_sim_time_ms": 200, "target_location_id": "library"},
        {"schedule_id": "s-c", "at_sim_time_ms": 100, "target_location_id": "library"},
    ]))
    assert [item.schedule_id for item in result] == ["s-c", "s-a", "s-b"]


def test_driving_schedule_id_is_earliest_unfinished():
    assert driving_schedule_id(context()) == "s-1"
    assert driving_schedule_id(context(schedule=())) is None
    assert driving_schedule_id(context(completed_schedule_ids=("s-1", "s-2"))) is None


def test_next_evaluation_tracks_rule_outcomes():
    move = ActionProposal(agent_id="agent-chen", action=ActionType.MOVE,
                          target="activity-room", source="rule", summary="前往")
    not_due = ActionProposal(agent_id="agent-chen", action=ActionType.WAIT,
                             target=None, source="rule", summary="未到")
    at_target = ActionProposal(agent_id="agent-chen", action=ActionType.WAIT,
                               target=None, source="rule", summary="已到")
    empty = context(schedule=())
    assert next_evaluation_at_sim_time_ms(context(), move) == 5000
    assert next_evaluation_at_sim_time_ms(context(sim_time_ms=1000), not_due) == 5000
    assert next_evaluation_at_sim_time_ms(context(location_id="activity-room"), at_target) == 20000
    assert next_evaluation_at_sim_time_ms(empty, not_due) is None


def test_task_keys_follow_contract_sha256_compact_json():
    key = event_task_key("evt-1", "agent-1")
    assert key.startswith("event:") and len(key) == len("event:") + 64
    assert event_task_key("evt-1", "agent-1") == key
    assert event_task_key("evt-2", "agent-1") != key

    wake = wake_task_key("run-1", 0, "agent-1", 3, 5000)
    assert wake.startswith("wake:") and len(wake) <= 128
    assert wake_task_key("run-1", 1, "agent-1", 3, 5000) != wake


def test_proposal_request_id_is_stable_per_job():
    assert proposal_request_id("job-abc") == "proposal:job-abc"
    assert len(proposal_request_id("job-" + "a" * 32)) <= 128
