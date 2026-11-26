"""GoF Command receiver: the sole owner of authoritative runtime changes."""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from uuid import uuid4

from app.domain.commands import (
    ChangeActivityTimeCommand, CloseLocationCommand, CommandKind,
    CompleteActionCommand, PauseRunCommand, PROPOSAL_VALIDITY_MS, ProposeActionCommand,
    PublishNoticeCommand, ResumeRunCommand, StartRunCommand, StopRunCommand,
    ValidateConfigCommand, WorldCommand,
)
from app.domain.decisions import ActionType
from app.domain.errors import CommandRejected
from app.domain.events import DomainEvent, EventDraft, EventType
from app.domain.memento import WorldMemento
from app.domain.movement import action_position, redirect_route, shortest_route
from app.domain.run_states import CampusRunState, Disposition, RunStatus, state_for_status
from app.domain.world import AgentRuntime, ExecutionContext, LocationRuntime, ValidationResult


@dataclass(frozen=True)
class NoticeRunState:
    """Compatibility adapter for callers using the original notice-only State."""

    status: RunStatus

    def classify(self, kind: CommandKind) -> Disposition:
        return (Disposition.EXECUTE if kind == CommandKind.PUBLISH_NOTICE
                and self.status == RunStatus.RUNNING else Disposition.REJECT)

    def transition(self, kind: CommandKind) -> RunStatus:
        if kind != CommandKind.PUBLISH_NOTICE:
            raise ValueError("invalid_run_state")
        return self.status

    def can_advance(self) -> bool:
        return self.status == RunStatus.RUNNING


