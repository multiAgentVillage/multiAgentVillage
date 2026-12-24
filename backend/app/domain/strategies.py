"""GoF Strategy and the deterministic W2 campus schedule rule."""
from typing import Protocol

from app.domain.routine import routine
from app.domain.player import player_dialogue
from app.domain.world_objects.reaction import object_reaction
from app.domain.decisions import ActionProposal, ActionType, DecisionContext


class DecisionStrategy(Protocol):
    async def decide(self, context: DecisionContext) -> ActionProposal: ...


class RuleDecisionStrategy:
    async def decide(self, context: DecisionContext) -> ActionProposal:
        if dialogue := player_dialogue(context):
            return dialogue
        item = context.next_schedule()
        clock = context.campus_clock
        if clock and context.active_conversation:
            conv = context.active_conversation
            return ActionProposal(agent_id=context.agent_id, action=ActionType.WAIT, target=None,
                                  source="rule", summary="结束未能继续的交谈",
                                  conversation_id=conv.conversation_id, release_turn=conv.turn,
                                  release_partner=conv.partner_agent_id)
        if context.world_objects and (reaction := object_reaction(context)):
            return reaction
        if clock and not context.active_conversation:
            due = item.at_sim_time_ms if item else None
            hosting = context.ongoing_action and any(
                a.activity_id == context.ongoing_action.activity_id and a.host_agent_id == context.agent_id
                for a in context.known_activities
            )
            if hosting or due is None or due > context.sim_time_ms:
                if current := context.ongoing_action:
                    return ActionProposal(agent_id=context.agent_id, action=ActionType(current.type),
                                          target=current.activity_id, source="rule", summary="继续当前行为",
                                          continue_current=current.action_id)
                if context.current_action is None:
                    return routine(clock, context.sim_time_ms, context.seed, context.agent_id,
                                   context.initial_location_id or "", context.location_id,
                                   {p.location_id for p in context.known_locations if p.is_open},
                                   context.map_id, context.tile, context.last_routine_step, due)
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
