"""PostgreSQL adapters for the stage-three Command/UnitOfWork ports.

Only CommandInbox opens its own short submission transaction. Repositories
owned by PostgresUnitOfWork share one AsyncSession and never commit themselves.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from copy import deepcopy
import hashlib
import json
from types import TracebackType
from typing import Self
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import and_, case, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.world_objects import dump_objects, load_objects
from app.domain.campus_world import CampusWorld
from app.domain.commands import (
    CommandEnvelope, CommandKind, CommandReceipt, CommandStatus,
    PlaceObjectCommand, RemoveObjectCommand,
    PublishNoticeCommand, ValidateConfigCommand, StartRunCommand, PauseRunCommand,
    ResumeRunCommand, StopRunCommand, ProposeActionCommand, CompleteActionCommand, WorldCommand,
)
from app.domain.errors import CommandDecodeError
from app.domain.events import DomainEvent, EventDraft
from app.domain.memento import WorldMemento
from app.domain.run_states import RunStatus
from app.infrastructure.postgres.cognitive import project
from app.domain.world import ActivityRuntime, AgentRuntime, ExecutionContext, LocationRuntime, World
from app.infrastructure.postgres.models import (
    Activity, AgentState, CommandRecord, DecisionJob, EventRecord, LocationState, OutboxRecord, Run,
)
from app.infrastructure.postgres.snapshots import PostgresSnapshotStore


class RequestConflict(ValueError):
    """The same request_id was already submitted with a different intent."""


class RunNotFound(LookupError):
    """The requested run does not exist."""


class RunRunningDeleteForbidden(ValueError):
    """Deleting a RUNNING simulation is forbidden; pause or stop it first."""


def event_from_record(record: EventRecord) -> DomainEvent:
    return DomainEvent(
        event_id=record.event_id, run_id=record.run_id, seq=record.seq,
        type=record.type, schema_version=record.schema_version,
        sim_time_ms=record.sim_time_ms, occurred_at=record.occurred_at,
        correlation_id=record.correlation_id, causation_id=record.causation_id,
        payload=record.payload,
    )


def _envelope_from_record(record: CommandRecord) -> CommandEnvelope:
    return CommandEnvelope(
        command_id=record.command_id, request_id=record.request_id,
        run_id=record.run_id, type=record.type,
        schema_version=record.schema_version, payload=record.payload,
    )


def _receipt_from_record(record: CommandRecord) -> CommandReceipt:
    return CommandReceipt(
        command_id=record.command_id,
        status=CommandStatus.ACCEPTED if record.status == "pending" else CommandStatus(record.status),
        result_event_ids=(record.result_event_id,) if record.result_event_id else (),
        reason=record.rejection_reason,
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


def _canonical_intent(run_id: str, kind: str, version: int, payload: dict) -> str:
    return json.dumps(
        [run_id, kind, version, payload], ensure_ascii=False,
        sort_keys=True, separators=(",", ":"), allow_nan=False,
    )


class PostgresCommandInbox:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def append(self, envelope: CommandEnvelope, *, correlation_id: str | None = None) -> CommandReceipt:
        async with self.sessions() as session, session.begin():
            return await PostgresTransactionalCommandWriter(session).append(
                envelope, correlation_id or envelope.request_id, None,
            )


class PostgresTransactionalCommandWriter:
    """No commit: job result and proposed command share the caller's transaction."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def append(self, envelope: CommandEnvelope, correlation_id: str, causation_id: str | None) -> CommandReceipt:
        # Match the frozen schema's identifier bound before issuing SQL.
        if any(len(value) > 128 for value in (
            envelope.command_id, envelope.request_id, envelope.run_id,
        )):
            raise ValueError("Identifiers must not exceed 128 characters")
        payload = envelope.payload.to_dict()
        intent = _canonical_intent(envelope.run_id, envelope.type.value, envelope.schema_version, payload)
        session = self.session
        if not correlation_id or len(correlation_id) > 128 or (causation_id is not None and (not causation_id or len(causation_id) > 128)):
            raise ValueError("Trace identifiers must contain 1 to 128 characters")
        existing = (await session.scalars(select(CommandRecord).where(
                CommandRecord.request_id == envelope.request_id,
            ))).one_or_none()
        if existing is not None:
            stored_intent = _canonical_intent(existing.run_id, existing.type, existing.schema_version, existing.payload)
            if stored_intent != intent:
                raise RequestConflict("相同请求标识已用于不同内容，请使用新的请求标识")
            return await receipt_from_record(session, existing)
        # Give callers a 404 before the database foreign-key check.
        if await session.get(Run, envelope.run_id) is None:
            raise RunNotFound(envelope.run_id)
        await session.execute(insert(CommandRecord).values(
                command_id=envelope.command_id, request_id=envelope.request_id,
                run_id=envelope.run_id, type=envelope.type.value,
                schema_version=envelope.schema_version, payload=payload,
                correlation_id=correlation_id, causation_id=causation_id,
            ).on_conflict_do_nothing(index_elements=[CommandRecord.request_id]))
        # READ COMMITTED sees the winner after the unique-key wait completes.
        record = (await session.scalars(select(CommandRecord).where(
                CommandRecord.request_id == envelope.request_id,
            ))).one()
        stored_intent = _canonical_intent(record.run_id, record.type, record.schema_version, record.payload)
        if stored_intent != intent:
            raise RequestConflict("相同请求标识已用于不同内容，请使用新的请求标识")
        return await receipt_from_record(session, record)


