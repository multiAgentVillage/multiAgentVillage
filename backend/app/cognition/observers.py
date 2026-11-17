"""GoF Observer: event perception, memory storage and rule task creation.

Neither observer mutates the world. CognitionObserver keeps the W1 notice
receipt and memories; RuleObserver (rule-decisions-v1) converts the contract
section 6 whitelist events into decision tasks through its store, which owns
the receipt + task transaction.
"""
from enum import StrEnum
from typing import Protocol

from app.domain.events import DomainEvent, EventType
from app.cognition.memory import MemoryService
from app.cognition.perception import PerceptionService
from app.ports.jobs import RuleObservationStore
from app.ports.observations import ObservationStore


class EventObserver(Protocol):
    @property
    def observer_id(self) -> str: ...
    async def on_event(self, event: DomainEvent) -> None: ...


class RejectionDisposition(StrEnum):
    REEVALUATE = "reevaluate"
    STOP_REJECTED = "stop_rejected"
    DEFER_BUSY = "defer_busy"
    CANCEL = "cancel"
    STOP_INVALID = "stop_invalid"


MAX_CONSECUTIVE_REJECTIONS = 3


def rejection_disposition(reason: str, rejection_count: int) -> RejectionDisposition:
    """Contract section 6 rejection codes, kept as pure policy for tests."""
    if reason in ("stale_epoch", "run_terminal"):
        return RejectionDisposition.CANCEL
    if reason == "actor_busy":
        return RejectionDisposition.DEFER_BUSY
    if reason in ("stale_plan", "stale_resource", "proposal_expired"):
        # The incoming rejection is the (rejection_count + 1)-th consecutive
        # one; the third consecutive rejection stops automatic re-evaluation.
        if rejection_count >= MAX_CONSECUTIVE_REJECTIONS - 1:
            return RejectionDisposition.STOP_REJECTED
        return RejectionDisposition.REEVALUATE
    return RejectionDisposition.STOP_INVALID  # invalid_schedule/target/no_route/action/run_state


class CognitionObserver:
    observer_id = "cognition"

    def __init__(self, store: ObservationStore) -> None:
        self.perception = PerceptionService()
        self.memories = MemoryService(store)

    async def on_event(self, event: DomainEvent) -> None:
        await self.memories.record(event, self.perception.visible_agents(event))


class RuleObserver:
    observer_id = "rule-decisions-v1"
    RULE_EVENT_TYPES = frozenset({
        EventType.RUN_STARTED, EventType.RUN_RESUMED, EventType.AGENT_ARRIVED,
        EventType.ACTION_REJECTED, EventType.RUN_STOPPED,
    })

    def __init__(self, store: RuleObservationStore) -> None:
        self.store = store

    async def on_event(self, event: DomainEvent) -> None:
        if event.type not in self.RULE_EVENT_TYPES:
            return
        await self.store.observe(event)
