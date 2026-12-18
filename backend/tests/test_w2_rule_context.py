"""The rule context exposes typed own-state/public-map input without SDK types."""
import pytest
from pydantic import ValidationError

from app.simulation.decisions import DecisionContext
from app.simulation.rule_context import CurrentMoveAction, W2RuleContext


def base_context():
    return dict(run_id="run", agent_id="agent", run_epoch=0, agent_plan_version=0,
                visible_facts=("本人观察到的通知",), model_allowed=False)


def test_w2_context_keeps_old_base_fields_and_serializes_plain_rule_data():
    context = W2RuleContext(**base_context(), sim_time_ms=5000, context_event_seq=3,
                            schedule=[{"schedule_id": "self-1", "at_sim_time_ms": 5000,
                                       "target_location_id": "activity-room"}],
                            known_locations=[{"location_id": "library", "name": "图书馆",
                                              "position": {"x": 350, "y": 100}}])
    assert isinstance(context, DecisionContext)
    assert context.schedule[0].schedule_id == "self-1"
    assert context.model_dump(mode="json")["known_locations"][0]["position"] == {"x": 350.0, "y": 100.0}
    with pytest.raises(ValidationError):
        context.sim_time_ms = 6000


def test_context_rejects_uncontracted_world_log_and_negative_versions():
    with pytest.raises(ValidationError):
        W2RuleContext(**base_context(), world_log=[])
    with pytest.raises(ValidationError):
        W2RuleContext(**base_context(), context_event_seq=-1)


def test_current_move_requires_real_segments_matching_simulation_duration():
    action = dict(action_id="action", from_location_id="a", to_location_id="b",
                  segments=[{"route_id": "ab", "path": [{"x": 0, "y": 0}, {"x": 1, "y": 1}],
                             "duration_ms": 10000}], started_at_ms=5000, ends_at_ms=15000)
    assert CurrentMoveAction(**action).type == "MOVE"
    with pytest.raises(ValidationError):
        CurrentMoveAction(**{**action, "ends_at_ms": 14999})
    with pytest.raises(ValidationError):
        CurrentMoveAction(**{**action, "segments": []})
