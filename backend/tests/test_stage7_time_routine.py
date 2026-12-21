"""Phase 1 deterministic, accelerated two-day world and zero-LLM tests."""
from collections import Counter, defaultdict
from datetime import timedelta
import json

import pytest
from pydantic import ValidationError

from app.application.decision_service import DecisionService, _needs_batch_plan
from app.cognition.llm_strategy import LLMDecisionStrategy
from app.cognition.memory import CandidateMemory, MemoryRetriever
from app.cognition.perception import PerceptionService
from app.cognition.prompts import build_decision_request, build_plan_request, parse_llm_decision, parse_llm_plan
from app.domain.campus_clock import CampusClock, clock_for, routine_view, sleeping
from app.domain.campus_world import CampusWorld, apply_schedule_updates_to_items, next_evaluation
from app.domain.commands import (
    CompleteActionCommand, PauseRunCommand, ProposeActionCommand, PublishNoticeCommand, ResumeRunCommand,
    StartRunCommand, ValidateConfigCommand,
)
from app.domain.decisions import ActionProposal, DecisionContext, KnownLocation, RuleScheduleItem, ScheduleUpdate
from app.domain.events import DomainEvent, EventType
from app.domain.replay_projector import ReplayWorldState
from app.domain.strategies import RuleDecisionStrategy
from app.infrastructure.postgres.observations import experience_row
from app.ports.model_gateway import InvalidModelOutput, ModelResponse
from test_stage6_tsinghua_map import _make_world


@pytest.mark.parametrize("factor", [1, 30, 60, 90, 120, 77])
@pytest.mark.parametrize("start", ["2026-12-31T23:59", "2028-02-28T23:59", "2026-09-07T03:59"])
def test_calendar(start, factor):
    clock = CampusClock(start_at=start, time_multiplier=factor)
    for minutes in [1, 60, 1440, 525600]:
        ms = clock.duration(minutes)
        assert (ms-1)*factor < minutes*60000 <= ms*factor
        expected = (clock.now(0) + timedelta(minutes=minutes)).isoformat(timespec="minutes")
        assert clock.at(expected) == ms
        assert clock.format(ms) == expected
    assert (clock.cycle(0) != clock.cycle(clock.duration(1))) == start.endswith("03:59")
    with pytest.raises(ValidationError):
        clock.time_multiplier = 2


def context(**changes):
    data = dict(run_id="test", agent_id="li-mu", run_epoch=1, agent_plan_version=0,
                visible_facts=(), model_allowed=True, campus_clock=CampusClock(), simulation_mode="hybrid",
                max_output_tokens_per_call=2048, max_input_tokens_per_call=8000,
                known_locations=(KnownLocation(location_id="x", name="图书馆", position={"x": 0, "y": 0}),))
    return DecisionContext(**{**data, **changes})


def test_planner_limits_and_clock():
    ctx = context()
    assert _needs_batch_plan(ctx)
    assert build_plan_request(ctx).max_output_tokens == 2048
    assert build_decision_request(ctx).max_output_tokens == 768
    assert "星期一" in build_plan_request(ctx).prompt
    later = RuleScheduleItem(schedule_id="a", target_location_id="x", at_sim_time_ms=86400000)
    assert _needs_batch_plan(context(daily_plan_done=True, schedule=(later,)))
    assert not _needs_batch_plan(context(planning_attempts=4))
    assert not _needs_batch_plan(context(planning_ready_at=100))
    assert _needs_batch_plan(context(sim_time_ms=15*60000, daily_plan_done=True))
    items = [{"target_location_id": "x", "at": "wrong"}] + [
        {"target_location_id": "x", "after_minutes": 6000+i} for i in range(23)]
    plan = parse_llm_plan(json.dumps({"schedule_items": items}), ctx)
    assert len(plan) == 20 and plan[0].at_sim_time_ms == 6000000
    assert parse_llm_plan('{"schedule_items":[]}', ctx) == ()
    old = [dict(schedule_id=str(i), at_sim_time_ms=i*100, target_location_id="x") for i in range(63)]
    merged = apply_schedule_updates_to_items(old, plan, sim_time_ms=100, open_location_ids={"x"}, campus=True)
    assert len(merged) == 64 and merged[-1]["at_sim_time_ms"] == 6000000
    assert {str(i) for i in range(63)} <= {i["schedule_id"] for i in merged}
    adjust = parse_llm_decision(json.dumps({"action": "WAIT", "schedule_updates": [
        {"op": "add", "target_location_id": "x", "after_minutes": i+1} for i in range(20)]}), ctx).proposal
    assert len(adjust.schedule_updates) == 10 and adjust.duration_ms == 30000
    assert next_evaluation({"a": 100, "b": 100, "c": 200}) == (100, ["a", "b"])


