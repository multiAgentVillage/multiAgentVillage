"""Safe transactional deletion of non-RUNNING runs without touching experiments."""
from __future__ import annotations

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.run_states import RunStatus
from app.infrastructure.postgres.models import (
    Activity,
    AgentState,
    CommandRecord,
    ConsumerReceipt,
    CognitiveEntry,
    DecisionJob,
    EventRecord,
    LocationState,
    Memory,
    ModelCall,
    OutboxRecord,
    Run,
    Snapshot,
)
from app.infrastructure.postgres.repositories import RunNotFound, RunRunningDeleteForbidden
from app.ports.repositories import RunArchiveStore


class PostgresRunArchiveStore:
    """Cascade-delete a non-RUNNING run and dependent rows under runs row lock."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def delete_run(self, run_id: str) -> str:
        async with self.sessions() as session, session.begin():
            run = await session.scalar(
                select(Run).where(Run.run_id == run_id).with_for_update()
            )
            if run is None:
                raise RunNotFound(run_id)
            if run.status == RunStatus.RUNNING.value:
                raise RunRunningDeleteForbidden("运行中的仿真禁止删除，请先暂停或停止后再删除")

            # Exact FK dependency order across all child tables; never touches experiments/agent_profiles.
            for model in (
                CognitiveEntry,
                ModelCall,
                DecisionJob,
                Memory,
                OutboxRecord,
                ConsumerReceipt,
                CommandRecord,
                EventRecord,
                Snapshot,
                AgentState,
                Activity,
                LocationState,
            ):
                await session.execute(delete(model).where(model.run_id == run_id))
            await session.execute(delete(Run).where(Run.run_id == run_id))
        return run_id


class RunArchiveService:
    def __init__(self, store: RunArchiveStore) -> None:
        self.store = store

    async def delete_run(self, run_id: str) -> str:
        return await self.store.delete_run(run_id)


def build_run_archive_service(sessions: async_sessionmaker[AsyncSession]) -> RunArchiveService:
    return RunArchiveService(PostgresRunArchiveStore(sessions))
