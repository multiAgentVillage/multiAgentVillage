"""Exercise the actual invoker with a rollback-capable test UoW, without I/O."""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.simulation.command_processor import CommandProcessor
from app.simulation.campus_world import CampusWorld
from app.simulation.commands import CommandEnvelope
from app.experiments.configuration import default_config
from app.simulation.events import DomainEvent
from app.simulation.run_states import RunStatus
from app.simulation.world import AgentRuntime, ExecutionContext, LocationRuntime
from app.simulation.repositories import RuntimeCommandCodec


class Store:
    def __init__(self):
        config = default_config()
        self.world = CampusWorld(
            "run", RunStatus.DRAFT, 0, 0, 0, tuple(a["agent_id"] for a in config["agents"]),
            config_snapshot=config,
            agents={a["agent_id"]: AgentRuntime(a["agent_id"], a["initial_location_id"]) for a in config["agents"]},
            locations={a["location_id"]: LocationRuntime(a["location_id"]) for a in config["locations"]},
        )
        self.inputs, self.receipts, self.events, self.outbox = [], {}, [], []
        self.fail_outbox = self.fail_commit = False

    def append(self, kind, payload=None):
        command = CommandEnvelope(command_id=uuid4().hex, request_id=uuid4().hex,
                                  run_id="run", type=kind, payload=payload or {})
        self.inputs.append(command)
        return command


class MemoryUow:
    """Commit swaps the snapshot; an exception never leaks transaction-local state."""
    def __init__(self, store):
        self.store = store

    async def __aenter__(self):
        self.tx = SimpleNamespace(
            world=deepcopy(self.store.world), inputs=list(self.store.inputs),
            receipts=dict(self.store.receipts), events=list(self.store.events),
            outbox=list(self.store.outbox), fail_outbox=self.store.fail_outbox,
            fail_commit=self.store.fail_commit,
        )
        self.worlds = SimpleNamespace(load=self.load, save=self.save)
        self.commands = SimpleNamespace(next_eligible=self.next, defer=self.defer, finish=self.finish,
                                        execution_context=self.context)
        self.events = SimpleNamespace(append_with_seq=self.append)
        self.outbox = SimpleNamespace(add=self.publish)
        self.snapshots = None
        return self

    async def __aexit__(self, *_):
        pass

    async def load(self, *_args, **_kwargs):
        return self.tx.world

    async def save(self, world):
        self.tx.world = world

    async def next(self, *_args, **_kwargs):
        return next((cmd for cmd in self.tx.inputs if cmd.command_id not in self.tx.receipts), None)

    async def context(self, command_id):
        return ExecutionContext(command_id, "root-trace", "upstream-event")

    async def defer(self, _):
        pass

    async def finish(self, receipt):
        self.tx.receipts[receipt.command_id] = receipt

    async def append(self, _, drafts):
        events = []
        for draft in drafts:
            self.tx.world.last_seq += 1
            events.append(DomainEvent(**draft.model_dump(), event_id=uuid4().hex, seq=self.tx.world.last_seq))
        self.tx.events.extend(events)
        return tuple(events)

    async def publish(self, events):
        self.tx.outbox.extend(events)
        if self.store.fail_outbox:
            raise ConnectionError("outbox unavailable")

    async def commit(self):
        if self.store.fail_commit:
            raise ConnectionError("commit unavailable")
        self.store.__dict__.update(self.tx.__dict__)


@pytest.fixture
def system():
    store = Store()
    return store, CommandProcessor(lambda: MemoryUow(store), RuntimeCommandCodec())


async def start(store, processor):
    for kind in ("ValidateConfig", "StartRun"):
        store.append(kind)
        assert (await processor.process_next("run")).status == "applied"


async def test_control_noop_receipt_does_not_reset_scheduler_anchor(system):
    store, processor = system
    await start(store, processor)
    command = store.append("StartRun")
    result = await processor.process_next("run")
    assert not result.reset_clock and result.event_ids == ()
    assert store.receipts[command.command_id].reason == "already_running"
    assert [e.type.value for e in store.events] == ["ConfigValidated", "RunStarted"]


async def test_failed_clock_commit_does_not_mutate_authoritative_world(system):
    store, processor = system
    await start(store, processor)
    store.fail_commit = True
    with pytest.raises(ConnectionError):
        await processor.advance_time("run", 250)
    assert store.world.sim_time_ms == 0
    store.fail_commit = False
    assert await processor.advance_time("run", 500)
    assert store.world.sim_time_ms == 500 and len(store.events) == 2


async def test_action_rejection_is_a_correlated_fact_and_atomic_receipt(system):
    store, processor = system
    await start(store, processor)
    command = store.append("ProposeAction", {
        "run_epoch": 9, "agent_plan_version": 0, "resource_revisions": [],
        "proposal": {"agent_id": "chen-yu", "action": "WAIT", "target": None,
                     "source": "rule", "summary": "等待"}, "expires_at_sim_time_ms": 60000,
    })
    result = await processor.process_next("run")
    assert result.status == "rejected" and len(result.event_ids) == 1
    event = store.events[-1]
    assert event.type.value == "ActionRejected" and event.payload["reason"] == "stale_epoch"
    assert event.correlation_id == "root-trace" and event.causation_id == command.command_id
    assert store.receipts[command.command_id].result_event_ids == (event.event_id,)
    assert store.outbox[-1] == event


async def test_outbox_failure_rolls_back_lifecycle_event_and_result_then_retries(system):
    store, processor = system
    command = store.append("ValidateConfig")
    store.fail_outbox = True
    with pytest.raises(ConnectionError):
        await processor.process_next("run")
    assert store.world.status == "DRAFT" and store.world.last_seq == 0
    assert store.events == store.outbox == [] and store.receipts == {}
    store.fail_outbox = False
    assert (await processor.process_next("run")).status == "applied"
    assert store.receipts[command.command_id].status == "applied"


async def test_decode_failure_has_no_fabricated_action_event(system):
    store, processor = system
    command = store.append("ProposeAction", {"proposal": "invalid"})
    result = await processor.process_next("run")
    assert result.status == "rejected" and result.event_ids == ()
    assert store.events == [] and store.receipts[command.command_id].reason == "invalid_command_payload"