@pytest.mark.parametrize("extra", [{}, {"until": "yesterday"}, {"until": "2026-09-07T06:00"},
                                  {"duration_minutes": 1441}, {"duration_minutes": True},
                                  {"until": "2026-09-07T07:00", "duration_minutes": 60},
                                  {"activity_kind": "nap"}, {"continue_current": True}])
def test_invalid_sleep(extra):
    with pytest.raises(InvalidModelOutput):
        parse_llm_decision(json.dumps({"action": "WAIT", "activity_kind": "sleep", **extra}), context())


class World:
    def __init__(self, factor=60, hybrid=True):
        self.world, self.cfg = _make_world("tsinghua17_hybrid" if hybrid else "tsinghua17")
        self.cfg["campus_clock"]["time_multiplier"] = factor
        self.clock = clock_for(self.cfg)
        self.fold = ReplayWorldState.from_config_snapshot(self.world.run_id, self.cfg)
        self.memories = []
        self.send(ValidateConfigCommand)
        self.send(StartRunCommand)

    def send(self, cls, **kwargs):
        world = self.world
        cmd = cls(command_id=f"test-{world.last_seq}", run_id=world.run_id, **kwargs)
        return self.apply(cmd.execute(world))

    def apply(self, drafts):
        events = []
        for draft in drafts:
            self.world.last_seq += 1
            seq = self.world.last_seq
            event = DomainEvent(**draft.model_dump(), seq=seq, event_id=f"e-{seq}")
            self.fold.apply_event(event)
            events.append(event)
            if row := experience_row(self.cfg, event):
                self.memories.append(row)
        return events

    def propose(self, proposal):
        w = self.world
        a = w.agents[proposal.agent_id]
        rev = [(proposal.target, w.locations[proposal.target].resource_version)] if proposal.target in w.locations else []
        return self.send(ProposeActionCommand, proposal=proposal, run_epoch=w.run_epoch,
                         expires_at_sim_time_ms=w.sim_time_ms+60000, resource_revisions=tuple(rev),
                         agent_plan_version=a.plan_version)

    def advance(self, ms):
        assert self.world.advance_time(ms)
        self.apply(self.world.consume_clock_events())

    def finish(self, actor):
        return self.send(CompleteActionCommand, agent_id=actor.agent_id, action_id=actor.action_id,
                         run_epoch=self.world.run_epoch, agent_plan_version=actor.plan_version,
                         due_sim_time_ms=actor.action_ends_at_ms)


def waiting(**changes):
    return ActionProposal(**{**dict(agent_id="li-mu", action="WAIT", source="model", target=None,
                                    summary="停留", duration_ms=30000), **changes})


def test_sleep_isolation_continuation_and_replay():
    sim = World()
    w = sim.world
    a = w.agents["li-mu"]
    sim.propose(waiting(activity_kind="study"))
    old = (a.action_id, a.plan_version, a.action_started_at_ms, a.action_ends_at_ms)
    change = ScheduleUpdate(op="add", schedule_id="later", target_location_id=a.location_id, at_sim_time_ms=60000)
    ev = sim.propose(waiting(continue_current=a.action_id, duration_ms=None, schedule_updates=[change]))
    assert len(ev) == 1 and old == (a.action_id, a.plan_version, a.action_started_at_ms, a.action_ends_at_ms)
    sim.advance(2000)
    sim.propose(waiting(activity_kind="sleep", until_sim_time_ms=480000, duration_ms=None))
    assert "中断" in sim.memories[0]["content"]
    assert sleeping(a) and routine_view(a)["expected_wake_at_sim_time_ms"] == 480000
    assert sleeping(sim.fold.agents[a.agent_id])
    assert a.plan["next_evaluation_at_sim_time_ms"] is None
    notice, = sim.send(PublishNoticeCommand, content="外部信息", recipient_agent_ids=["li-mu"])
    assert not PerceptionService().visible_agents(notice)
    assert notice.payload["recipient_agent_ids"] == ("li-mu",)
    talk = waiting(agent_id="wang-yue", action="TALK", target="li-mu", message="你好", duration_ms=None)
    cmd = ProposeActionCommand(command_id="talk", run_id=w.run_id, proposal=talk, resource_revisions=(),
                               agent_plan_version=0, run_epoch=w.run_epoch, expires_at_sim_time_ms=4000)
    assert w.validate(cmd).reason == "target_busy"
    sim.send(PauseRunCommand)
    assert not w.advance_time(500000)
    sim.send(ResumeRunCommand)
    sim.advance(478000)
    sim.finish(a)
    assert not sleeping(a)
    assert sim.fold.agents[a.agent_id].plan["sleep_through_seq"] == a.plan["sleep_through_seq"]
    assert sim.memories[-1]["importance"] == 5
    assert not PerceptionService().visible_agents(notice)
    assert a.plan["dynamic_schedule"][0]["schedule_id"] == "later"
    sim.propose(waiting(activity_kind="meal"))
    assert a.plan["superseded_schedule_ids"] == ["later"]
    assert sim.fold.agents[a.agent_id].plan["dynamic_schedule"] == a.plan["dynamic_schedule"] == []
    assert sim.fold.agents[a.agent_id].plan_version == a.plan_version
    sim.advance(30000)
    sim.finish(a)
    assert [r["topics"][1] for r in sim.memories] == ["study", "sleep", "meal"]

