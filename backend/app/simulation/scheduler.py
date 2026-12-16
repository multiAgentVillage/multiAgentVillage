"""A monotonic 1x scheduler; authoritative mutations remain in CommandProcessor. 规范位置：app.simulation.scheduler。"""
import asyncio
from dataclasses import dataclass
import hashlib
import json
import logging
import time
from collections.abc import Callable
from typing import Protocol

from app.simulation.command_processor import ProcessResult, ProcessStatus
from app.simulation.commands import CommandEnvelope, CommandKind
from app.simulation.run_states import RunStatus

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RunClockState:
    run_id: str
    status: RunStatus
    run_epoch: int


@dataclass(frozen=True)
class DueAction:
    run_id: str
    run_epoch: int
    action_id: str
    agent_id: str
    agent_plan_version: int
    due_sim_time_ms: int
    correlation_id: str
    source_event_id: str

    def command(self) -> CommandEnvelope:
        encoded = json.dumps(
            [self.run_id, self.run_epoch, self.action_id],
            ensure_ascii=False, separators=(",", ":"),
        ).encode("utf-8")
        digest = hashlib.sha256(encoded).hexdigest()
        return CommandEnvelope(
            command_id=f"cmd-complete-{digest[:32]}", request_id=f"complete:{digest}",
            run_id=self.run_id, type=CommandKind.COMPLETE_ACTION,
            payload={
                "action_id": self.action_id, "agent_id": self.agent_id,
                "run_epoch": self.run_epoch,
                "agent_plan_version": self.agent_plan_version,
                "due_sim_time_ms": self.due_sim_time_ms,
            },
        )


class SchedulerSource(Protocol):
    async def unfinished_run_ids(self) -> tuple[str, ...]: ...
    async def discover(self) -> tuple[RunClockState, ...]: ...
    async def load(self, run_id: str) -> RunClockState: ...
    async def due_actions(self, run_id: str) -> tuple[DueAction, ...]: ...
    async def enqueue_completion(self, action: DueAction) -> None: ...


class SchedulerProcessor(Protocol):
    async def process_next(self, run_id: str) -> ProcessResult: ...
    async def advance_time(self, run_id: str, elapsed_ms: int) -> bool: ...
    async def recover_run(self, run_id: str) -> object: ...


class Scheduler:
    """Drain controls before ticking, then persist/process deterministic completions.

    Monotonic anchors are local bookkeeping, never persisted world state. A failed
    advance keeps its anchor so the next successful transaction includes elapsed
    running time; a lifecycle transition discards it so paused/offline time does
    not leak into the simulation. Command batches are bounded for fairness.
    """

    interval_seconds = 0.250

    def __init__(
        self, source: SchedulerSource, processor: SchedulerProcessor,
        *, monotonic: Callable[[], float] = time.monotonic, command_batch_size: int = 32,
    ) -> None:
        if command_batch_size < 1:
            raise ValueError("command_batch_size must be positive")
        self.source = source
        self.processor = processor
        self.monotonic = monotonic
        self.command_batch_size = command_batch_size
        self.anchors: dict[str, float] = {}

    async def recover(self) -> None:
        for run_id in await self.source.unfinished_run_ids():
            await self.processor.recover_run(run_id)
            self.anchors.pop(run_id, None)

    async def _drain(self, run_id: str) -> None:
        for _ in range(self.command_batch_size):
            result = await self.processor.process_next(run_id)
            if getattr(result, "reset_clock", False):
                self.anchors.pop(run_id, None)
            if result.status in (ProcessStatus.IDLE, ProcessStatus.DEFERRED):
                break

    async def _tick_run(self, run_id: str) -> None:
        await self._drain(run_id)
        state = await self.source.load(run_id)
        now = self.monotonic()
        if state.status != RunStatus.RUNNING:
            self.anchors.pop(run_id, None)
            return
        anchor = self.anchors.get(run_id)
        if anchor is None:
            self.anchors[run_id] = now
        else:
            elapsed_ms = max(0, int((now - anchor) * 1000))
            if elapsed_ms:
                if not await self.processor.advance_time(run_id, elapsed_ms):
                    self.anchors.pop(run_id, None)
                    return
                # Preserve sub-millisecond remainder instead of accumulating drift.
                self.anchors[run_id] = anchor + elapsed_ms / 1000
        for action in await self.source.due_actions(run_id):
            await self.source.enqueue_completion(action)
        await self._drain(run_id)

    async def tick(self) -> None:
        discovered = await self.source.discover()
        active_ids = {state.run_id for state in discovered}
        for run_id in tuple(self.anchors):
            if run_id not in active_ids:
                del self.anchors[run_id]
        for state in discovered:
            try:
                await self._tick_run(state.run_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Scheduler failed for run %s; durable inputs will retry", state.run_id)

    async def run(self, stop: asyncio.Event) -> None:
        # Do not start advancing any world until every unfinished run is recovered.
        while not stop.is_set():
            try:
                await self.recover()
                break
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Runtime recovery failed; retrying before scheduling")
                await self._wait(stop, self.interval_seconds)
        while not stop.is_set():
            began = self.monotonic()
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Scheduler discovery failed; retrying")
            await self._wait(stop, max(0, self.interval_seconds - (self.monotonic() - began)))

    @staticmethod
    async def _wait(stop: asyncio.Event, timeout: float) -> None:
        if timeout <= 0:
            await asyncio.sleep(0)
            return
        try:
            await asyncio.wait_for(stop.wait(), timeout=timeout)
        except TimeoutError:
            pass
