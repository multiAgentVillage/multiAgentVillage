"""GoF Command invoker; all world effects share one explicit UnitOfWork. 规范位置：app.simulation.command_processor。"""
from collections.abc import Callable
from enum import StrEnum

from app.kernel.contract_types import ContractModel, Identifier
from app.simulation.commands import CommandReceipt, CommandStatus, CommandKind
from app.simulation.errors import CommandDecodeError, CommandRejected
from app.simulation.events import DomainEvent, EventType
from app.simulation.run_states import Disposition
from app.simulation.ports import CommandCodec, UnitOfWork
from app.simulation.world import ExecutionContext, World
from uuid import uuid4


class ProcessStatus(StrEnum):
    IDLE = "idle"
    DEFERRED = "deferred"
    APPLIED = "applied"
    REJECTED = "rejected"


class ProcessResult(ContractModel):
    status: ProcessStatus
    command_id: Identifier | None = None
    event_ids: tuple[Identifier, ...] = ()
    reset_clock: bool = False


class CommandProcessor:
    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWork],
        codec: CommandCodec,
        *,
        snapshot_interval: int = 500,
    ) -> None:
        self.uow_factory = uow_factory
        self.codec = codec
        self.snapshot_interval = max(0, int(snapshot_interval))

    async def _maybe_save_snapshot(
        self,
        uow: UnitOfWork,
        world: World,
        prev_seq: int,
        events: tuple[DomainEvent, ...],
    ) -> None:
        if uow.snapshots is None or self.snapshot_interval <= 0 or not events:
            return
        new_seq = events[-1].seq
        crossed_interval = (prev_seq // self.snapshot_interval) < (new_seq // self.snapshot_interval)
        stopped = any(event.type is EventType.RUN_STOPPED for event in events)
        if crossed_interval or stopped:
            await uow.snapshots.save(world.create_memento())

    async def process_next(self, run_id: str) -> ProcessResult:
        async with self.uow_factory() as uow:
            # The owning run lock serializes command selection and seq allocation.
            world = await uow.worlds.load(run_id, for_update=True)
            prev_seq = world.last_seq
            envelope = await uow.commands.next_eligible(run_id, control_first=True)
            if envelope is None:
                return ProcessResult(status=ProcessStatus.IDLE)
            world.set_execution_context(await uow.commands.execution_context(envelope.command_id))
            command = None
            try:
                command = self.codec.decode(envelope)
                disposition = world.state.classify(command.kind)
                if disposition == Disposition.DEFER:
                    await uow.commands.defer(envelope.command_id)
                    return ProcessResult(status=ProcessStatus.DEFERRED, command_id=envelope.command_id)
                validation = world.validate(command)
                if disposition == Disposition.REJECT or not validation.allowed:
                    raise CommandRejected(validation.reason or "当前状态不允许执行命令")
                drafts = command.execute(world)
            except (CommandDecodeError, CommandRejected) as error:
                drafts = world.record_rejection(command, str(error)) if command is not None else ()
                events = await uow.events.append_with_seq(run_id, drafts)
                await uow.outbox.add(events)
                event_ids = tuple(event.event_id for event in events)
                await uow.commands.finish(CommandReceipt(
                    command_id=envelope.command_id, status=CommandStatus.REJECTED,
                    result_event_ids=event_ids, reason=str(error),
                ))
                await self._maybe_save_snapshot(uow, world, prev_seq, events)
                await uow.commit()
                return ProcessResult(status=ProcessStatus.REJECTED, command_id=envelope.command_id, event_ids=event_ids)
            await uow.worlds.save(world)
            events = await uow.events.append_with_seq(run_id, drafts)
            await uow.outbox.add(events)
            event_ids = tuple(event.event_id for event in events)
            await uow.commands.finish(CommandReceipt(
                command_id=envelope.command_id, status=CommandStatus.APPLIED, result_event_ids=event_ids,
                reason=world.result_reason,
            ))
            await self._maybe_save_snapshot(uow, world, prev_seq, events)
            await uow.commit()
            return ProcessResult(
                status=ProcessStatus.APPLIED, command_id=envelope.command_id, event_ids=event_ids,
                reset_clock=bool(events) and command.kind in (CommandKind.START, CommandKind.PAUSE, CommandKind.RESUME, CommandKind.STOP),
            )

    async def advance_time(self, run_id: str, elapsed_ms: int) -> bool:
        """Internal clock entry, with exactly the same world lock and UoW."""
        if type(elapsed_ms) is not int or elapsed_ms < 0:
            raise ValueError("elapsed_ms must be a nonnegative integer")
        async with self.uow_factory() as uow:
            world = await uow.worlds.load(run_id, for_update=True)
            prev_seq = world.last_seq
            tick_id = f"tick-{uuid4().hex}"
            world.set_execution_context(ExecutionContext(tick_id, tick_id))
            if not world.advance_time(elapsed_ms):
                return False
            drafts = world.consume_clock_events() if hasattr(world, "consume_clock_events") else ()
            await uow.worlds.save(world)
            if drafts:
                events = await uow.events.append_with_seq(run_id, drafts)
                await uow.outbox.add(events)
                await self._maybe_save_snapshot(uow, world, prev_seq, events)
            await uow.commit()
            return True

    async def recover_run(self, run_id: str) -> ProcessResult:
        """Idempotent startup recovery, including DRAFT and READY runs."""
        async with self.uow_factory() as uow:
            world = await uow.worlds.load(run_id, for_update=True)
            recovery_id = f"recovery-{uuid4().hex}"
            world.set_execution_context(ExecutionContext(recovery_id, recovery_id))
            drafts = world.recover()
            await uow.worlds.save(world)
            events = await uow.events.append_with_seq(run_id, drafts)
            await uow.outbox.add(events)
            await uow.commit()
            return ProcessResult(status=ProcessStatus.APPLIED, event_ids=tuple(e.event_id for e in events), reset_clock=True)
