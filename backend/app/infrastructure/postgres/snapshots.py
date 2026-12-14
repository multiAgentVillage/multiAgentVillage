"""PostgreSQL SnapshotStore adapter backed by the frozen `snapshots` table."""
from __future__ import annotations

import json
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.memento import WorldMemento, encode_memento_state
from app.infrastructure.postgres.models import Snapshot


def memento_from_record(record: Snapshot) -> WorldMemento:
    encoded, digest = encode_memento_state(record.world_state)
    state_hash = record.canonical_hash or digest
    return WorldMemento(
        run_id=record.run_id,
        seq=record.seq,
        sim_time_ms=record.sim_time_ms,
        schema_version=record.schema_version,
        state_hash=state_hash,
        _opaque_state_json=encoded,
    )


class PostgresSnapshotStore:
    """Read/write snapshots inside the caller's session without committing."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def save(self, memento: WorldMemento) -> None:
        world_state = json.loads(memento._opaque_state_json)
        await self.session.execute(
            insert(Snapshot)
            .values(
                snapshot_id=f"snap-{uuid4().hex}",
                run_id=memento.run_id,
                seq=memento.seq,
                sim_time_ms=memento.sim_time_ms,
                schema_version=memento.schema_version,
                world_state=world_state,
                canonical_hash=memento.state_hash,
            )
            .on_conflict_do_nothing(index_elements=["run_id", "seq", "sim_time_ms"])
        )
        await self.session.flush()

    async def load_nearest(self, run_id: str, seq: int) -> WorldMemento | None:
        record = (
            await self.session.scalars(
                select(Snapshot)
                .where(Snapshot.run_id == run_id, Snapshot.seq <= seq)
                .order_by(Snapshot.seq.desc(), Snapshot.sim_time_ms.desc())
                .limit(1)
            )
        ).one_or_none()
        return memento_from_record(record) if record is not None else None

    async def list_cursors(self, run_id: str) -> tuple[tuple[int, int], ...]:
        rows = (
            await self.session.execute(
                select(Snapshot.seq, Snapshot.sim_time_ms)
                .where(Snapshot.run_id == run_id)
                .order_by(Snapshot.seq.asc(), Snapshot.sim_time_ms.asc())
            )
        ).all()
        return tuple((int(seq), int(sim_time_ms)) for seq, sim_time_ms in rows)