@dataclass
class CampusWorld:
    run_id: str
    status: RunStatus
    sim_time_ms: int
    run_epoch: int
    last_seq: int
    agent_ids: tuple[str, ...]
    config_snapshot: dict = field(default_factory=dict)
    agents: dict[str, AgentRuntime] = field(default_factory=dict)
    locations: dict[str, LocationRuntime] = field(default_factory=dict)
    recovery_reason: str | None = None
    has_started: bool = False
    result_reason: str | None = field(default=None, init=False)
    execution_context: ExecutionContext | None = field(default=None, init=False, repr=False)

    @property
    def state(self) -> CampusRunState:
        return state_for_status(self.status)

    def set_execution_context(self, context: ExecutionContext) -> None:
        self.execution_context = context
        self.result_reason = None

    def _draft(self, kind: EventType, payload: dict, command_id: str | None = None) -> EventDraft:
        context = self.execution_context
        cause = command_id or (context.command_id if context else f"recovery:{self.run_id}")
        return EventDraft(
            run_id=self.run_id, type=kind, sim_time_ms=self.sim_time_ms,
            occurred_at=datetime.now(timezone.utc),
            correlation_id=context.correlation_id if context else cause,
            causation_id=cause, payload=payload,
        )

    def _snapshot_valid(self) -> bool:
        try:
            if self.config_snapshot.get("schema_version") == 2:
                from app.domain.configuration import validate_config
                validate_config(self.config_snapshot)
                return True
            # Historical snapshots retain their original map and notice-only behavior.
            if self.config_snapshot.get("schema_version") != 1:
                return False
            locations = self.config_snapshot["locations"]
            agents = self.config_snapshot["agents"]
            location_ids = {item["location_id"] for item in locations}
            return (len(location_ids) == len(locations) == 5 and len(agents) == 8
                    and len({item["agent_id"] for item in agents}) == 8
                    and all(item["location_id"] in location_ids for item in agents))
        except (KeyError, TypeError, ValueError):
            return False

    def _schedule(self, agent_id: str) -> list[dict]:
        config = next((item for item in self.config_snapshot.get("agents", [])
                       if item["agent_id"] == agent_id), {})
        agent = self.agents[agent_id]
        completed = set(agent.plan.get("completed_schedule_ids", []))
        completed.update(agent.plan.get("superseded_schedule_ids", []))
        if agent.action_id:
            completed.add(agent.action_payload.get("schedule_id"))
        return sorted((item for item in config.get("schedule", [])
                       if item["schedule_id"] not in completed),
                      key=lambda item: (item["at_sim_time_ms"], item["schedule_id"]))

    def _proposal_error(self, command: ProposeActionCommand) -> str | None:
        if self.status in (RunStatus.FINISHED, RunStatus.FAILED):
            return "run_terminal"
        if self.status != RunStatus.RUNNING:
            return "invalid_run_state"
        if command.run_epoch != self.run_epoch:
            return "stale_epoch"
        proposal = command.proposal
        agent = self.agents.get(proposal.agent_id)
        if agent is None:
            return "invalid_target"
        if command.agent_plan_version != agent.plan_version:
            return "stale_plan"
        if command.expires_at_sim_time_ms < self.sim_time_ms:
            return "proposal_expired"
        if proposal.source != "rule" or proposal.action not in (ActionType.MOVE, ActionType.WAIT):
            return "invalid_action"
        if self.config_snapshot.get("schema_version") != 2:
            return "invalid_action"
        schedule = self._schedule(agent.agent_id)
        item = schedule[0] if schedule else None
        schedule_id = getattr(command, "schedule_id", None)
        if agent.action_id and (agent.action_type != "MOVE" or (
            command.proposal.action == ActionType.MOVE and (item is None or schedule_id != item["schedule_id"])
        )):
            return "actor_busy"
        if schedule_id is not None and (item is None or item["schedule_id"] != schedule_id):
            return "invalid_schedule"
        if item is not None and schedule_id != item["schedule_id"]:
            return "invalid_schedule"
        for location_id, revision in command.resource_revisions:
            location = self.locations.get(location_id)
            if location is None or location.resource_version != revision:
                return "stale_resource"
        if proposal.action == ActionType.WAIT:
            if proposal.target is not None:
                return "invalid_target"
            if item and item["at_sim_time_ms"] <= self.sim_time_ms and (
                agent.action_id or item["target_location_id"] != agent.location_id
            ):
                # A WAIT based on a pre-deadline context may cross a clock tick
                # in the inbox. Keep its now-due wake point so cognition can
                # recompute MOVE from a fresh context.
                evaluated_at = command.expires_at_sim_time_ms - PROPOSAL_VALIDITY_MS
                if not 0 <= evaluated_at < item["at_sim_time_ms"]:
                    return "invalid_schedule"
            return None
        if item is None or item["schedule_id"] != schedule_id or item["at_sim_time_ms"] > self.sim_time_ms:
            return "invalid_schedule"
        target = self.locations.get(proposal.target)
        if target is None or not target.is_open or proposal.target != item["target_location_id"]:
            return "invalid_target"
        if not agent.action_id and proposal.target == agent.location_id:
            return "invalid_action"
        if (proposal.target, target.resource_version) not in command.resource_revisions:
            return "stale_resource"
        if agent.action_id and proposal.target == agent.action_payload["to_location_id"]:
            return None
        path = self._proposed_route(agent, proposal.target)
        if path is None or (not agent.action_id and not path):
            return "no_route"
        return None

    def _proposed_route(self, agent: AgentRuntime, target: str) -> list[dict] | None:
        routes = self.config_snapshot.get("routes", [])
        if agent.action_id:
            return redirect_route(routes, agent.current_action(), self.sim_time_ms, target)
        if agent.location_id:
            return shortest_route(routes, agent.location_id, target)
        return None

    def _completion_error(self, command: CompleteActionCommand) -> str | None:
        if self.status in (RunStatus.FINISHED, RunStatus.FAILED):
            return "run_terminal"
        if self.status != RunStatus.RUNNING:
            return "invalid_run_state"
        if command.run_epoch != self.run_epoch:
            return "stale_epoch"
        agent = self.agents.get(command.agent_id)
        if agent is None:
            return "invalid_target"
        if command.action_id in agent.state.get("completed_action_ids", []):
            return None
        if command.agent_plan_version != agent.plan_version:
            return "stale_plan"
        if agent.action_id != command.action_id or agent.action_type != "MOVE":
            return "invalid_action"
        if command.due_sim_time_ms != agent.action_ends_at_ms or self.sim_time_ms < command.due_sim_time_ms:
            return "invalid_action"
        return None

    def validate(self, command: WorldCommand) -> ValidationResult:
        if command.run_id != self.run_id:
            return ValidationResult(allowed=False, reason="invalid_run")
        if isinstance(command, ProposeActionCommand):
            reason = self._proposal_error(command)
            return ValidationResult(allowed=reason is None, reason=reason)
        if isinstance(command, CompleteActionCommand):
            reason = self._completion_error(command)
            return ValidationResult(allowed=reason is None, reason=reason)
        if self.state.classify(command.kind) != Disposition.EXECUTE:
            reason = f"运行状态{self.status.value}不允许发布通知" if isinstance(command, PublishNoticeCommand) else "invalid_run_state"
            return ValidationResult(allowed=False, reason=reason)
        if isinstance(command, (ValidateConfigCommand, ResumeRunCommand)):
            if not (isinstance(command, ResumeRunCommand) and self.status == RunStatus.RUNNING):
                if not self._snapshot_valid():
                    return ValidationResult(allowed=False, reason="invalid_config")
        if isinstance(command, PublishNoticeCommand):
            if not command.content.strip():
                return ValidationResult(allowed=False, reason="通知内容不能为空")
            if len(command.content) > 2000:
                return ValidationResult(allowed=False, reason="通知内容不能超过2000字符")
            if not self.agent_ids:
                return ValidationResult(allowed=False, reason="当前运行没有可接收通知的角色")
            if set(command.recipient_agent_ids) - set(self.agent_ids):
                return ValidationResult(allowed=False, reason="通知收件人不属于当前运行")
        return ValidationResult(allowed=True)

    def _require(self, command: WorldCommand) -> None:
        self.result_reason = None
        validation = self.validate(command)
        if not validation.allowed:
            raise CommandRejected(validation.reason or "invalid_run_state")

    def publish_notice(self, command: PublishNoticeCommand) -> tuple[EventDraft, ...]:
        self._require(command)
        requested = set(command.recipient_agent_ids)
        recipients = [agent_id for agent_id in self.agent_ids if not requested or agent_id in requested]
        return (self._draft(EventType.NOTICE_PUBLISHED, {
            "content": command.content, "recipient_agent_ids": recipients,
        }, command.command_id),)

    def record_rejection(self, command: WorldCommand, reason: str) -> tuple[EventDraft, ...]:
        if not isinstance(command, ProposeActionCommand):
            return ()
        return (self._draft(EventType.ACTION_REJECTED, {
            "agent_id": command.proposal.agent_id, "reason": reason,
            "schedule_id": getattr(command, "schedule_id", None),
            "run_epoch": self.run_epoch,
        }, command.command_id),)

    def validate_config(self, command: ValidateConfigCommand) -> tuple[EventDraft, ...]:
        self._require(command)
        if self.status == RunStatus.READY:
            self.result_reason = "already_ready"
            return ()
        self.status = self.state.transition(command.kind)
        return (self._draft(EventType.CONFIG_VALIDATED, {"status": self.status.value}, command.command_id),)

    def _lifecycle(self, command: WorldCommand, kind: EventType, reason: str) -> tuple[EventDraft, ...]:
        self.status = self.state.transition(command.kind)
        return (self._draft(kind, {"status": self.status.value, "run_epoch": self.run_epoch,
                                   "reason": reason}, command.command_id),)

    def start_run(self, command: StartRunCommand) -> tuple[EventDraft, ...]:
        self._require(command)
        if self.status == RunStatus.RUNNING:
            self.result_reason = "already_running"
            return ()
        self.has_started = True
        self.recovery_reason = None
        return self._lifecycle(command, EventType.RUN_STARTED, "user_start")

    def pause_run(self, command: PauseRunCommand) -> tuple[EventDraft, ...]:
        self._require(command)
        if self.status == RunStatus.PAUSED:
            self.result_reason = "already_paused"
            return ()
        return self._lifecycle(command, EventType.RUN_PAUSED, "user_pause")

    def resume_run(self, command: ResumeRunCommand) -> tuple[EventDraft, ...]:
        self._require(command)
        if self.status == RunStatus.RUNNING:
            self.result_reason = "already_running"
            return ()
        kind = EventType.RUN_RESUMED if self.has_started else EventType.RUN_STARTED
        self.has_started = True
        self.recovery_reason = None
        return self._lifecycle(command, kind, "user_resume")

    def stop_run(self, command: StopRunCommand) -> tuple[EventDraft, ...]:
        self._require(command)
        if self.status == RunStatus.FINISHED:
            self.result_reason = "already_finished"
            return ()
        self.run_epoch += 1
        events = list(self._lifecycle(command, EventType.RUN_STOPPED, "user_stop"))
        for agent in sorted(self.agents.values(), key=lambda item: item.agent_id):
            if agent.action_id is None:
                continue
            action = agent.current_action()
            position = action_position(action, self.sim_time_ms)
            events.append(self._draft(EventType.ACTION_INTERRUPTED, {
                "agent_id": agent.agent_id, "action_id": agent.action_id,
                "reason": "run_stopped", "position": position,
            }, command.command_id))
            agent.position = position
            if self.sim_time_ms >= action["ends_at_ms"]:
                agent.location_id = action["to_location_id"]
            elif self.sim_time_ms > action["started_at_ms"] or action.get("replaces_action_id"):
                agent.location_id = None
            self._clear_action(agent)
            agent.plan["next_evaluation_at_sim_time_ms"] = None
        return tuple(events)

    def advance_time(self, elapsed_ms: int) -> bool:
        if type(elapsed_ms) is not int or elapsed_ms < 0:
            raise ValueError("elapsed_ms must be a nonnegative integer")
        if not self.state.can_advance() or elapsed_ms == 0:
            return False
        self.sim_time_ms += elapsed_ms
        for agent in self.agents.values():
            if agent.action_id is not None:
                agent.position = action_position(agent.current_action(), self.sim_time_ms)
        return True

    def recover(self) -> tuple[EventDraft, ...]:
        if self.status in (RunStatus.FINISHED, RunStatus.FAILED):
            return ()
        previous = self.status
        self.recovery_reason = "restart_recovery"
        self.status = RunStatus.PAUSED
        if previous == RunStatus.PAUSED:
            return ()
        return (self._draft(EventType.RUN_PAUSED, {
            "status": self.status.value, "run_epoch": self.run_epoch,
            "reason": "restart_recovery", "recovered_from": previous.value,
        }),)

    def propose_action(self, command: ProposeActionCommand) -> tuple[EventDraft, ...]:
        self._require(command)
        proposal = command.proposal
        agent = self.agents[proposal.agent_id]
        schedule_id = getattr(command, "schedule_id", None)
        previous_action = agent.current_action()
        moving = proposal.action == ActionType.MOVE
        same_destination = moving and previous_action and proposal.target == previous_action["to_location_id"]
        completed = agent.plan.setdefault("completed_schedule_ids", [])
        remaining_before = self._schedule(agent.agent_id)
        if (not moving and previous_action is None and schedule_id is not None
                and remaining_before[0]["at_sim_time_ms"] <= self.sim_time_ms
                and remaining_before[0]["target_location_id"] == agent.location_id):
            completed.append(schedule_id)
        if previous_action is None or (moving and not same_destination):
            agent.plan_version += 1
        if moving:
            interrupted_schedule = agent.action_payload.get("schedule_id")
            if interrupted_schedule is not None:
                agent.plan.setdefault("superseded_schedule_ids", []).append(interrupted_schedule)
            remaining = [item for item in remaining_before if item["schedule_id"] != schedule_id]
        else:
            remaining = self._schedule(agent.agent_id)
        due = remaining[0]["at_sim_time_ms"] if remaining else None
        decision = {"source": "rule", "action": proposal.action.value, "target": proposal.target,
                    "summary": proposal.summary, "memory_refs": list(proposal.memory_refs)}
        agent.plan.update({"next_evaluation_at_sim_time_ms": due,
                           "last_proposal_command_id": command.command_id, "last_decision": decision})
        events = [self._draft(EventType.DECISION_RECORDED, {
            "agent_id": agent.agent_id, **decision, "schedule_id": schedule_id,
            "next_evaluation_at_sim_time_ms": due,
        }, command.command_id)]
        if same_destination:
            # A new entry for the same destination takes over the existing trip.
            agent.action_payload["schedule_id"] = schedule_id
        elif moving:
            segments = self._proposed_route(agent, proposal.target)
            if previous_action:
                agent.position = action_position(previous_action, self.sim_time_ms)
                events.append(self._draft(EventType.ACTION_INTERRUPTED, {
                    "agent_id": agent.agent_id, "action_id": previous_action["action_id"],
                    "reason": "schedule_changed", "position": agent.position,
                    "target_location_id": proposal.target,
                }, command.command_id))
            if not segments:
                # The turn point is already at the new destination.
                agent.location_id = proposal.target
                self._clear_action(agent)
                completed.append(schedule_id)
                return tuple(events)
            duration = sum(segment["duration_ms"] for segment in segments)
            agent.action_id = f"action-{uuid4().hex}"
            agent.action_type = "MOVE"
            agent.action_payload = {"from_location_id": agent.location_id,
                                    "to_location_id": proposal.target, "segments": segments,
                                    "schedule_id": schedule_id}
            if previous_action:
                agent.action_payload["replaces_action_id"] = previous_action["action_id"]
            agent.action_started_at_ms = self.sim_time_ms
            agent.action_ends_at_ms = self.sim_time_ms + duration
            events.append(self._draft(EventType.ACTION_STARTED, {
                "agent_id": agent.agent_id, **agent.current_action(),
                "schedule_id": schedule_id,
            }, command.command_id))
        return tuple(events)

    @staticmethod
    def _clear_action(agent: AgentRuntime) -> None:
        agent.action_id = None
        agent.action_type = None
        agent.action_payload = {}
        agent.action_started_at_ms = None
        agent.action_ends_at_ms = None

    def complete_action(self, command: CompleteActionCommand) -> tuple[EventDraft, ...]:
        self._require(command)
        agent = self.agents[command.agent_id]
        if command.action_id in agent.state.get("completed_action_ids", []):
            self.result_reason = "already_completed"
            return ()
        action = agent.current_action()
        agent.position = action_position(action, self.sim_time_ms)
        agent.location_id = action["to_location_id"]
        schedule_id = agent.action_payload.get("schedule_id")
        completed = agent.plan.setdefault("completed_schedule_ids", [])
        if schedule_id is not None and schedule_id not in completed:
            completed.append(schedule_id)
        agent.state.setdefault("completed_action_ids", []).append(command.action_id)
        self._clear_action(agent)
        return (self._draft(EventType.AGENT_ARRIVED, {
            "agent_id": agent.agent_id, "action_id": command.action_id,
            "location_id": agent.location_id, "schedule_id": schedule_id,
        }, command.command_id),)

    def create_memento(self) -> WorldMemento:
        raise NotImplementedError("History snapshots are outside W2")

    @classmethod
    def from_memento(cls, memento: WorldMemento, *, read_only: bool) -> "CampusWorld":
        raise NotImplementedError("History restoration is outside W2")

    def apply_event(self, event: DomainEvent) -> None:
        raise NotImplementedError("History replay is outside W2")

    def close_location(self, command: CloseLocationCommand) -> tuple[EventDraft, ...]:
        raise NotImplementedError("Location closure is outside W2")

    def change_activity_time(self, command: ChangeActivityTimeCommand) -> tuple[EventDraft, ...]:
        raise NotImplementedError("Activity changes are outside W2")
