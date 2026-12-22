import asyncio
import json
import os
from uuid import uuid4

import pytest

from app.application.decision_service import DecisionService
from app.cognition.llm_strategy import LLMDecisionStrategy
from app.infrastructure.postgres.models import AgentState, Run
from app.infrastructure.postgres.repositories import rejection_timing
from app.infrastructure.postgres.rule_jobs import DEFAULT_ACTION_TAIL_GUARD_MS, _action_ending_soon
from app.infrastructure.redis.diagnostics import LIMIT, OutputSamples
from test_stage7_host_speech import Mock, timer
from test_stage7_time_routine import context


class Audit(Mock):
    async def mark_invalid_output(self, call_id, code, *, diagnostic, sample):
        self.invalid.append((code, diagnostic, sample))


@pytest.mark.parametrize("output,detail,kind", [
    ({"action": "MOVE", "target": "x"}, "move_already_here", "here"),
    ({"action": "MOVE", "target": "图书馆"}, "move_target_unavailable", "location_name"),
    ({"action": "MOVE", "target": ["private"]}, "target_type", None),
    ({"action": "TALK", "target": "private"}, "talk_target_unavailable", "unknown"),
    ({"action": "WAIT", "target": "x"}, "wait_has_target", "here"),
    ({"action": "WAIT", "message": "private"}, "unexpected_message", None),
    ({"action": "JOIN_ACTIVITY"}, "join_missing_target", None),
    ({"action": "JOIN_ACTIVITY", "target": "x"}, "join_unknown_activity", "here"),
])
async def test_decision_error_detail_and_allowlist(output, detail, kind, caplog):
    output.update({"private_key": "private", "activity_description": "private", "emoji": "private"})
    audit = Audit(json.dumps(output))
    proposal = await audit.decide(context(location_id="x", planning_attempts=4, trigger_event_type="AgentArrived"))
    assert proposal.source == "rule" and len(audit.calls) == 1
    (code, info, sample), = audit.invalid
    assert code.startswith("invalid_model_output.") and info["detail"] == detail
    assert info.get("target_kind") == kind and info["trigger"] == "AgentArrived"
    assert sample["action"] == output["action"]
    if kind == "location_name":
        assert sample["target"] == "图书馆"
    assert "private" not in json.dumps(audit.invalid) + caplog.text


async def test_plan_and_decision_do_not_overwrite_each_other():
    audit = Audit("non-JSON private text")
    result = await audit.decide(context())
    assert result.source == "rule" and len(audit.calls) == 2
    assert [(info["phase"], sample) for _, info, sample in audit.invalid] == [
        ("plan", None), ("decision", None)]
    assert "private" not in json.dumps(audit.invalid)


async def test_invalid_json_exposes_position_only():
    audit = Audit('{"message": "private",\n}')
    await audit.decide(timer())
    (_, info, sample), = audit.invalid
    assert info["json_error"] == {"line": 2, "column": 1}
    assert sample is None and "private" not in json.dumps(info)
    duplicate = Audit('{"message":"private","message":"second"}')
    await duplicate.decide(timer())
    assert duplicate.invalid[0][2] is None


async def test_speech_and_failure_isolation():
    audit = Audit('{"message":["private"]}')
    result = await audit.decide(timer())
    assert result.speech_outcome == "invalid_model_output.speech_field"
    assert audit.invalid[0][1]["phase"] == "speech" and "private" not in json.dumps(audit.invalid)
    valid = Audit('{"message":null}')
    assert (await valid.decide(timer())).speech_outcome == "silent" and not valid.invalid

    async def broken(*args, **kwargs):
        raise ConnectionError

    audit.mark_invalid_output = broken
    service = DecisionService(LLMDecisionStrategy(audit), budget=audit)
    assert await service.decide(timer(), job_id="job") == result
    assert len(audit.requests) == 2


@pytest.mark.parametrize("current,changed", [(None, True), ("old", False), ("new", True)])
def test_deadline_crossed_before_or_after_completion(current, changed):
    ctx = {"sim_time_ms": 10404, "current_action": {"action_id": "old", "type": "MOVE", "ends_at_ms": 10492}}
    timing = rejection_timing(ctx, AgentState(action_id=current), 11837)
    assert timing["remaining_at_observation_ms"] == 88
    assert timing["remaining_at_rejection_ms"] == -1345 and timing["elapsed_ms"] == 1433
    assert timing["action_changed"] is changed
    assert rejection_timing({}, AgentState(), 0)["remaining_at_rejection_ms"] is None


