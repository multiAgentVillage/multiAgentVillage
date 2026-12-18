"""Read projections: reconstruct domain objects from persisted records. 规范位置：app.simulation.projection。"""
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.kernel.models import CommandRecord, EventRecord
from app.simulation.commands import CommandReceipt, CommandStatus
from app.simulation.events import DomainEvent


def event_from_record(record: EventRecord) -> DomainEvent:
    return DomainEvent(
        event_id=record.event_id, run_id=record.run_id, seq=record.seq,
        type=record.type, schema_version=record.schema_version,
        sim_time_ms=record.sim_time_ms, occurred_at=record.occurred_at,
        correlation_id=record.correlation_id, causation_id=record.causation_id,
        payload=record.payload,
    )


async def receipt_from_record(session: AsyncSession, record: CommandRecord) -> CommandReceipt:
    """One statement snapshot: status and every direct result agree under races."""
    rows = (await session.execute(select(
        CommandRecord.status, CommandRecord.rejection_reason, EventRecord.event_id,
    ).outerjoin(EventRecord, and_(
        EventRecord.run_id == CommandRecord.run_id,
        EventRecord.causation_id == CommandRecord.command_id,
    )).where(CommandRecord.command_id == record.command_id).order_by(EventRecord.seq))).all()
    if not rows:
        raise LookupError(record.command_id)
    status, reason, _ = rows[0]
    return CommandReceipt(
        command_id=record.command_id,
        status=CommandStatus.ACCEPTED if status == "pending" else CommandStatus(status),
        result_event_ids=tuple(row.event_id for row in rows if row.event_id is not None), reason=reason,
    )
