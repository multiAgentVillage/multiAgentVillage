"""Deterministic policy for the existing strategy's idle decision point."""
from app.domain.decisions import ActionProposal, ActionType, DecisionContext
from .visibility import reachable


def object_reaction(context: DecisionContext) -> ActionProposal | None:
    options = context.object_settings
    if (not options or not options.reacts or context.current_action or context.ongoing_action
            or context.active_conversation or not context.tile):
        return None
    held = next((o for o in context.world_objects if o.holder_id == context.agent_id), None)
    if held:
        if context.trigger_event_type == "AgentArrived" and (held.visibility == "public" or context.arena_id):
            return ActionProposal(agent_id=context.agent_id, action=ActionType.PLACE, target=held.object_id,
                                  object_version=held.version, source="rule", summary=f"到达后放下{held.name}")
        return None
    item = context.next_schedule()
    if not options.allow_agent_pickup or (item and item.at_sim_time_ms <= context.sim_time_ms):
        return None
    # Only collect first placements. Never bounce a dropped item.
    for obj in context.world_objects:
        if obj.version == 1 and reachable(obj, context.arena_id, context.tile):
            return ActionProposal(agent_id=context.agent_id, action=ActionType.PICK_UP, target=obj.object_id,
                                  object_version=obj.version, source="rule", summary=f"拾起{obj.name}")
    return None
