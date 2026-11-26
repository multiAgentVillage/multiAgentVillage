"""Compatibility imports for the A runtime's rule context reader."""
from app.domain.decisions import (
    ActionSegment, CurrentMoveAction, DecisionContext, KnownLocation, RuleScheduleItem,
)

W2RuleContext = DecisionContext

__all__ = ["ActionSegment", "CurrentMoveAction", "KnownLocation", "RuleScheduleItem", "W2RuleContext"]
