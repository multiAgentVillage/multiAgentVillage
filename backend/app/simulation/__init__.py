"""simulation —— 仿真运行时（核心，世界状态唯一写者，拥有决策契约）。

对外契约 ``WorldPorts``：submit_command / advance_time / read_state，
并发布 ``DecisionContext`` / ``ActionProposal`` 作为 cognition 消费的接缝契约。
"""
from app.simulation.commands import (
    CommandEnvelope,
    CommandKind,
    CommandReceipt,
    CommandStatus,
    PROPOSAL_VALIDITY_MS,
    WorldCommand,
)
from app.simulation.events import DomainEvent, EventDraft, EventType
from app.simulation.decisions import (
    ActionProposal,
    ActionType,
    ActiveConversationView,
    ConversationTurnView,
    CurrentMoveAction,
    DecisionContext,
    KnownActivityView,
    KnownLocation,
    MemoryImportanceUpdate,
    MemoryRefView,
    NearbyAgentView,
    OngoingStationaryAction,
    RuleScheduleItem,
    ScheduleUpdate,
)
from app.simulation.run_states import CampusRunState, Disposition, RunStatus, state_for_status
from app.simulation.rule_context import W2RuleContext
from app.simulation.memento import ReadOnlyView, WorldMemento
from app.simulation.errors import CommandDecodeError, CommandRejected
from app.simulation.world import (
    ActivityRuntime,
    AgentRuntime,
    ExecutionContext,
    LocationRuntime,
    World,
)
from app.simulation.campus_world import (
    CampusWorld,
    apply_schedule_updates_to_items,
    normalize_schedule_item,
)
from app.simulation.movement import action_position
from app.simulation.ports import (
    CommandCodec,
    CommandInbox,
    CommandRepository,
    ConsumerReceiptStore,
    EventPublisher,
    EventStore,
    OutboxStore,
    ReadService,
    RuleContextReader,
    SnapshotStore,
    TransactionalCommandWriter,
    UnitOfWork,
    WorldRepository,
)
from app.simulation.facade import SimulationFacade
from app.simulation.runs import CreateRunResult, CreationRunSummary, RunCreationService
from app.simulation.errors import RunNotFound

__all__ = [
    "CommandEnvelope", "CommandKind", "CommandReceipt", "CommandStatus",
    "PROPOSAL_VALIDITY_MS", "WorldCommand",
    "DomainEvent", "EventDraft", "EventType",
    "ActionProposal", "ActionType", "ActiveConversationView", "ConversationTurnView",
    "CurrentMoveAction", "DecisionContext", "KnownActivityView", "KnownLocation",
    "MemoryImportanceUpdate", "MemoryRefView", "NearbyAgentView",
    "OngoingStationaryAction", "RuleScheduleItem", "ScheduleUpdate",
    "CampusRunState", "Disposition", "RunStatus", "state_for_status", "W2RuleContext",
    "ReadOnlyView", "WorldMemento", "CommandDecodeError", "CommandRejected",
    "ActivityRuntime", "AgentRuntime", "ExecutionContext", "LocationRuntime", "World",
    "CampusWorld", "apply_schedule_updates_to_items", "normalize_schedule_item",
    "action_position",
    "CommandCodec", "CommandInbox", "CommandRepository", "ConsumerReceiptStore",
    "EventPublisher", "EventStore", "OutboxStore", "ReadService", "RuleContextReader",
    "SnapshotStore", "TransactionalCommandWriter", "UnitOfWork", "WorldRepository",
    "SimulationFacade", "CreateRunResult", "CreationRunSummary", "RunCreationService",
    "RunNotFound",
]
