"""Pure read-only PostgreSQL adapter for ReplayService (zero FOR UPDATE locks, zero writes)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from collections.abc import Callable

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.realtime.queries import EventPage, MemoryView
from app.simulation.events import DomainEvent
from app.simulation.memento import WorldMemento
from app.kernel.models import EventRecord, Memory, Run
from app.simulation.errors import RunNotFound
from app.simulation.projection import event_from_record
from app.simulation.ports import SnapshotStore


@dataclass(frozen=True)
class ReplayRunHeader:
    run_id: str
    experiment_id: str
    name: str
    status: str
    sim_time_ms: int
    last_seq: int
    run_epoch: int
    config_snapshot: dict[str, Any]
    max_model_requests: int
    model_requests_used: int
    model_requests_reserved: int
    recovery_reason: str | None
    created_at: datetime | None
    updated_at: datetime | None


class PostgresReplayStore:
    """Strictly read-only SQL queries backing zero-LLM replay."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        snapshot_store_factory: Callable[[AsyncSession], SnapshotStore],
    ) -> None:
        self.sessions = sessions
        self.snapshot_store_factory = snapshot_store_factory

    async def load_run_header(self, run_id: str) -> ReplayRunHeader:
        async with self.sessions() as session:
            run = await session.get(Run, run_id)
            if run is None:
                raise RunNotFound(run_id)
            config = dict(run.config_snapshot or {})
            return ReplayRunHeader(
                run_id=run.run_id,
                experiment_id=run.experiment_id,
                name=str(config.get("name", run.run_id)),
                status=run.status,
                sim_time_ms=int(run.sim_time_ms),
                last_seq=int(run.last_seq),
                run_epoch=int(run.run_epoch),
                config_snapshot=config,
                max_model_requests=int(run.max_model_requests),
                model_requests_used=int(run.model_requests_used),
                model_requests_reserved=int(run.model_requests_reserved),
                recovery_reason=run.recovery_reason,
                created_at=run.created_at,
                updated_at=run.updated_at,
            )

    async def event_count(self, run_id: str, *, max_seq: int | None = None) -> int:
        async with self.sessions() as session:
            stmt = select(func.count(EventRecord.event_id)).where(EventRecord.run_id == run_id)
            if max_seq is not None:
                stmt = stmt.where(EventRecord.seq <= max_seq)
            return int(await session.scalar(stmt) or 0)

    async def resolve_seq_at_time(
        self,
        run_id: str,
        sim_time_ms: int,
        *,
        max_seq: int | None = None,
    ) -> int:
        async with self.sessions() as session:
            stmt = select(func.max(EventRecord.seq)).where(
                EventRecord.run_id == run_id,
                EventRecord.sim_time_ms <= sim_time_ms,
            )
            if max_seq is not None:
                stmt = stmt.where(EventRecord.seq <= max_seq)
            value = await session.scalar(stmt)
            return int(value) if value is not None else 0

    async def events_between(
        self,
        run_id: str,
        from_seq: int,
        to_seq: int,
    ) -> tuple[DomainEvent, ...]:
        if to_seq <= from_seq:
            return ()
        async with self.sessions() as session:
            rows = (
                await session.scalars(
                    select(EventRecord)
                    .where(
                        EventRecord.run_id == run_id,
                        EventRecord.seq > from_seq,
                        EventRecord.seq <= to_seq,
                    )
                    .order_by(EventRecord.seq.asc())
                )
            ).all()
            return tuple(event_from_record(row) for row in rows)

    async def events_page(
        self,
        run_id: str,
        *,
        after_seq: int,
        limit: int,
        to_seq: int | None = None,
    ) -> EventPage:
        async with self.sessions() as session:
            if await session.get(Run, run_id) is None:
                raise RunNotFound(run_id)
            stmt = select(EventRecord).where(
                EventRecord.run_id == run_id,
                EventRecord.seq > after_seq,
            )
            if to_seq is not None:
                stmt = stmt.where(EventRecord.seq <= to_seq)
            rows = (
                await session.scalars(stmt.order_by(EventRecord.seq.asc()).limit(limit + 1))
            ).all()
            items = tuple(event_from_record(row) for row in rows[:limit])
            return EventPage(
                items=items,
                next_seq=items[-1].seq if items else after_seq,
                has_more=len(rows) > limit,
            )

    async def load_nearest_snapshot(self, run_id: str, seq: int) -> WorldMemento | None:
        async with self.sessions() as session:
            return await self.snapshot_store_factory(session).load_nearest(run_id, seq)

    async def list_snapshot_cursors(self, run_id: str) -> tuple[tuple[int, int], ...]:
        async with self.sessions() as session:
            return await self.snapshot_store_factory(session).list_cursors(run_id)

    async def memories_until_seq(
        self,
        run_id: str,
        agent_id: str,
        at_seq: int,
        *,
        limit: int = 100,
    ) -> tuple[MemoryView, ...]:
        async with self.sessions() as session:
            rows = (
                await session.scalars(
                    select(Memory)
                    .join(EventRecord, EventRecord.event_id == Memory.source_event_id)
                    .where(
                        Memory.run_id == run_id,
                        Memory.agent_id == agent_id,
                        EventRecord.seq <= at_seq,
                    )
                    .order_by(EventRecord.seq.desc(), Memory.memory_id)
                    .limit(limit)
                )
            ).all()
            return tuple(
                MemoryView(
                    memory_id=row.memory_id,
                    source_event_id=row.source_event_id,
                    content=row.content,
                    sim_time_ms=row.sim_time_ms,
                    importance=row.importance,
                )
                for row in rows
            )