@pytest.mark.asyncio
@pytest.mark.parametrize("factor", [60, 120])
async def test_two_days_seventeen_agents(factor):
    sim = World(factor, hybrid=False)
    w = sim.world
    clock = sim.clock
    rules = RuleDecisionStrategy()
    profiles = {p["agent_id"]: p for p in sim.cfg["agents"]}
    locations = tuple(KnownLocation(location_id=p["location_id"], name=p["name"], position=p["position"])
                      for p in sim.cfg["locations"])
    assert len(profiles) == 17 and all(not p["schedule"] for p in profiles.values())
    assert w._grid_manifest().ms_per_tile == 160
    assert not any((a.position["tile_x"], a.position["tile_y"]) == (80, 7) for a in w.agents.values())
    restarted = False
    for _ in range(2000):
        for a in w.agents.values():
            if a.action_id and a.action_ends_at_ms <= w.sim_time_ms:
                sim.finish(a)
            if a.action_id:
                continue
            ctx = context(agent_id=a.agent_id, simulation_mode="rule", model_allowed=False, seed=sim.cfg["seed"],
                          location_id=a.location_id, initial_location_id=profiles[a.agent_id]["initial_location_id"],
                          sim_time_ms=w.sim_time_ms, campus_clock=clock, map_id=sim.cfg["map_id"],
                          tile=w._agent_arena_and_tile(a)[1], known_locations=locations,
                          last_routine_step=a.plan.get("last_routine_step"))
            sim.propose(await rules.decide(ctx))
            assert a.action_id and a.action_ends_at_ms > w.sim_time_ms
        if not restarted and all(sleeping(a) for a in w.agents.values()):
            sim.send(PauseRunCommand)
            sim.world = w = CampusWorld.from_memento(w.create_memento(), read_only=False, config_snapshot=sim.cfg)
            assert all(sleeping(a) for a in w.agents.values())
            sim.send(ResumeRunCommand)
            restarted = True
        if w.sim_time_ms >= clock.duration(2*1440+21):
            break
        sim.advance(min(a.action_ends_at_ms for a in w.agents.values()) - w.sim_time_ms)
    else:
        pytest.fail("rule loop did not make progress")
    counts = defaultdict(Counter)
    for row in sim.memories:
        counts[row["agent_id"]][row["topics"][1]] += 1
    assert restarted and len(counts) == 17
    for aid, c in counts.items():
        assert c["sleep"] == 2 and c["meal"] == 6, (aid, c)
        assert c["wash"] >= 4 and c["MOVE"] > 0 and c["work"] + c["study"] == 4, (aid, c)
        assert sim.fold.agents[aid].current_action() == w.agents[aid].current_action()


@pytest.mark.asyncio
async def test_recent_and_trigger():
    candidates = [CandidateMemory(str(i), str(i), i, i, str(i), 0 if i > 14 else 10, ("experience",))
                  for i in range(20)]
    memories = await MemoryRetriever().retrieve(run_id="test", agent_id="a", sim_time_ms=123, query_text="",
        candidates=candidates, trigger_event_id="0", campus_day_ms=1440000)
    ids = [m.memory_id for m in memories]
    assert ids[:4] == ["19", "18", "17", "16"]
    assert len(set(ids)) == 12 and "0" in ids


