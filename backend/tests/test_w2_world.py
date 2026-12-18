"""W2 World invariants without persistence, messaging or wall-clock timing."""
from copy import deepcopy

import pytest

from app.simulation.campus_world import CampusWorld
from app.simulation.commands import (
    CompleteActionCommand, PauseRunCommand, ProposeActionCommand, ResumeRunCommand,
    StartRunCommand, StopRunCommand, ValidateConfigCommand,
)
from app.experiments.configuration import default_config
from app.simulation.errors import CommandRejected
from app.simulation.events import EventType
from app.simulation.movement import action_position, shortest_route
from app.simulation.run_states import Disposition, RunStatus
from app.simulation.world import AgentRuntime, ExecutionContext, LocationRuntime


def world(status=RunStatus.RUNNING):
    config = default_config()
    agents = {item["agent_id"]: AgentRuntime(
        agent_id=item["agent_id"], location_id=item["initial_location_id"],
        position=deepcopy(next(location["position"] for location in config["locations"]
                               if location["location_id"] == item["initial_location_id"])),
        plan={"completed_schedule_ids": []},
    ) for item in config["agents"]}
    locations = {item["location_id"]: LocationRuntime(
        location_id=item["location_id"], position=deepcopy(item["position"]),
    ) for item in config["locations"]}
    return CampusWorld("run", status, 0, 0, 0, tuple(agents), config,
                       agents, locations, has_started=status == RunStatus.RUNNING)


def control(cls, suffix="1"):
    return cls(command_id=f"control-{suffix}", run_id="run")


def proposal(current, agent_id="chen-yu", action="MOVE", **changes):
    agent = current.agents[agent_id]
    schedule = current._schedule(agent_id)
    item = schedule[0] if schedule else None
    values = {
        "command_id": "proposal-1", "run_id": "run", "run_epoch": current.run_epoch,
        "agent_plan_version": agent.plan_version,
        "resource_revisions": ((item["target_location_id"], 0),) if action == "MOVE" and item else (),
        "proposal": {"agent_id": agent_id, "action": action,
                     "target": item["target_location_id"] if action == "MOVE" and item else None,
                     "source": "rule", "summary": "执行日程", "memory_refs": []},
        "expires_at_sim_time_ms": current.sim_time_ms + 60000,
        "schedule_id": item["schedule_id"] if item else None,
    }
    return ProposeActionCommand.model_validate(values | changes)


def completion(current, agent_id="chen-yu"):
    agent = current.agents[agent_id]
    return CompleteActionCommand(
        command_id="complete-1", run_id="run", agent_id=agent_id,
        action_id=agent.action_id, run_epoch=current.run_epoch,
        agent_plan_version=agent.plan_version, due_sim_time_ms=agent.action_ends_at_ms,
    )


def test_full_lifecycle_and_noop_results_ten_times():
    current = world(RunStatus.DRAFT)
    assert control(ValidateConfigCommand).execute(current)[0].type == EventType.CONFIG_VALIDATED
    for index in range(10):
        assert control(ValidateConfigCommand, str(index)).execute(current) == ()
        assert current.result_reason == "already_ready"
    assert control(StartRunCommand).execute(current)[0].type == EventType.RUN_STARTED
    for cls, reason in ((StartRunCommand, "already_running"), (ResumeRunCommand, "already_running")):
        for index in range(10):
            assert control(cls, str(index)).execute(current) == ()
            assert current.result_reason == reason
    assert control(PauseRunCommand).execute(current)[0].type == EventType.RUN_PAUSED
    for index in range(10):
        assert control(PauseRunCommand, str(index)).execute(current) == ()
        assert current.result_reason == "already_paused"
    assert control(ResumeRunCommand).execute(current)[0].type == EventType.RUN_RESUMED
    assert control(StopRunCommand).execute(current)[0].type == EventType.RUN_STOPPED
    assert current.run_epoch == 1
    for index in range(10):
        assert control(StopRunCommand, str(index)).execute(current) == ()
        assert current.result_reason == "already_finished" and current.run_epoch == 1


