"""GoF State: authorization and lifecycle transitions for the runtime."""
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from app.domain.commands import CommandKind


class RunStatus(StrEnum):
    DRAFT = "DRAFT"
    READY = "READY"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    FINISHED = "FINISHED"
    FAILED = "FAILED"


class Disposition(StrEnum):
    EXECUTE = "execute"
    DEFER = "defer"
    REJECT = "reject"


class RunState(Protocol):
    def classify(self, kind: CommandKind) -> Disposition: ...
    def transition(self, kind: CommandKind) -> RunStatus: ...
    def can_advance(self) -> bool: ...


@dataclass(frozen=True)
class CampusRunState:
    status: RunStatus

    def classify(self, kind: CommandKind) -> Disposition:
        if self.status == RunStatus.PAUSED and kind in (
            CommandKind.PROPOSE_ACTION, CommandKind.COMPLETE_ACTION,
        ):
            return Disposition.DEFER
        allowed = {
            RunStatus.DRAFT: {CommandKind.VALIDATE_CONFIG},
            RunStatus.READY: {CommandKind.VALIDATE_CONFIG, CommandKind.START},
            RunStatus.RUNNING: {
                CommandKind.START, CommandKind.RESUME, CommandKind.PAUSE,
                CommandKind.STOP, CommandKind.PUBLISH_NOTICE,
                CommandKind.PLACE_OBJECT, CommandKind.REMOVE_OBJECT,
                CommandKind.PROPOSE_ACTION, CommandKind.COMPLETE_ACTION,
            },
            RunStatus.PAUSED: {CommandKind.PAUSE, CommandKind.RESUME, CommandKind.STOP},
            RunStatus.FINISHED: {CommandKind.STOP},
            RunStatus.FAILED: set(),
        }
        return Disposition.EXECUTE if kind in allowed[self.status] else Disposition.REJECT

    def transition(self, kind: CommandKind) -> RunStatus:
        if self.classify(kind) != Disposition.EXECUTE:
            raise ValueError("invalid_run_state")
        return {
            CommandKind.VALIDATE_CONFIG: RunStatus.READY,
            CommandKind.START: RunStatus.RUNNING,
            CommandKind.RESUME: RunStatus.RUNNING,
            CommandKind.PAUSE: RunStatus.PAUSED,
            CommandKind.STOP: RunStatus.FINISHED,
        }.get(kind, self.status)

    def can_advance(self) -> bool:
        return self.status == RunStatus.RUNNING


class DraftState(CampusRunState):
    def __init__(self) -> None:
        super().__init__(RunStatus.DRAFT)


class ReadyState(CampusRunState):
    def __init__(self) -> None:
        super().__init__(RunStatus.READY)


class RunningState(CampusRunState):
    def __init__(self) -> None:
        super().__init__(RunStatus.RUNNING)


class PausedState(CampusRunState):
    def __init__(self) -> None:
        super().__init__(RunStatus.PAUSED)


class FinishedState(CampusRunState):
    def __init__(self) -> None:
        super().__init__(RunStatus.FINISHED)


class FailedState(CampusRunState):
    def __init__(self) -> None:
        super().__init__(RunStatus.FAILED)


def state_for_status(status: RunStatus) -> CampusRunState:
    return {
        RunStatus.DRAFT: DraftState, RunStatus.READY: ReadyState,
        RunStatus.RUNNING: RunningState, RunStatus.PAUSED: PausedState,
        RunStatus.FINISHED: FinishedState, RunStatus.FAILED: FailedState,
    }[status]()