class PublishNoticeCodec:
    """GoF Command decoder with a fixed (type, version) whitelist."""

    def decode(self, envelope: CommandEnvelope) -> WorldCommand:
        if envelope.type != CommandKind.PUBLISH_NOTICE or envelope.schema_version != 1:
            raise CommandDecodeError("本阶段仅支持PublishNotice schema_version=1")
        payload = envelope.payload.to_dict()
        if set(payload) - {"content", "recipient_agent_ids"}:
            raise CommandDecodeError("PublishNotice payload包含未知字段")
        try:
            return PublishNoticeCommand.model_validate({
                "command_id": envelope.command_id,
                "run_id": envelope.run_id, **payload,
            })
        except ValidationError as error:
            raise CommandDecodeError("PublishNotice payload格式不正确") from error


class RuntimeCommandCodec:
    """Frozen W2 Command whitelist; decoded data cannot replace envelope identity."""

    _types = {
        CommandKind.VALIDATE_CONFIG: ValidateConfigCommand,
        CommandKind.START: StartRunCommand, CommandKind.PAUSE: PauseRunCommand,
        CommandKind.RESUME: ResumeRunCommand, CommandKind.STOP: StopRunCommand,
        CommandKind.PLACE_OBJECT: PlaceObjectCommand,
        CommandKind.REMOVE_OBJECT: RemoveObjectCommand,
        CommandKind.PUBLISH_NOTICE: PublishNoticeCommand,
        CommandKind.PROPOSE_ACTION: ProposeActionCommand,
        CommandKind.COMPLETE_ACTION: CompleteActionCommand,
    }

    def decode(self, envelope: CommandEnvelope) -> WorldCommand:
        model = self._types.get(envelope.type)
        if envelope.schema_version != 1 or model is None:
            raise CommandDecodeError("unsupported_command_version")
        payload = envelope.payload.to_dict()
        if {"command_id", "run_id"} & payload.keys():
            raise CommandDecodeError("invalid_command_payload")
        try:
            return model.model_validate({**payload, "command_id": envelope.command_id, "run_id": envelope.run_id})
        except ValidationError as error:
            raise CommandDecodeError("invalid_command_payload") from error


_AGENT_SCALAR_FIELDS = (
    "location_id", "activity_id", "plan_version", "action_id",
    "action_type", "action_started_at_ms", "action_ends_at_ms",
)
_AGENT_JSON_FIELDS = ("plan", "position", "action_payload", "state")


@dataclass
class _LoadedWorld:
    record: Run
    world: CampusWorld
    agents_by_id: dict[str, AgentState]
    locations_by_id: dict[str, LocationState]
    activities_by_id: dict[str, Activity]


class PostgresWorldRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.loaded: dict[str, _LoadedWorld] = {}

    async def load(self, run_id: str, *, for_update: bool) -> CampusWorld:
        statement = select(Run).where(Run.run_id == run_id)
        if for_update:
            statement = statement.with_for_update()
        record = (await self.session.scalars(statement)).one_or_none()
        if record is None:
            raise RunNotFound(run_id)
        agent_rows = (await self.session.scalars(select(AgentState).where(
            AgentState.run_id == run_id,
        ).order_by(AgentState.agent_id))).all()
        location_rows = (await self.session.scalars(select(LocationState).where(
            LocationState.run_id == run_id,
        ))).all()
        activity_rows = (await self.session.scalars(select(Activity).where(
            Activity.run_id == run_id,
        ))).all()
        # A RUNNING run is guaranteed to have emitted RunStarted; skip extra query on the 250ms tick path.
        if record.status == RunStatus.RUNNING.value:
            has_started = True
        else:
            has_started = await self.session.scalar(select(EventRecord.event_id).where(
                EventRecord.run_id == run_id, EventRecord.type == "RunStarted",
            ).limit(1)) is not None
        world = CampusWorld(
            run_id=run_id, status=RunStatus(record.status),
            sim_time_ms=record.sim_time_ms, run_epoch=record.run_epoch,
            last_seq=record.last_seq, agent_ids=tuple(row.agent_id for row in agent_rows),
            config_snapshot=record.config_snapshot, recovery_reason=record.recovery_reason,
            has_started=has_started,
            world_objects=load_objects(record.world_objects) if record.world_objects else {},
            agents={row.agent_id: AgentRuntime(
                agent_id=row.agent_id, location_id=row.location_id, plan_version=row.plan_version,
                plan=deepcopy(row.plan), position=dict(row.position), action_id=row.action_id,
                action_type=row.action_type, action_payload=deepcopy(row.action_payload),
                action_started_at_ms=row.action_started_at_ms, action_ends_at_ms=row.action_ends_at_ms,
                state=deepcopy(row.state), activity_id=row.activity_id,
            ) for row in agent_rows},
            locations={row.location_id: LocationRuntime(
                location_id=row.location_id, is_open=row.is_open, resource_version=row.resource_version,
                position=dict(row.state.get("position", {})),
                state=row.state,
            ) for row in location_rows},
            activities={row.activity_id: ActivityRuntime(
                activity_id=row.activity_id, location_id=row.location_id, name=row.name,
                starts_at_ms=row.starts_at_ms, ends_at_ms=row.ends_at_ms, status=row.status,
                resource_version=row.resource_version, participants=list(row.participants),
                state=deepcopy(row.state),
            ) for row in activity_rows},
        )
        self.loaded[run_id] = _LoadedWorld(
            record=record,
            world=world,
            agents_by_id={row.agent_id: row for row in agent_rows},
            locations_by_id={row.location_id: row for row in location_rows},
            activities_by_id={row.activity_id: row for row in activity_rows},
        )
        return world

    async def save(self, world: World) -> None:
        if not isinstance(world, CampusWorld) or world.run_id not in self.loaded:
            raise ValueError("Only a world loaded by this UnitOfWork can be saved")
        loaded = self.loaded[world.run_id]
        record = loaded.record
        if world.objects_dirty:
            record.world_objects = dump_objects(world.world_objects)
        if record.status != world.status.value:
            record.status = world.status.value
        if record.sim_time_ms != world.sim_time_ms:
            record.sim_time_ms = world.sim_time_ms
        if record.run_epoch != world.run_epoch:
            record.run_epoch = world.run_epoch
        if record.recovery_reason != world.recovery_reason:
            record.recovery_reason = world.recovery_reason

        for agent_id in sorted(world.dirty_agent_ids):
            agent = world.agents.get(agent_id)
            row = loaded.agents_by_id.get(agent_id)
            if agent is None or row is None:
                continue
            for field in _AGENT_SCALAR_FIELDS:
                value = getattr(agent, field)
                if getattr(row, field) != value:
                    setattr(row, field, value)
            for field in _AGENT_JSON_FIELDS:
                value = getattr(agent, field)
                if getattr(row, field) != value:
                    setattr(row, field, dict(value) if field == "position" else deepcopy(value))

        for location_id in sorted(world.dirty_location_ids):
            location = world.locations.get(location_id)
            row = loaded.locations_by_id.get(location_id)
            if location is None or row is None:
                continue
            if row.is_open != location.is_open:
                row.is_open = location.is_open
            if row.resource_version != location.resource_version:
                row.resource_version = location.resource_version
            if row.state != location.state:
                row.state = deepcopy(location.state)

        for activity_id in sorted(world.dirty_activity_ids):
            activity = world.activities.get(activity_id)
            row = loaded.activities_by_id.get(activity_id)
            if activity is None or row is None:
                continue
            if row.status != activity.status:
                row.status = activity.status
            if row.resource_version != activity.resource_version:
                row.resource_version = activity.resource_version
            if row.participants != activity.participants:
                row.participants = list(activity.participants)
            if row.state != activity.state:
                row.state = deepcopy(activity.state)

        # EventStore owns seq allocation after this save; never replace it here.
        await self.session.flush()
        world.clear_dirty()