@pytest.mark.parametrize(
    "action_type,remaining_ms,mode,has_clock,wake_reasons,source_type,guard_ms,expected",
    [
        ("MOVE", 860, "hybrid", True, ("schedule",), "ScheduleDue", DEFAULT_ACTION_TAIL_GUARD_MS, True),
        ("WAIT", 2000, "hybrid", True, ("schedule",), "ScheduleDue", DEFAULT_ACTION_TAIL_GUARD_MS, True),
        ("JOIN_ACTIVITY", 1200, "hybrid", True, ("schedule",), "ScheduleDue", DEFAULT_ACTION_TAIL_GUARD_MS, True),
        ("MOVE", 2001, "hybrid", True, ("schedule",), "ScheduleDue", DEFAULT_ACTION_TAIL_GUARD_MS, False),
        ("WAIT", 1000, "hybrid", True, ("schedule",), "ActionStarted", DEFAULT_ACTION_TAIL_GUARD_MS, True),
        ("WAIT", 1000, "hybrid", True, ("schedule",), "MessageDelivered", DEFAULT_ACTION_TAIL_GUARD_MS, False),
        ("JOIN_ACTIVITY", 1000, "hybrid", True, ("speech:lecture",), "Reevaluation", DEFAULT_ACTION_TAIL_GUARD_MS, False),
        ("TALK", 500, "hybrid", True, ("schedule",), "ScheduleDue", DEFAULT_ACTION_TAIL_GUARD_MS, False),
        ("MOVE", 500, "rule", True, ("schedule",), "ScheduleDue", DEFAULT_ACTION_TAIL_GUARD_MS, False),
        ("MOVE", 500, "hybrid", False, ("schedule",), "ScheduleDue", DEFAULT_ACTION_TAIL_GUARD_MS, False),
        ("MOVE", 500, "hybrid", True, ("schedule",), "ScheduleDue", 0, False),
    ],
)
def test_action_tail_guard_boundaries(
    action_type, remaining_ms, mode, has_clock, wake_reasons, source_type, guard_ms, expected,
):
    run = Run(
        run_id="run-1",
        sim_time_ms=10_000,
        config_snapshot={
            "schema_version": 3,
            "simulation_mode": mode,
            **({"campus_clock": {"start_at": "2026-09-07T06:00", "time_multiplier": 60}} if has_clock else {}),
        },
    )
    actor = AgentState(
        run_id="run-1",
        agent_id="a1",
        action_id="act-1",
        action_type=action_type,
        action_ends_at_ms=10_000 + remaining_ms,
    )
    assert _action_ending_soon(
        actor, run, guard_ms, wake_reasons=wake_reasons, source_type=source_type,
    ) is expected
    idle = AgentState(run_id="run-1", agent_id="a1", action_id=None, action_ends_at_ms=None)
    assert _action_ending_soon(idle, run, guard_ms, wake_reasons=wake_reasons, source_type=source_type) is False


@pytest.mark.skipif(os.getenv("RUN_REDIS_TESTS") != "1", reason="requires isolated Redis")
async def test_capture_disabled_bounded_and_scoped():
    from redis.asyncio import Redis
    from app.config import Settings

    redis = Redis.from_url(Settings().redis_url.get_secret_value(), decode_responses=True)
    samples = OutputSamples(redis)
    rid = "test-" + uuid4().hex
    try:
        await samples.add(rid, "disabled", {})
        assert not await redis.exists(samples._key(rid))
        assert 0 < await samples.enable(rid) <= 1800
        await redis.expire(samples._key(rid), 60)
        await asyncio.gather(*(samples.add(rid, str(i), {"action": "WAIT"}) for i in range(30)))
        assert 0 < await samples.enable(rid) <= 60
        rows = (await samples.read(rid))["samples"]
        assert len(rows) == LIMIT and len({r["call_id"] for r in rows}) == LIMIT
        assert not (await samples.read(rid + "-other"))["samples"]
        await redis.pexpire(samples._key(rid), 1)
        await asyncio.sleep(0.02)
        await samples.add(rid, "expired", {})
        assert not await redis.exists(samples._key(rid))
        await samples.enable(rid)
        await samples.clear(rid)
        await samples.add(rid, "late", {})
        assert not await redis.exists(samples._key(rid))
    finally:
        await samples.clear(rid)
        await redis.aclose()
