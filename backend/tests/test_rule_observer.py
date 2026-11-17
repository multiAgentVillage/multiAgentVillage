"""Rule observer policy: whitelist membership and rejection dispositions."""
import pytest

from app.cognition.observers import (
    MAX_CONSECUTIVE_REJECTIONS, rejection_disposition, RejectionDisposition,
    RuleObserver,
)
from app.domain.events import DomainEvent, EventType


def event(kind: EventType) -> DomainEvent:
    return DomainEvent.model_validate({
        "event_id": "evt-1", "run_id": "run-1", "seq": 1, "type": kind.value,
        "schema_version": 1, "sim_time_ms": 0, "occurred_at": "2026-11-17T00:00:00Z",
        "correlation_id": "cmd-1", "causation_id": "cmd-1",
        "payload": {"agent_id": "agent-1", "reason": "stale_plan", "schedule_id": "s-1"},
    })


@pytest.mark.parametrize("kind", RuleObserver.RULE_EVENT_TYPES)
def test_whitelist_covers_contract_trigger_events(kind):
    assert kind in {
        EventType.RUN_STARTED, EventType.RUN_RESUMED, EventType.AGENT_ARRIVED,
        EventType.ACTION_REJECTED, EventType.RUN_STOPPED,
    }


@pytest.mark.parametrize("reason,count,expected", [
    ("stale_plan", 0, RejectionDisposition.REEVALUATE),
    ("stale_resource", 1, RejectionDisposition.REEVALUATE),
    ("proposal_expired", 1, RejectionDisposition.REEVALUATE),
    ("stale_plan", 2, RejectionDisposition.STOP_REJECTED),
    ("stale_plan", 3, RejectionDisposition.STOP_REJECTED),
    ("proposal_expired", 10, RejectionDisposition.STOP_REJECTED),
    ("actor_busy", 0, RejectionDisposition.DEFER_BUSY),
    ("stale_epoch", 0, RejectionDisposition.CANCEL),
    ("run_terminal", 0, RejectionDisposition.CANCEL),
    ("invalid_schedule", 0, RejectionDisposition.STOP_INVALID),
    ("invalid_target", 0, RejectionDisposition.STOP_INVALID),
    ("no_route", 0, RejectionDisposition.STOP_INVALID),
    ("invalid_action", 0, RejectionDisposition.STOP_INVALID),
    ("invalid_run_state", 0, RejectionDisposition.STOP_INVALID),
])
def test_rejection_disposition_table(reason, count, expected):
    assert rejection_disposition(reason, count) is expected
    assert MAX_CONSECUTIVE_REJECTIONS == 3


class RecordingStore:
    def __init__(self):
        self.events = []

    async def observe(self, event):
        self.events.append(event)


async def test_rule_observer_delegates_whitelisted_events_and_ignores_others():
    store = RecordingStore()
    observer = RuleObserver(store)
    assert observer.observer_id == "rule-decisions-v1"
    await observer.on_event(event(EventType.AGENT_ARRIVED))
    await observer.on_event(event(EventType.NOTICE_PUBLISHED))
    await observer.on_event(event(EventType.DECISION_RECORDED))
    assert [item.type for item in store.events] == [EventType.AGENT_ARRIVED]
