"""GoF Command Receiver / Memento Originator contract; no state implementation."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, TYPE_CHECKING
from uuid import uuid4

from pydantic import StrictBool, StrictStr

from app.domain.contract_types import ContractModel
from app.domain.events import DomainEvent, EventDraft
from app.domain.memento import WorldMemento
from app.domain.run_states import RunState

if TYPE_CHECKING:
    from app.domain.commands import (
        ChangeActivityTimeCommand, CloseLocationCommand, CompleteActionCommand,
        PlaceObjectCommand, RemoveObjectCommand,
        PauseRunCommand, ProposeActionCommand, PublishNoticeCommand, ResumeRunCommand,
        StartRunCommand, StopRunCommand, ValidateConfigCommand, WorldCommand,
    )

MAX_LOCATION_NOTES = 20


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
    activity_id: str | None = None

    def current_action(self) -> dict | None:
        if self.action_id is None:
            return None
        if self.action_type == "MOVE":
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
        return {
            "action_id": self.action_id,
            "type": self.action_type,
            **{key: value for key, value in self.action_payload.items() if key != "schedule_id"},
            "started_at_ms": self.action_started_at_ms,
            "ends_at_ms": self.action_ends_at_ms,
        }


@dataclass
class LocationRuntime:
    location_id: str
    is_open: bool = True
    resource_version: int = 0
    position: dict = field(default_factory=dict)
    state: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.position and "position" not in self.state:
            self.state = {**self.state, "position": dict(self.position)}
        elif "position" in self.state and not self.position:
            self.position = dict(self.state["position"])

    @property
    def arena_id(self) -> str | None:
        return self.state.get("arena_id")

    @property
    def tile(self) -> tuple[int, int] | None:
        raw = self.state.get("tile")
        if isinstance(raw, dict) and "x" in raw and "y" in raw:
            return (int(raw["x"]), int(raw["y"]))
        return None

    def append_note(self, author_agent_id: str, text: str, sim_time_ms: int) -> dict:
        notes = list(self.state.get("notes", []))
        entry = {
            "note_id": f"note-{uuid4().hex}",
            "author_agent_id": author_agent_id,
            "text": text,
            "sim_time_ms": sim_time_ms,
        }
        notes.append(entry)
        self.state = {**self.state, "notes": notes[-MAX_LOCATION_NOTES:]}
        self.resource_version += 1
        return entry


@dataclass
class ActivityRuntime:
    activity_id: str
    location_id: str
    name: str
    starts_at_ms: int
    ends_at_ms: int
    status: str = "scheduled"
    resource_version: int = 0
    participants: list[str] = field(default_factory=list)
    state: dict = field(default_factory=dict)

    def add_participant(self, agent_id: str) -> bool:
        if agent_id in self.participants:
            return False
        self.participants = [*self.participants, agent_id]
        self.resource_version += 1
        return True


class World(Protocol):
    @property
    def run_id(self) -> str: ...
    @property
    def state(self) -> RunState: ...
    def set_execution_context(self, context: ExecutionContext) -> None: ...
    def advance_time(self, elapsed_ms: int) -> bool: ...
    def consume_clock_events(self) -> tuple[EventDraft, ...]: ...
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
    def place_object(self, command: PlaceObjectCommand) -> tuple[EventDraft, ...]: ...
    def remove_object(self, command: RemoveObjectCommand) -> tuple[EventDraft, ...]: ...
    def publish_notice(self, command: PublishNoticeCommand) -> tuple[EventDraft, ...]: ...
    def close_location(self, command: CloseLocationCommand) -> tuple[EventDraft, ...]: ...
    def change_activity_time(self, command: ChangeActivityTimeCommand) -> tuple[EventDraft, ...]: ...
    def propose_action(self, command: ProposeActionCommand) -> tuple[EventDraft, ...]: ...
    def complete_action(self, command: CompleteActionCommand) -> tuple[EventDraft, ...]: ...