@pytest.mark.parametrize("status", [RunStatus.DRAFT, RunStatus.READY, RunStatus.RUNNING, RunStatus.PAUSED])
def test_restart_recovers_all_unfinished_states_and_resumes_with_correct_event(status):
    current = world(status)
    before = current.sim_time_ms
    events = current.recover()
    assert current.status == RunStatus.PAUSED
    assert current.recovery_reason == "restart_recovery"
    assert current.sim_time_ms == before
    if status == RunStatus.PAUSED:
        assert events == ()
    else:
        assert events[0].payload["recovered_from"] == status.value
    assert current.recover() == ()
    (event,) = control(ResumeRunCommand).execute(current)
    assert event.type == (EventType.RUN_RESUMED if status == RunStatus.RUNNING else EventType.RUN_STARTED)
    assert current.recovery_reason is None


@pytest.mark.parametrize("status", [RunStatus.FINISHED, RunStatus.FAILED])
def test_recovery_leaves_terminal_history_and_epoch_unchanged(status):
    current = world(status)
    assert current.recover() == ()
    assert current.status == status and current.run_epoch == 0


def test_recovery_resume_revalidates_snapshot_and_never_advances_invalid_world():
    current = world(RunStatus.DRAFT)
    current.recover()
    current.config_snapshot["agents"][0]["initial_location_id"] = "missing"
    with pytest.raises(CommandRejected, match="invalid_config"):
        control(ResumeRunCommand).execute(current)
    assert current.status == RunStatus.PAUSED and not current.has_started


def test_wait_sets_future_wakeup_without_completing_or_starting_action():
    current = world()
    command = proposal(current, action="WAIT")
    (event,) = command.execute(current)
    agent = current.agents["chen-yu"]
    assert event.type == EventType.DECISION_RECORDED
    assert event.payload["schedule_id"] == command.schedule_id
    assert agent.plan["next_evaluation_at_sim_time_ms"] == 5000
    assert agent.plan["completed_schedule_ids"] == []
    assert agent.plan_version == 1 and agent.action_id is None


def test_wait_calculated_just_before_due_preserves_wakeup_when_applied_after_tick():
    current = world()
    current.advance_time(4999)
    before_deadline = proposal(current, action="WAIT")
    current.advance_time(1)
    (recorded,) = before_deadline.execute(current)
    assert recorded.type is EventType.DECISION_RECORDED
    assert recorded.payload["next_evaluation_at_sim_time_ms"] == 5000
    assert current.agents["chen-yu"].action_id is None
    assert current.agents["chen-yu"].plan["completed_schedule_ids"] == []
    with pytest.raises(CommandRejected, match="invalid_schedule"):
        proposal(current, action="WAIT", command_id="fresh-wait").execute(current)


def test_wait_completes_due_schedule_already_at_target_and_does_not_spin():
    current = world()
    agent = current.agents["chen-yu"]
    agent.location_id = "activity-room"
    current.advance_time(5000)
    command = proposal(current, action="WAIT")
    command.execute(current)
    assert agent.plan["completed_schedule_ids"] == [command.schedule_id]
    assert agent.plan["next_evaluation_at_sim_time_ms"] is None
    proposal(current, action="WAIT", command_id="idle-2").execute(current)
    assert agent.action_id is None and agent.plan_version == 2


