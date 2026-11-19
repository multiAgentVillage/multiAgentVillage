from copy import deepcopy
from types import SimpleNamespace

import pytest

from app.application.workbench import MoveView
from app.application.workbench_projection import interpolate, project_agent
from app.infrastructure.postgres.workbench import command_receipt


def fixture():
    snapshot = {"schema_version": 2, "agents": [{"agent_id": "a", "name": "陈宇", "schedule": [
        {"schedule_id": "done", "at_sim_time_ms": 0, "target_location_id": "library"},
        {"schedule_id": "next", "at_sim_time_ms": 5000, "target_location_id": "activity-room"},
    ]}]}
    row = SimpleNamespace(agent_id="a", location_id="teaching-building", position={"x": 100, "y": 100},
                          plan_version=2, plan={"completed_schedule_ids": ["done"], "last_decision": {"summary": "前往活动室", "source": "rule"}},
                          action_id="move-1", action_type="MOVE", action_started_at_ms=5000, action_ends_at_ms=15000,
                          action_payload={"from_location_id": "teaching-building", "to_location_id": "activity-room", "segments": [
                              {"route_id": "teaching-activity", "path": [{"x": 100, "y": 100}, {"x": 350, "y": 60}, {"x": 600, "y": 100}], "duration_ms": 10000},
                          ]})
    return row, snapshot


def test_projection_uses_snapshot_and_authoritative_clock_without_mutating_state():
    row, snapshot = fixture()
    before = deepcopy(row.__dict__)
    view = project_agent(row, snapshot, 9000, {"teaching-building": "教学楼"})
    assert view.name == "陈宇" and view.current_goal == "activity-room"
    assert view.location_name == "教学楼"  # moving still has its origin location
    assert view.position.x == pytest.approx(300) and view.position.y == pytest.approx(68)
    assert view.action.started_at_ms == 5000
    assert row.__dict__ == before
    assert project_agent(row, snapshot, 9000, {}).position == view.position


def test_legacy_projection_retains_own_position_and_has_no_w2_action():
    row, snapshot = fixture(); snapshot["schema_version"] = 1
    view = project_agent(row, snapshot, 9000, {})
    assert view.action is None and view.position.x == 100 and view.current_goal is None


def test_multi_segment_motion_uses_durations_and_clamps_at_destination():
    action = MoveView(action_id="a", from_location_id="from", to_location_id="to", started_at_ms=0, ends_at_ms=4000, segments=[
        {"route_id": "one", "duration_ms": 1000, "path": [{"x": 0, "y": 0}, {"x": 100, "y": 0}]},
        {"route_id": "two", "duration_ms": 3000, "path": [{"x": 100, "y": 0}, {"x": 100, "y": 100}]},
    ])
    assert interpolate(action, 2500).y == 50
    assert interpolate(action, 9000).y == 100
    assert interpolate(action, -10).x == 0


def test_receipt_keeps_all_direct_result_event_ids_and_noop_without_event():
    row = SimpleNamespace(command_id="c", status="applied", result_event_id="first", rejection_reason=None)
    assert command_receipt(row, ("first", "second")).result_event_ids == ("first", "second")
    row.rejection_reason = "already_paused"
    assert command_receipt(row, ()).result_event_ids == ()
