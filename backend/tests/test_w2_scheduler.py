"""Deterministic scheduler checks without sleeping or changing authoritative rows."""
from collections import deque
import hashlib
import json
from types import SimpleNamespace

import pytest

from app.simulation.command_processor import ProcessStatus
from app.simulation.scheduler import DueAction, RunClockState, Scheduler
from app.simulation.commands import CommandKind
from app.simulation.run_states import RunStatus


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


class Source:
    def __init__(self, status=RunStatus.RUNNING):
        self.states = {"run": RunClockState("run", status, 0)}
        self.actions = []
        self.attempted = []
        self.enqueued = []
        self.enqueue_failures = 0

    async def unfinished_run_ids(self):
        return tuple(key for key, state in self.states.items() if state.status not in (
            RunStatus.FINISHED, RunStatus.FAILED,
        ))

    async def discover(self):
        return tuple(self.states.values())

    async def load(self, run_id):
        return self.states[run_id]

    async def due_actions(self, run_id):
        return tuple(self.actions)

    async def enqueue_completion(self, action):
        self.attempted.append(action.command())
        if self.enqueue_failures:
            self.enqueue_failures -= 1
            raise ConnectionError("temporary input persistence failure")
        self.enqueued.append(action.command())


class Processor:
    def __init__(self, source):
        self.source = source
        self.commands = deque()
        self.advances = []
        self.recovered = []
        self.fail_advances = 0
        self.allow_advance = True
        self.processed = 0

    async def process_next(self, run_id):
        self.processed += 1
        if not self.commands:
            return SimpleNamespace(status=ProcessStatus.IDLE, reset_clock=False)
        status, reset = self.commands.popleft()
        if status is not None:
            self.source.states[run_id] = RunClockState(run_id, status, 0)
        return SimpleNamespace(status=ProcessStatus.APPLIED, reset_clock=reset)

    async def advance_time(self, run_id, elapsed_ms):
        self.advances.append((run_id, elapsed_ms))
        if self.fail_advances:
            self.fail_advances -= 1
            raise ConnectionError("transaction rolled back")
        return self.allow_advance

    async def recover_run(self, run_id):
        self.recovered.append(run_id)
        state = self.source.states[run_id]
        self.source.states[run_id] = RunClockState(run_id, RunStatus.PAUSED, state.run_epoch)


def setup_scheduler(status=RunStatus.RUNNING):
    clock, source = Clock(), Source(status)
    processor = Processor(source)
    return clock, source, processor, Scheduler(source, processor, monotonic=clock)


async def test_running_world_with_no_pending_commands_advances_at_one_x():
    clock, _, processor, scheduler = setup_scheduler()
    await scheduler.tick()
    clock.now = 0.250
    await scheduler.tick()
    clock.now = 1.250
    await scheduler.tick()
    assert processor.advances == [("run", 250), ("run", 1000)]
    assert scheduler.interval_seconds == 0.250


async def test_pause_and_resume_discard_paused_wall_time():
    clock, source, processor, scheduler = setup_scheduler()
    await scheduler.tick()
    processor.commands.append((RunStatus.PAUSED, True))
    clock.now = 0.250
    await scheduler.tick()
    assert source.states["run"].status == RunStatus.PAUSED
    assert "run" not in scheduler.anchors
    clock.now = 50.0
    await scheduler.tick()
    assert processor.advances == []
    processor.commands.append((RunStatus.RUNNING, True))
    await scheduler.tick()
    clock.now = 50.250
    await scheduler.tick()
    assert processor.advances == [("run", 250)]


async def test_pause_then_resume_in_one_batch_still_resets_anchor():
    clock, _, processor, scheduler = setup_scheduler()
    await scheduler.tick()
    clock.now = 10
    processor.commands.extend(((RunStatus.PAUSED, True), (RunStatus.RUNNING, True)))
    await scheduler.tick()
    assert processor.advances == []
    clock.now = 10.250
    await scheduler.tick()
    assert processor.advances == [("run", 250)]


async def test_control_noop_does_not_drop_running_elapsed_time():
    clock, _, processor, scheduler = setup_scheduler()
    await scheduler.tick()
    clock.now = 0.250
    processor.commands.append((RunStatus.RUNNING, False))
    await scheduler.tick()
    assert processor.advances == [("run", 250)]


async def test_failed_time_transaction_does_not_advance_anchor():
    clock, _, processor, scheduler = setup_scheduler()
    await scheduler.tick()
    processor.fail_advances = 1
    clock.now = 0.250
    await scheduler.tick()
    assert scheduler.anchors["run"] == 0
    clock.now = 0.750
    await scheduler.tick()
    assert processor.advances == [("run", 250), ("run", 750)]
    assert scheduler.anchors["run"] == 0.750


