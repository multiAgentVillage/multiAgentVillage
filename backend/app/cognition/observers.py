"""GoF Observer: event perception and memory storage, without world mutation."""
from typing import Protocol

from app.simulation.events import DomainEvent
from app.cognition.memory import MemoryService
from app.cognition.perception import PerceptionService
from app.cognition.observations_port import ObservationStore


class EventObserver(Protocol):
    @property
    def observer_id(self) -> str: ...
    async def on_event(self, event: DomainEvent) -> None: ...


class CognitionObserver:
    observer_id = "cognition"

    def __init__(self, store: ObservationStore) -> None:
        self.perception = PerceptionService()
        self.memories = MemoryService(store)

    async def on_event(self, event: DomainEvent) -> None:
        await self.memories.record(event, self.perception.visible_agents(event))


class RuleObservationStore(Protocol):
    async def observe(self, event: DomainEvent) -> bool: ...


class RuleDecisionObserver:
    observer_id = "rule-decisions-v1"

    def __init__(self, store: RuleObservationStore) -> None:
        self.store = store

    async def on_event(self, event: DomainEvent) -> None:
        await self.store.observe(event)
