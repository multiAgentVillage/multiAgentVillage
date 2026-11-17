"""Sim-time wake: create due tasks only from real DecisionRecorded sources."""
from datetime import datetime, timezone

from app.application.wake import DecisionWakeService
from app.domain.strategies import wake_task_key
from app.ports.jobs import WakeTarget


class FakeWakeStore:
    def __init__(self, targets):
        self.targets = targets
        self.queries = []

    async def query_due(self, *, limit=100):
        self.queries.append(limit)
        return self.targets


class FakeJobStore:
    def __init__(self):
        self.created = []

    async def create_wake(self, target, task_key, *, now):
        self.created.append((target, task_key, now))
        return True


def target(**changes) -> WakeTarget:
    values = {
        "run_id": "run-1", "run_epoch": 0, "agent_id": "agent-chen",
        "agent_plan_version": 4, "due_sim_time_ms": 5000,
        "source_event_id": "evt-decision-1", "source_event_seq": 9,
    }
    return WakeTarget(**{**values, **changes})


async def test_due_targets_create_fixed_wake_keys():
    store = FakeJobStore()
    wake = DecisionWakeService(FakeWakeStore((
        target(), target(due_sim_time_ms=6000, agent_id="agent-li"),
    )), store)
    assert await wake.create_due() == 2
    first, second = store.created
    assert first[0].source_event_id == "evt-decision-1"
    assert first[1] == wake_task_key("run-1", 0, "agent-chen", 4, 5000)
    assert second[1] == wake_task_key("run-1", 0, "agent-li", 4, 6000)
    assert first[2].tzinfo is not None


async def test_no_targets_means_no_tasks_and_no_spin():
    store = FakeJobStore()
    wake = DecisionWakeService(FakeWakeStore(()), store)
    assert await wake.create_due() == 0
    assert store.created == []


async def test_store_refusals_are_not_created():
    class RefusingStore(FakeJobStore):
        async def create_wake(self, target, task_key, *, now):
            self.created.append((target, task_key, now))
            return False

    store = RefusingStore()
    wake = DecisionWakeService(FakeWakeStore((target(),)), store)
    assert await wake.create_due() == 0
    assert len(store.created) == 1