async def test_refused_advance_clears_anchor_for_concurrent_pause():
    clock, _, processor, scheduler = setup_scheduler()
    await scheduler.tick()
    processor.allow_advance = False
    clock.now = 0.250
    await scheduler.tick()
    assert "run" not in scheduler.anchors


async def test_deferred_command_does_not_busy_loop_or_tick_paused_world():
    _, source, processor, scheduler = setup_scheduler(RunStatus.PAUSED)

    async def deferred(_):
        processor.processed += 1
        return SimpleNamespace(status=ProcessStatus.DEFERRED, reset_clock=False)

    processor.process_next = deferred
    source.actions.append(object())
    await scheduler.tick()
    assert processor.processed == 1
    assert processor.advances == []
    assert source.enqueued == []


async def test_bounded_commands_leave_time_for_other_worlds():
    clock, source, processor, _ = setup_scheduler()
    scheduler = Scheduler(source, processor, monotonic=clock, command_batch_size=2)
    processor.commands.extend((None, False) for _ in range(100))
    await scheduler.tick()
    assert processor.processed == 4  # two bounded drains, before/after ticking


async def test_recovery_includes_every_unfinished_status_and_discards_old_anchors():
    _, source, processor, scheduler = setup_scheduler()
    source.states = {status.value: RunClockState(status.value, status, 3) for status in RunStatus}
    scheduler.anchors = {run_id: 123 for run_id in source.states}
    await scheduler.recover()
    assert set(processor.recovered) == {"DRAFT", "READY", "RUNNING", "PAUSED"}
    assert all(source.states[key].status == RunStatus.PAUSED for key in processor.recovered)
    assert set(scheduler.anchors) == {"FINISHED", "FAILED"}


def due_action():
    return DueAction(
        run_id="运行", run_epoch=7, action_id="action-1", agent_id="agent-1",
        agent_plan_version=2, due_sim_time_ms=15000,
        correlation_id="root-request", source_event_id="action-started-event",
    )


def test_completion_request_is_stable_hash_of_run_epoch_and_action():
    action = due_action()
    encoded = json.dumps(["运行", 7, "action-1"], ensure_ascii=False, separators=(",", ":")).encode()
    expected = "complete:" + hashlib.sha256(encoded).hexdigest()
    first, second = action.command(), action.command()
    assert first == second
    assert first.request_id == expected
    assert len(first.request_id) <= 128
    assert first.type == CommandKind.COMPLETE_ACTION
    assert first.payload["agent_plan_version"] == 2


async def test_due_completion_retries_same_identity_after_persistence_failure():
    clock, source, _, scheduler = setup_scheduler()
    source.actions = [due_action()]
    source.enqueue_failures = 1
    await scheduler.tick()
    clock.now = 0.250
    await scheduler.tick()
    assert len(source.attempted) == 2
    assert source.attempted[0] == source.attempted[1]
    assert len(source.enqueued) == 1


async def test_run_recovers_before_any_tick_and_stops_promptly():
    import asyncio

    _, source, processor, scheduler = setup_scheduler()
    stop = asyncio.Event()
    order = []
    original_recover = processor.recover_run

    async def recover(run_id):
        order.append("recover")
        await original_recover(run_id)

    async def discover():
        order.append("tick")
        stop.set()
        return tuple(source.states.values())

    processor.recover_run = recover
    source.discover = discover
    await asyncio.wait_for(scheduler.run(stop), timeout=1)
    assert order == ["recover", "tick"]
    assert processor.advances == []


async def test_recovery_failure_is_retried_before_discovery_or_advancement():
    import asyncio

    _, source, processor, scheduler = setup_scheduler()
    stop = asyncio.Event()
    attempts = 0
    original_recover = processor.recover_run

    async def recover(run_id):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ConnectionError("recovery transaction failed")
        await original_recover(run_id)

    async def discover():
        assert attempts == 2
        stop.set()
        return tuple(source.states.values())

    async def immediate_wait(*_):
        await asyncio.sleep(0)

    processor.recover_run = recover
    source.discover = discover
    scheduler._wait = immediate_wait
    await asyncio.wait_for(scheduler.run(stop), timeout=1)
    assert processor.recovered == ["run"]
    assert processor.advances == []


async def test_one_world_failure_does_not_prevent_other_world_advancing():
    clock, source, processor, scheduler = setup_scheduler()
    source.states["other"] = RunClockState("other", RunStatus.RUNNING, 0)
    await scheduler.tick()
    processor.fail_advances = 1
    clock.now = 0.250
    await scheduler.tick()
    assert processor.advances == [("run", 250), ("other", 250)]
    assert scheduler.anchors == {"run": 0, "other": 0.250}


def test_empty_command_batch_is_rejected():
    with pytest.raises(ValueError):
        Scheduler(Source(), Processor(Source()), command_batch_size=0)
