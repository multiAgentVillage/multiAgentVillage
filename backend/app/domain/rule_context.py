"""Compatibility imports for the A runtime's rule context reader."""
from app.domain.decisions import (
    ActionSegment, ActiveConversationView, ConversationTurnView, CurrentMoveAction,
    DecisionContext, KnownActivityView, KnownLocation, MemoryImportanceUpdate,
    MemoryRefView, NearbyAgentView, OngoingStationaryAction, RuleScheduleItem, ScheduleUpdate,
)

W2RuleContext = DecisionContext

__all__ = [
    "ActionSegment", "ActiveConversationView", "ConversationTurnView", "CurrentMoveAction",
    "DecisionContext", "KnownActivityView", "KnownLocation", "MemoryImportanceUpdate",
    "MemoryRefView", "NearbyAgentView", "OngoingStationaryAction", "RuleScheduleItem",
    "ScheduleUpdate", "W2RuleContext",
]