def test_move_uses_actual_start_and_pause_freezes_interpolated_position():
    current = world()
    with pytest.raises(CommandRejected, match="invalid_schedule"):
        proposal(current).execute(current)
    current.advance_time(5250)
    current.set_execution_context(ExecutionContext("proposal-1", "root-request", "stimulus-event"))
    events = proposal(current).execute(current)
    agent = current.agents["chen-yu"]
    assert [event.type for event in events] == [EventType.DECISION_RECORDED, EventType.ACTION_STARTED]
    assert all(event.correlation_id == "root-request" and event.causation_id == "proposal-1" for event in events)
    assert agent.action_started_at_ms == 5250 and agent.action_ends_at_ms == 15250
    assert agent.location_id == "teaching-building" and agent.plan_version == 1
    current.advance_time(4000)
    expected = action_position(agent.current_action(), 9250)
    assert agent.position == expected
    control(PauseRunCommand).execute(current)
    assert not current.advance_time(60000)
    assert current.sim_time_ms == 9250 and agent.position == expected
    assert current.state.classify(proposal(current).kind) == Disposition.DEFER
    control(ResumeRunCommand).execute(current)
    assert agent.position == expected
    current.advance_time(6250)
    done = completion(current)
    (arrived,) = done.execute(current)
    assert arrived.sim_time_ms == 15500  # Completion observes actual current time.
    assert agent.location_id == "activity-room" and agent.action_id is None
    assert agent.position == {"x": 600, "y": 100}
    for _ in range(10):
        assert done.execute(current) == ()
        assert current.result_reason == "already_completed"


def test_stop_keeps_in_transit_coordinate_and_invalidates_old_inputs():
    current = world()
    current.advance_time(5000)
    old = proposal(current)
    old.execute(current)
    done = completion(current)
    current.advance_time(4000)
    expected = deepcopy(current.agents["chen-yu"].position)
    events = control(StopRunCommand).execute(current)
    assert [event.type for event in events] == [EventType.RUN_STOPPED, EventType.ACTION_INTERRUPTED]
    assert current.run_epoch == 1
    agent = current.agents["chen-yu"]
    assert agent.position == expected and agent.location_id is None and agent.action_id is None
    for stale in (old, done):
        with pytest.raises(CommandRejected, match="run_terminal"):
            stale.execute(current)


@pytest.mark.parametrize(("changes", "reason"), [
    ({"run_epoch": 1}, "stale_epoch"),
    ({"agent_plan_version": 2}, "stale_plan"),
    ({"resource_revisions": [("activity-room", 99)]}, "stale_resource"),
    ({"resource_revisions": []}, "stale_resource"),
    ({"expires_at_sim_time_ms": 4999}, "proposal_expired"),
    ({"schedule_id": None}, "invalid_schedule"),
    ({"schedule_id": "other"}, "invalid_schedule"),
])
def test_world_rejects_stale_and_illegal_proposals_without_mutation(changes, reason):
    current = world()
    current.advance_time(5000)
    before = deepcopy(current.agents)
    command = proposal(current, **changes)
    with pytest.raises(CommandRejected, match=reason):
        command.execute(current)
    assert current.agents == before
    (event,) = current.record_rejection(command, reason)
    assert event.type == EventType.ACTION_REJECTED and event.payload["reason"] == reason


def test_unrelated_agent_and_location_changes_do_not_invalidate_proposal():
    current = world()
    current.advance_time(5000)
    command = proposal(current)
    current.agents["lin-xia"].plan_version += 1
    current.locations["library"].resource_version += 1
    assert len(command.execute(current)) == 2


def test_actor_cannot_accept_a_second_action_and_completion_cannot_arrive_early():
    current = world()
    current.advance_time(5000)
    proposal(current).execute(current)
    with pytest.raises(CommandRejected, match="actor_busy"):
        proposal(current, command_id="busy").execute(current)
    done = completion(current)
    with pytest.raises(CommandRejected, match="invalid_action"):
        done.execute(current)
    assert current.agents["chen-yu"].action_id == done.action_id


