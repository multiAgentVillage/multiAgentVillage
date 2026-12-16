"""GoF Strategy and the deterministic W2 campus schedule rule. 规范位置：app.cognition.strategies。"""
from typing import Protocol

from app.simulation.decisions import ActionProposal, ActionType, DecisionContext


class DecisionStrategy(Protocol):
    async def decide(self, context: DecisionContext) -> ActionProposal: ...


class RuleDecisionStrategy:
    async def decide(self, context: DecisionContext) -> ActionProposal:
        item = context.next_schedule()
        action = ActionType.WAIT
        target = None
        if item is None:
            reason = "当前没有未完成的日程"
        elif item.at_sim_time_ms > context.sim_time_ms:
            reason = "等待日程开始"
        elif context.current_action is None and item.target_location_id == context.location_id:
            reason = "已在日程目标地点"
        else:
            action = ActionType.MOVE
            target = item.target_location_id
            name = next((place.name for place in context.known_locations if place.location_id == target), target)
            reason = f"日程已到，前往{name}"
            if context.current_action and target != context.current_action.to_location_id:
                reason = f"新日程已到，改道前往{name}"
        return ActionProposal(agent_id=context.agent_id, action=action, target=target, source="rule", summary=reason)
