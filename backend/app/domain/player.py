"""Rules shared by human control and autonomous decision workers."""
from app.domain.decisions import ActionProposal, ActionType, DecisionContext

PLAYER_GRACE_MS = 75_000


def player_id(snapshot: dict) -> str | None:
    if snapshot.get("schema_version") != 3:
        return None
    return next((a["agent_id"] for a in snapshot.get("agents", ()) if a.get("tier") == "player"), None)


def player_dialogue(context: DecisionContext) -> ActionProposal | None:
    """A deterministic social fallback when no model is available."""
    player = context.player_id
    if not player or player == context.agent_id or context.current_action:
        return None
    chat = context.active_conversation
    if chat:
        if chat.partner_agent_id != player or chat.turn >= chat.max_turns:
            return None
        last = chat.history[-1].message if chat.history else ""
        if any(x in last for x in ("再见", "回见", "拜拜")):
            line = "回见！祝你今天过得愉快。"
        elif "去哪" in last or "计划" in last:
            plan = context.next_schedule()
            place = next((p.name for p in context.known_locations
                          if plan and p.location_id == plan.target_location_id), None)
            line = f"我接下来要去{place}，一起走吗？" if place else "还没安排好，想在附近逛逛。你呢？"
        elif "名字" in last or "你是谁" in last:
            line = f"我叫{context.agent_name}，很高兴认识你！"
        elif "你好" in last or "嗨" in last:
            line = f"你好！我是{context.agent_name}。今天有什么计划？"
        else:
            line = f"你提到「{last[:28]}」，我有点好奇。能再讲讲吗？"
    else:
        if context.trigger_event_type not in ("AgentObserved", "RunStarted"):
            return None
        other = next((a for a in context.nearby_agents if a.agent_id == player), None)
        if not other or other.status not in ("idle", "waiting"):
            return None
        line = f"{other.name}，你好！我是{context.agent_name}，今天想去哪里？"
    return ActionProposal(
        agent_id=context.agent_id, action=ActionType.TALK, target=player, source="rule",
        summary="回应玩家" if chat else "向身边的玩家打招呼",
        message=line[:context.dialogue_max_message_chars],
        conversation_id=chat.conversation_id if chat else None,
        end_conversation=line.startswith("回见！"),
    )
