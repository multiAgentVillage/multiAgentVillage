"""Build the cognition event observers (memory + decision), without transport wiring. 规范位置：app.cognition.consumer。"""
from collections.abc import Callable

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cognition.budget import PostgresBudgetCoordinator
from app.cognition.observations_store import PostgresObservationStore
from app.cognition.observers import CognitionObserver, EventObserver, RuleDecisionObserver
from app.cognition.perception import MEMORY_EVENTS
from app.cognition.rule_jobs_store import DECISION_EVENTS, PostgresRuleJobStore
from app.simulation.ports import TransactionalCommandWriter


def build_cognition_observers(
    sessions: async_sessionmaker[AsyncSession],
    *,
    lease_seconds: int,
    command_writer_factory: Callable[[AsyncSession], TransactionalCommandWriter],
) -> list[tuple[tuple[object, ...], EventObserver]]:
    """Return (event_types, observer) pairs for the cognition consumer."""
    budget = PostgresBudgetCoordinator(sessions)
    memory_observer = CognitionObserver(PostgresObservationStore(sessions))
    decision_observer = RuleDecisionObserver(
        PostgresRuleJobStore(
            sessions,
            lease_seconds=lease_seconds,
            budget=budget,
            command_writer_factory=command_writer_factory,
        )
    )
    return [(MEMORY_EVENTS, memory_observer), (DECISION_EVENTS, decision_observer)]
