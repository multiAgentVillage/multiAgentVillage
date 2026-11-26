import pytest

from app.application.decision_service import DecisionService
from app.domain.decisions import DecisionContext
from app.infrastructure.postgres.rule_jobs import task_key


@pytest.mark.parametrize(
    "sim_time,location,completed,action,target",
    [
        (0, "teaching-building", (), "WAIT", None),
        (4999, "teaching-building", (), "WAIT", None),
        (5000, "teaching-building", (), "MOVE", "activity-room"),
        (5000, "activity-room", (), "WAIT", None),
        (10000, "teaching-building", ("first",), "MOVE", "library"),
        (10000, "teaching-building", ("first", "second"), "WAIT", None),
    ],
)
async def test_rule_uses_earliest_incomplete_private_schedule(sim_time, location, completed, action, target):
    context = DecisionContext(
        run_id="run", agent_id="test-role", run_epoch=0, agent_plan_version=0,
        visible_facts=("无关通知",), model_allowed=False, sim_time_ms=sim_time, location_id=location,
        completed_schedule_ids=completed,
        schedule=[
            {"schedule_id": "second", "at_sim_time_ms": 10000, "target_location_id": "library"},
            {"schedule_id": "first", "at_sim_time_ms": 5000, "target_location_id": "activity-room"},
        ],
    )
    decision = await DecisionService().decide(context)
    assert decision.action == action and decision.target == target
    assert decision.agent_id == "test-role" and decision.source == "rule"
    assert decision.memory_refs == ()


def test_task_key_uses_canonical_utf8_json_and_fits_database():
    key = task_key("wake", "运行" * 64, 1, "角色", 2, 5000)
    assert len(key) == 69
    assert key == task_key("wake", "运行" * 64, 1, "角色", 2, 5000)
    assert key != task_key("wake", "运行" * 64, 1, "角色", 2, 5001)