def rejection_timing(context: dict, actor: AgentState, now: int) -> dict:
    """Signed simulation milliseconds. Crossing a deadline alone does not establish causality."""
    observed = context.get("current_action") or context.get("ongoing_action") or {}
    at = context.get("sim_time_ms")
    end = observed.get("ends_at_ms")
    return {
        "trigger": context.get("trigger_event_type"), "context_seq": context.get("context_event_seq"),
        "observed_ms": at, "rejected_ms": now,
        "elapsed_ms": now - at if type(at) is int else None,
        "observed_action_id": observed.get("action_id"), "observed_action": observed.get("type"),
        "observed_end_ms": end,
        "remaining_at_observation_ms": end - at if type(end) is int and type(at) is int else None,
        "remaining_at_rejection_ms": end - now if type(end) is int else None,
        "current_action_id": actor.action_id, "current_action": actor.action_type,
        "current_end_ms": actor.action_ends_at_ms,
        "action_changed": observed.get("action_id") != actor.action_id,
        "observed_plan_version": context.get("agent_plan_version"), "current_plan_version": actor.plan_version,
    }


class PostgresCommandRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def next_eligible(self, run_id: str, *, control_first: bool) -> CommandEnvelope | None:
        # Run lock is already held. Controls must pass paused action proposals.
        statement = select(CommandRecord).where(
            CommandRecord.run_id == run_id, CommandRecord.status == "pending",
        )
        if control_first:
            statement = statement.order_by(case((CommandRecord.type.in_((
                "ValidateConfig", "StartRun", "PauseRun", "ResumeRun", "StopRun",
            )), 0), else_=1))
        run = await self.session.get(Run, run_id)
        if run is not None and run.status == "PAUSED":
            # Keep deferred actions pending without starving new, rejectable inputs.
            statement = statement.order_by(case((CommandRecord.type.in_((
                "ProposeAction", "CompleteAction",
            )), 1), else_=0))
        record = (await self.session.scalars(statement.order_by(
            CommandRecord.received_at, CommandRecord.command_id,
        ).limit(1).with_for_update())).one_or_none()
        return _envelope_from_record(record) if record else None

    async def execution_context(self, command_id: str) -> ExecutionContext:
        record = await self.session.get(CommandRecord, command_id)
        if record is None:
            raise LookupError(command_id)
        return ExecutionContext(command_id, record.correlation_id, record.causation_id)

    async def defer(self, command_id: str) -> None:
        # Reserved for future deferrable actions; notices in PAUSED are rejected.
        # A deferred process result must never become a database command status.
        return None

    async def finish(self, receipt: CommandReceipt) -> None:
        if receipt.status not in (CommandStatus.APPLIED, CommandStatus.REJECTED):
            raise ValueError("Only final command results may be persisted")
        record = await self.session.get(CommandRecord, receipt.command_id)
        if record is None:
            raise LookupError(receipt.command_id)
        record.status = receipt.status.value
        record.result_event_id = receipt.result_event_ids[0] if receipt.result_event_ids else None
        record.rejection_reason = receipt.reason
        record.processed_at = datetime.now(timezone.utc)
        if (receipt.status == CommandStatus.REJECTED and record.type == CommandKind.PROPOSE_ACTION
                and record.request_id.startswith("proposal:")):
            # The UoW holds the run lock. Read the exact state used for validation, before
            # any completion can be processed. Do not modify the event or command payload.
            job = await self.session.get(DecisionJob, record.request_id.removeprefix("proposal:"))
            if (job and job.run_id == record.run_id
                    and (job.result or {}).get("proposal_command_id") == record.command_id):
                actor = await self.session.get(AgentState, (job.run_id, job.agent_id))
                run = await self.session.get(Run, job.run_id)
                context = job.input_context.get("context")
                if actor and run and isinstance(context, dict):
                    timing = rejection_timing(context, actor, run.sim_time_ms)
                    job.result = {**{k: v for k, v in job.result.items() if k != "personal_notes"},
                                  "rejection_timing": timing}
        await self.session.flush()


