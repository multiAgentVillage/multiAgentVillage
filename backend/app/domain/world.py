"""GoF Command Receiver / Memento Originator contract; no state implementation."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, TYPE_CHECKING

from pydantic import StrictBool, StrictStr

from app.domain.contract_types import ContractModel
from app.domain.events import DomainEvent, EventDraft
from app.domain.memento import WorldMemento
from app.domain.run_states import RunState

if TYPE_CHECKING:
    from app.domain.commands import (
        ChangeActivityTimeCommand, CloseLocationCommand, CompleteActionCommand,
        PauseRunCommand, ProposeActionCommand, PublishNoticeCommand, ResumeRunCommand,
        StartRunCommand, StopRunCommand, ValidateConfigCommand, WorldCommand,
    )


class ValidationResult(ContractModel):
    allowed: StrictBool
    reason: StrictStr | None = None


@dataclass(frozen=True)
class ExecutionContext:
    """Explicit command trace; the receiver never guesses the root trace ID."""

    command_id: str
    correlation_id: str
    causation_id: str | None = None


@dataclass
class AgentRuntime:
    """Transaction-local authoritative agent data, independent of persistence."""

    agent_id: str
    location_id: str | None = None
    plan_version: int = 0
    plan: dict = field(default_factory=dict)
    position: dict = field(default_factory=dict)
    action_id: str | None = None
    action_type: str | None = None
    action_payload: dict = field(default_factory=dict)
    action_started_at_ms: int | None = None
    action_ends_at_ms: int | None = None
    state: dict = field(default_factory=dict)

    def current_action(self) -> dict | None:
        if self.action_id is None:
            return None
        return {
            "action_id": self.action_id, "type": self.action_type,
            **{key: self.action_payload[key] for key in (
                "from_location_id", "to_location_id", "segments",
            )},
            **({"replaces_action_id": self.action_payload["replaces_action_id"]}
               if "replaces_action_id" in self.action_payload else {}),
            "started_at_ms": self.action_started_at_ms,
            "ends_at_ms": self.action_ends_at_ms,
        }


@dataclass
class LocationRuntime:
    location_id: str
    is_open: bool = True
    resource_version: int = 0
    position: dict = field(default_factory=dict)


class World(Protocol):
    @property
    def run_id(self) -> str: ...
    @property
    def state(self) -> RunState: ...
    def set_execution_context(self, context: ExecutionContext) -> None: ...
    def advance_time(self, elapsed_ms: int) -> bool: ...
    def recover(self) -> tuple[EventDraft, ...]: ...
    def validate(self, command: WorldCommand) -> ValidationResult: ...
    def record_rejection(self, command: WorldCommand, reason: str) -> tuple[EventDraft, ...]: ...
    def validate_config(self, command: ValidateConfigCommand) -> tuple[EventDraft, ...]: ...
    def start_run(self, command: StartRunCommand) -> tuple[EventDraft, ...]: ...
    def pause_run(self, command: PauseRunCommand) -> tuple[EventDraft, ...]: ...
    def resume_run(self, command: ResumeRunCommand) -> tuple[EventDraft, ...]: ...
    def stop_run(self, command: StopRunCommand) -> tuple[EventDraft, ...]: ...
    def create_memento(self) -> WorldMemento: ...
    @classmethod
    def from_memento(cls, memento: WorldMemento, *, read_only: bool) -> World: ...
    def apply_event(self, event: DomainEvent) -> None: ...
    def publish_notice(self, command: PublishNoticeCommand) -> tuple[EventDraft, ...]: ...
    def close_location(self, command: CloseLocationCommand) -> tuple[EventDraft, ...]: ...
    def change_activity_time(self, command: ChangeActivityTimeCommand) -> tuple[EventDraft, ...]: ...
    def propose_action(self, command: ProposeActionCommand) -> tuple[EventDraft, ...]: ...
    def complete_action(self, command: CompleteActionCommand) -> tuple[EventDraft, ...]: ...