@pytest.mark.asyncio
async def test_invalid_output_and_recovery():
    class Fake:
        requests = 0

        async def generate(self, request):
            self.requests += 1
            return ModelResponse(text='{"action":"WAIT","activity_kind":"sleep"}', input_tokens=3, output_tokens=1)

    gateway = Fake()
    service = DecisionService(LLMDecisionStrategy(gateway))
    ctx = context(planning_attempts=4)
    transient = await service.decide(ctx)
    assert transient.source == "rule" and transient.until_sim_time_ms == 10000
    assert gateway.requests == 1
    fallback = await service.decide(context(consecutive_failures=3, probe_at=60000))
    assert gateway.requests == 1 and fallback.routine_step
    await service.decide(context(consecutive_failures=3, probe_at=60000, sim_time_ms=60000))
    assert gateway.requests == 2


@pytest.mark.asyncio
async def test_http_guard_counts_format_fallback_and_blocks_retries():
    import httpx
    from app.infrastructure.providers.model import OpenAICompatibleProviderAdapter
    from app.ports.model_gateway import ModelRequest, ModelUnavailable

    sent = []

    def unsupported(req):
        sent.append(json.loads(req.content))
        return httpx.Response(400, text="response_format unsupported")

    async with httpx.AsyncClient(transport=httpx.MockTransport(unsupported)) as client:
        adapter = OpenAICompatibleProviderAdapter(
            base_url="https://api.deepseek.com", model="deepseek-flash", api_key="",
            client=client, max_http_requests=1,
        )
        for _ in range(2):
            with pytest.raises(ModelUnavailable, match="HTTP request guard"):
                await adapter.generate(ModelRequest(prompt="test", max_output_tokens=10))
        assert adapter.http_requests == len(sent) == 1
        assert sent[0]["thinking"] == {"type": "disabled"} and adapter.blocked


def test_obsolete_action_and_expired_deadline_are_rejected():
    sim = World()
    a = sim.world.agents["li-mu"]
    sim.propose(waiting(duration_ms=1000))
    action_id = a.action_id
    sim.advance(1000)
    sim.finish(a)
    cmd = ProposeActionCommand(command_id="late", run_id=sim.world.run_id,
                               proposal=waiting(until_sim_time_ms=1000, duration_ms=None),
                               agent_plan_version=a.plan_version, resource_revisions=(),
                               expires_at_sim_time_ms=60000, run_epoch=sim.world.run_epoch)
    assert sim.world._proposal_error(cmd) == "proposal_expired"
    assert sim.world._proposal_error(cmd.model_copy(update={
        "proposal": waiting(), "observed_action_id": action_id,
    })) == "stale_plan"
    assert a.action_id is None and len(sim.memories) == 1


def test_invalid_plan_distinguished_from_voluntary_empty():
    assert parse_llm_plan('{"schedule_items":[]}', context()) == ()
    with pytest.raises(InvalidModelOutput):
        parse_llm_plan('{"schedule_items":[{"at":"invalid","target_location_id":"x"}]}', context())


def test_join_caps_end_and_records_experience_and_talk_limits():
    sim = World()
    w = sim.world
    a = w.agents["li-mu"]
    other = w.agents["wang-yue"]
    sim.propose(waiting(action="TALK", target=other.agent_id, duration_ms=None, message="好"*160,
                        end_conversation=False))
    assert a.action_ends_at_ms == 1500 and a.state["active_conversation"]["locked_until_ms"] == 26500
    sim.advance(1500)
    sim.finish(a)
    assert sim.memories[-1]["topics"] == ["experience", "TALK"]
    assert "好" not in sim.memories[-1]["content"]
    sim.propose(waiting(action="TALK", agent_id=other.agent_id, target=a.agent_id, message="再见",
                        duration_ms=None, end_conversation=True))
    sim.advance(1500)
    sim.finish(other)
    sim.propose(waiting(action="MOVE", target="auditorium-stage", duration_ms=None))
    sim.advance(a.action_ends_at_ms-w.sim_time_ms)
    sim.finish(a)
    sim.advance(269000-w.sim_time_ms)
    # Exercise the historical, untyped Phase 1 activity contract.
    for key in ("activity_type", "host_agent_id", "participant_location_ids", "description"):
        sim.cfg["activities"][0].pop(key, None)
    join = waiting(action="JOIN_ACTIVITY", target="tsinghua-lecture", duration_ms=30000)
    sim.propose(join)
    assert a.action_ends_at_ms == 270000
    sim.advance(1000)
    sim.finish(a)
    assert sim.memories[-1]["topics"] == ["experience", "JOIN_ACTIVITY"]
    cmd = ProposeActionCommand(command_id="expired", run_id=w.run_id, proposal=join, resource_revisions=(),
                               agent_plan_version=a.plan_version, run_epoch=w.run_epoch, expires_at_sim_time_ms=300000)
    assert w.validate(cmd).reason == "invalid_target"