class PostgresEventStore:
    def __init__(self, session: AsyncSession, worlds: PostgresWorldRepository | None = None) -> None:
        self.session = session
        self.worlds = worlds

    async def append_with_seq(self, run_id: str, drafts: tuple[EventDraft, ...]) -> tuple[DomainEvent, ...]:
        if self.worlds is None or run_id not in self.worlds.loaded:
            raise RuntimeError("Event append requires the owning run lock in a UnitOfWork")
        loaded = self.worlds.loaded[run_id]
        record, world = loaded.record, loaded.world
        events = []
        for draft in drafts:
            if draft.run_id != run_id:
                raise ValueError("Event draft belongs to another run")
            record.last_seq += 1
            event = DomainEvent(
                **draft.model_dump(), event_id=f"evt-{uuid4()}", seq=record.last_seq,
            )
            values = event.model_dump()
            values["type"] = event.type.value
            self.session.add(EventRecord(**values))
            events.append(event)
        world.last_seq = record.last_seq
        await self.session.flush()
        if record.config_snapshot.get("cognition"):
            await project(self.session, record, events)
        return tuple(events)

    async def between(self, run_id: str, from_seq: int, to_seq: int) -> tuple[DomainEvent, ...]:
        records = (await self.session.scalars(select(EventRecord).where(
            EventRecord.run_id == run_id, EventRecord.seq > from_seq, EventRecord.seq <= to_seq,
        ).order_by(EventRecord.seq))).all()
        return tuple(event_from_record(record) for record in records)

    async def after(self, run_id: str, after_seq: int, *, limit: int) -> tuple[DomainEvent, ...]:
        records = (await self.session.scalars(select(EventRecord).where(
            EventRecord.run_id == run_id, EventRecord.seq > after_seq,
        ).order_by(EventRecord.seq).limit(limit))).all()
        return tuple(event_from_record(record) for record in records)


class PostgresOutboxStore:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add(self, events: tuple[DomainEvent, ...]) -> None:
        self.session.add_all([OutboxRecord(
            outbox_id=f"out-{uuid4()}", run_id=event.run_id, event_id=event.event_id,
        ) for event in events])
        await self.session.flush()


class PostgresUnitOfWork:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def __aenter__(self) -> Self:
        self.session = self.sessions()
        await self.session.begin()
        self.worlds = PostgresWorldRepository(self.session)
        self.commands = PostgresCommandRepository(self.session)
        self.events = PostgresEventStore(self.session, self.worlds)
        self.outbox = PostgresOutboxStore(self.session)
        self.snapshots = PostgresSnapshotStore(self.session)
        return self

    async def __aexit__(self, exc_type: type[BaseException] | None,
                        exc_value: BaseException | None, traceback: TracebackType | None) -> None:
        try:
            # commit() is explicit. Exceptions and uncommitted exits roll back.
            await self.session.rollback()
        finally:
            await self.session.close()

    async def commit(self) -> None:
        await self.session.commit()

    async def rollback(self) -> None:
        await self.session.rollback()


class PostgresReadService:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def events_after(self, run_id: str, after_seq: int, *, limit: int) -> tuple[DomainEvent, ...]:
        async with self.sessions() as session:
            if await session.get(Run, run_id) is None:
                raise RunNotFound(run_id)
            return await PostgresEventStore(session).after(run_id, after_seq, limit=limit)

    async def between(self, run_id: str, from_seq: int, to_seq: int) -> tuple[DomainEvent, ...]:
        async with self.sessions() as session:
            return await PostgresEventStore(session).between(run_id, from_seq, to_seq)

    async def current_state(self, run_id: str) -> WorldMemento:
        # A consistent read view for the Facade, not a persisted history snapshot.
        async with self.sessions() as session, session.begin():
            run = (await session.scalars(select(Run).where(
                Run.run_id == run_id,
            ).with_for_update(read=True))).one_or_none()
            if run is None:
                raise RunNotFound(run_id)
            agents = (await session.scalars(select(AgentState).where(
                AgentState.run_id == run_id,
            ).order_by(AgentState.agent_id))).all()
            locations = (await session.scalars(select(LocationState).where(
                LocationState.run_id == run_id,
            ).order_by(LocationState.location_id))).all()
            state = {
                "run_id": run.run_id, "status": run.status, "run_epoch": run.run_epoch,
                "world_objects": run.world_objects or {},
                "agents": [{"agent_id": agent.agent_id, "location_id": agent.location_id,
                            "plan_version": agent.plan_version} for agent in agents],
                "locations": [{"location_id": location.location_id, "name": location.name,
                               "is_open": location.is_open} for location in locations],
            }
            encoded = json.dumps(state, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            return WorldMemento(
                run_id=run_id, seq=run.last_seq, sim_time_ms=run.sim_time_ms,
                schema_version=1, state_hash=hashlib.sha256(encoded.encode()).hexdigest(),
                _opaque_state_json=encoded,
            )