def test_due_schedule_redirects_from_the_occupied_edge_and_invalidates_old_completion():
    current = world()
    current.config_snapshot["agents"][0]["schedule"] = [
        {"schedule_id": "library", "at_sim_time_ms": 3000, "target_location_id": "library"},
        {"schedule_id": "dorm", "at_sim_time_ms": 4000, "target_location_id": "dormitory"},
    ]
    current.advance_time(3000)
    first = proposal(current).execute(current)[-1]
    old_completion = completion(current)
    agent = current.agents["chen-yu"]
    assert agent.plan["next_evaluation_at_sim_time_ms"] == 4000
    current.advance_time(999)
    with pytest.raises(CommandRejected, match="invalid_schedule"):
        proposal(current).execute(current)
    current.advance_time(1)
    turn_point = agent.position
    _, interrupted, redirected = proposal(current).execute(current)
    assert interrupted.payload["action_id"] == first.payload["action_id"]
    assert redirected.payload["replaces_action_id"] == first.payload["action_id"]
    assert redirected.sim_time_ms == 4000
    assert interrupted.payload["position"] == redirected.payload["segments"][0]["path"][0] == turn_point
    assert redirected.payload["segments"][0]["path"][-1] == {"x": 100, "y": 100}
    assert redirected.payload["ends_at_ms"] == 13000
    assert agent.plan["superseded_schedule_ids"] == ["library"]
    assert agent.plan["next_evaluation_at_sim_time_ms"] is None
    current.advance_time(7000)
    with pytest.raises(CommandRejected, match="stale_plan"):
        old_completion.execute(current)
    current.advance_time(2000)
    (arrived,) = completion(current).execute(current)
    assert arrived.payload["location_id"] == "dormitory"
    assert agent.plan["completed_schedule_ids"] == ["dorm"]
    assert current._schedule(agent.agent_id) == []


def test_return_to_origin_is_a_move_and_repeated_destination_keeps_that_action():
    current = world()
    current.config_snapshot["agents"][0]["schedule"] = [
        {"schedule_id": "library", "at_sim_time_ms": 3000, "target_location_id": "library"},
        {"schedule_id": "return", "at_sim_time_ms": 4000, "target_location_id": "teaching-building"},
        {"schedule_id": "still-return", "at_sim_time_ms": 4500, "target_location_id": "teaching-building"},
    ]
    current.advance_time(3000)
    proposal(current).execute(current)
    current.advance_time(1000)
    rerouted = proposal(current).execute(current)[-1]
    current.advance_time(500)
    ready = completion(current)
    (recorded,) = proposal(current).execute(current)
    assert recorded.type is EventType.DECISION_RECORDED
    assert current.agents["chen-yu"].action_id == rerouted.payload["action_id"]
    current.advance_time(500)
    (arrived,) = ready.execute(current)
    assert arrived.payload["location_id"] == "teaching-building"
    assert arrived.payload["schedule_id"] == "still-return"


def test_weighted_route_and_lexical_tie_break_and_reverse_polyline():
    routes = [
        {"route_id": name, "from_location_id": source, "to_location_id": target,
         "duration_ms": duration, "bidirectional": True,
         "path": [{"x": x, "y": 0}, {"x": x + 1, "y": 0}]}
        for name, source, target, duration, x in [
            ("z", "a", "c", 10, 0), ("a", "a", "b", 5, 0),
            ("b", "b", "c", 5, 1),
        ]
    ]
    assert [part["route_id"] for part in shortest_route(routes, "a", "c")] == ["a", "b"]
    reverse = shortest_route(routes, "c", "a")
    assert [part["route_id"] for part in reverse] == ["b", "a"]
    action = {"started_at_ms": 100, "segments": reverse}
    assert action_position(action, 102) == {"x": 1.6, "y": 0.0}
    assert action_position(action, 107) == {"x": 0.6, "y": 0.0}
    assert shortest_route(routes, "a", "missing") is None


def test_polyline_interpolation_uses_length_within_each_timed_segment():
    action = {"started_at_ms": 0, "segments": [
        {"route_id": "first", "duration_ms": 1000,
         "path": [{"x": 0, "y": 0}, {"x": 3, "y": 0}, {"x": 3, "y": 1}]},
        {"route_id": "second", "duration_ms": 4000,
         "path": [{"x": 3, "y": 1}, {"x": 7, "y": 1}]},
    ]}
    assert action_position(action, 500) == {"x": 2.0, "y": 0.0}
    assert action_position(action, 2000) == {"x": 4.0, "y": 1.0}
