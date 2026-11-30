"""Unified compact JSON prompt builder and strict-core / tolerant-metadata response parser."""
from dataclasses import dataclass
import json
import re

from app.domain.decisions import (
    ActionProposal, ActionType, DecisionContext, MemoryImportanceUpdate,
)
from app.ports.model_gateway import InvalidModelOutput, ModelRequest

PROMPT_VERSION = "campus-v3-unified-1"
DEFAULT_MODEL_WAIT_DURATION_MS = 20000
MAX_WAIT_DURATION_MS = 300000
MIN_WAIT_DURATION_MS = 1000
MAX_SUMMARY_CHARS = 200
MAX_ACTIVITY_DESCRIPTION_CHARS = 120
MAX_LOCATION_NOTE_CHARS = 120
MAX_EMOJI_CHARS = 16
MAX_IMPORTANCE_UPDATES = 5
MAX_MEMORY_REFS = 12

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)

_SYSTEM_PROMPT = """你是校园多智能体仿真中的一名角色。请完全代入自己的人设、兴趣、目标、人际关系与记忆，根据当前所处时空与周边情况决定下一步唯一行动。

你必须且只能输出一个合法的 JSON 对象（禁止输出 Markdown 说明或额外文字），格式如下：
{
  "action": "MOVE | TALK | WAIT | JOIN_ACTIVITY",
  "target": "地点ID | 角色ID | 活动ID | null",
  "summary": "简短中文决策依据（<=80字）",
  "memory_refs": ["引用的memory_id，仅从记忆列表中选取"],
  "message": "当 action=TALK 时必填的纯文本中文台词（<=160字），其他动作填 null",
  "end_conversation": false,
  "conversation_id": "延续当前对话时填给定 conversation_id，新对话或其他动作填 null",
  "activity_description": "当 action=WAIT 或 JOIN_ACTIVITY 时填写具体活动描述（<=120字），其他填 null",
  "emoji": "可选单个状态表情（如 💬/☕/📚/🚶/🎉）",
  "duration_ms": 20000,
  "location_note": "可选：仅在 WAIT/JOIN_ACTIVITY 时于当前地点留下公开环境便签（<=120字），无需则填 null",
  "memory_importance_updates": [
    {"memory_id": "记忆ID", "importance": 8}
  ]
}

行动与硬性规则：
1. TALK：仅可向“周边可见角色”中状态不是 moving 的角色搭话，或回复“进行中的对话”里的对方；message 必须自然贴合人设且非空。若对话已达核心目的或即将达到轮次上限，请设 end_conversation=true 礼貌道别。
2. MOVE：target 必须是“可前往地点”中与当前位置不同的 location_id。若收到重要消息（例如活动改址、同伴邀约），应果断调整路线前往新地点。
3. WAIT：target 必须为 null；请给出具体 activity_description、emoji 与停留时长 duration_ms（建议 15000~40000 毫秒），如需提醒路过同学可写 location_note。
4. JOIN_ACTIVITY：仅当你已处于活动所在地点或区域时，才可选择该活动的 activity_id。
5. memory_importance_updates（可选，最多 5 条）：请结合自己的人设与目标，优先给标记为 [新记忆] 的记忆重评 1~10 整数重要度（1=琐碎日常，5=普通校园消息，8~10=直接影响个人目标或重要关系的关键线索）；旧记忆无明显变化无需重复输出。"""


@dataclass(frozen=True)
class ParsedLLMDecision:
    proposal: ActionProposal
    importance_updates: tuple[MemoryImportanceUpdate, ...] = ()


def _format_sim_time(ms: int) -> str:
    sec = max(0, ms) // 1000
    return f"{sec // 60:02d}:{sec % 60:02d} ({ms}ms)"


def build_decision_prompts(context: DecisionContext) -> tuple[str, str]:
    """Build compact (system_prompt, user_prompt) respecting max_input_tokens_per_call."""
    # Conservative Chinese/English mixed char budget (~1.7 chars/token).
    total_char_budget = max(1200, int(context.max_input_tokens_per_call * 1.7))
    user_budget = max(600, total_char_budget - len(_SYSTEM_PROMPT))

    lines: list[str] = []
    name = context.agent_name or context.agent_id
    lines.append(f"【角色】{name} (agent_id={context.agent_id})")
    if context.biography:
        lines.append(f"简介：{context.biography}")
    if context.interests:
        lines.append(f"兴趣：{'、'.join(context.interests)}")
    if context.goals:
        lines.append(f"目标：{'；'.join(context.goals)}")
    if context.relationships:
        rel_text = "；".join(f"{k}: {v}" for k, v in context.relationships.items())
        lines.append(f"人际关系：{rel_text}")

    place_desc = context.location_name or context.location_id or "移动途中"
    if context.arena_name or context.arena_id:
        place_desc += f"（区域: {context.arena_name or context.arena_id}）"
    lines.append(f"\n【当前时空】仿真时间 {_format_sim_time(context.sim_time_ms)} | 位置：{place_desc}")
    if context.current_action is not None:
        lines.append(
            f"当前状态：正在从 {context.current_action.from_location_id} 移动前往 "
            f"{context.current_action.to_location_id}（如需中途改道可直接 MOVE 新目标）"
        )
    if context.trigger_summary:
        lines.append(f"本轮触发：{context.trigger_summary}")

    next_sched = context.next_schedule()
    if next_sched is not None:
        loc_map = {loc.location_id: loc.name for loc in context.known_locations}
        target_label = loc_map.get(next_sched.target_location_id, next_sched.target_location_id)
        due_hint = "已到点" if next_sched.at_sim_time_ms <= context.sim_time_ms else f"计划于 {_format_sim_time(next_sched.at_sim_time_ms)}"
        lines.append(f"待办日程提示：{due_hint} 前往 {target_label} ({next_sched.target_location_id})（可根据最新对话/线索自主决定遵循或改道）")

    if context.active_conversation is not None:
        conv = context.active_conversation
        lines.append(
            f"\n【进行中的对话】conversation_id={conv.conversation_id} | "
            f"对方={conv.partner_name} ({conv.partner_agent_id}) | "
            f"已进行第 {conv.turn}/{conv.max_turns} 轮"
            "（对话进行中仅可选择 TALK 回复或 MOVE 离开结束对话，请勿选择 WAIT/JOIN_ACTIVITY）"
        )
        if conv.turn + 1 >= conv.max_turns:
            lines.append("提示：本轮为最后一轮对话，若使用 TALK 回复请务必设 end_conversation=true。")
        for turn in conv.history[-6:]:
            lines.append(f"  - {turn.speaker}：{turn.message}")

    if context.nearby_agents:
        lines.append("\n【周边可见角色（同区域视距内）】")
        for peer in context.nearby_agents:
            talkable = "可搭话" if peer.status != "moving" else "移动中(不可直接TALK)"
            extra = f"，正在：{peer.activity_description}" if peer.activity_description else ""
            lines.append(
                f"  - {peer.name} (agent_id={peer.agent_id}) | 状态={peer.status}({talkable}) | "
                f"距离={peer.distance_tiles:.1f}格{extra}"
            )
    else:
        lines.append("\n【周边可见角色】无")

    if context.nearby_notes:
        lines.append("\n【当前区域公开环境便签】")
        for note in context.nearby_notes[-6:]:
            lines.append(f"  - {note}")

    if context.known_activities:
        lines.append("\n【校园活动】")
        for act in context.known_activities:
            here = "【就在当前区域，可直接JOIN_ACTIVITY】" if (
                act.location_id == context.location_id
                or (context.arena_id is not None and act.arena_id == context.arena_id)
            ) else f"位于 {act.location_name} ({act.location_id})"
            lines.append(
                f"  - {act.name} (activity_id={act.activity_id}) | {here} | "
                f"{_format_sim_time(act.starts_at_ms)}~{_format_sim_time(act.ends_at_ms)}"
            )

    open_locations = [loc for loc in context.known_locations if loc.is_open]
    if open_locations:
        loc_entries = [
            f"{loc.location_id}({loc.name})"
            for loc in open_locations
            if loc.location_id != context.location_id or context.current_action is not None
        ]
        lines.append(f"\n【可前往地点】{', '.join(loc_entries)}")

    if context.retrieved_memories:
        lines.append("\n【相关记忆（Top-K）】")
        for mem in context.retrieved_memories:
            tag = "[新记忆]" if mem.is_new else ""
            lines.append(
                f"  - {mem.memory_id}{tag} [重要度:{mem.importance}/10, t={mem.sim_time_ms}ms] {mem.content}"
            )

    user_prompt = "\n".join(lines)
    if len(user_prompt) > user_budget:
        user_prompt = user_prompt[: user_budget - 3] + "..."
    return _SYSTEM_PROMPT, user_prompt


def build_decision_request(context: DecisionContext) -> ModelRequest:
    system_prompt, user_prompt = build_decision_prompts(context)
    return ModelRequest(
        system_prompt=system_prompt,
        prompt=user_prompt,
        max_output_tokens=context.max_output_tokens_per_call,
        json_mode=True,
        temperature=0.7,
    )


def _extract_json_object(raw_text: str) -> dict:
    cleaned = raw_text.strip()
    if not cleaned:
        raise InvalidModelOutput("model output is empty")
    match = _FENCE_RE.search(cleaned)
    candidate = match.group(1).strip() if match else cleaned
    try:
        parsed = json.loads(candidate)
    except ValueError:
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start == -1 or end <= start:
            raise InvalidModelOutput("model output does not contain a JSON object")
        try:
            parsed = json.loads(candidate[start : end + 1])
        except ValueError as error:
            raise InvalidModelOutput("model output JSON parse failed") from error
    if not isinstance(parsed, dict):
        raise InvalidModelOutput("model output root must be a JSON object")
    return parsed


def _clean_text(value: object, max_chars: int) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    if not stripped:
        return None
    if len(stripped) > max_chars:
        return stripped[:max_chars]
    return stripped


def _parse_importance_updates(
    raw: object,
    allowed_memory_ids: set[str],
) -> tuple[MemoryImportanceUpdate, ...]:
    if not isinstance(raw, list) or not allowed_memory_ids:
        return ()
    seen: set[str] = set()
    updates: list[MemoryImportanceUpdate] = []
    for entry in raw:
        if len(updates) >= MAX_IMPORTANCE_UPDATES:
            break
        if not isinstance(entry, dict):
            continue
        mem_id = entry.get("memory_id")
        score = entry.get("importance")
        if not isinstance(mem_id, str) or mem_id not in allowed_memory_ids or mem_id in seen:
            continue
        if not isinstance(score, int) or isinstance(score, bool) or not (1 <= score <= 10):
            continue
        seen.add(mem_id)
        updates.append(MemoryImportanceUpdate(memory_id=mem_id, importance=score))
    return tuple(updates)


def parse_llm_decision(raw_text: str, context: DecisionContext) -> ParsedLLMDecision:
    """Strict-core + tolerant-metadata parser matching v3-contracts.md §6.3."""
    data = _extract_json_object(raw_text)

    raw_action = data.get("action")
    if not isinstance(raw_action, str):
        raise InvalidModelOutput("missing or invalid action")
    try:
        action = ActionType(raw_action.strip().upper())
    except ValueError as error:
        raise InvalidModelOutput(f"unsupported action: {raw_action!r}") from error

    raw_target = data.get("target")
    target: str | None
    if raw_target is None:
        target = None
    elif isinstance(raw_target, str):
        target = raw_target.strip() or None
    else:
        raise InvalidModelOutput("target must be string or null")

    # Core strict validation per action type
    open_location_ids = {loc.location_id for loc in context.known_locations if loc.is_open}
    talkable_ids = {peer.agent_id for peer in context.nearby_agents if peer.status != "moving"}
    if context.active_conversation is not None:
        talkable_ids.add(context.active_conversation.partner_agent_id)

    message: str | None = None
    end_conversation = False
    conversation_id: str | None = None
    activity_description: str | None = None
    duration_ms: int | None = None
    location_note: str | None = None
    emoji = _clean_text(data.get("emoji"), MAX_EMOJI_CHARS)

    if action == ActionType.MOVE:
        if target is None or target not in open_location_ids:
            raise InvalidModelOutput(f"invalid MOVE target: {target!r}")
        if context.current_action is None and target == context.location_id:
            raise InvalidModelOutput("MOVE target equals current stationary location")

    elif action == ActionType.TALK:
        if context.current_action is not None:
            raise InvalidModelOutput("cannot TALK while moving")
        if target is None or target == context.agent_id or target not in talkable_ids:
            raise InvalidModelOutput(f"invalid or non-nearby TALK target: {target!r}")
        message = _clean_text(data.get("message"), context.dialogue_max_message_chars)
        if message is None:
            raise InvalidModelOutput("TALK requires non-empty message")
        raw_end = data.get("end_conversation")
        end_conversation = bool(raw_end) if isinstance(raw_end, bool) else False
        if context.active_conversation is not None and context.active_conversation.partner_agent_id == target:
            if context.active_conversation.turn >= context.dialogue_max_turns:
                raise InvalidModelOutput("dialogue turn limit already reached")
            conversation_id = context.active_conversation.conversation_id
            if context.active_conversation.turn + 1 >= context.dialogue_max_turns:
                end_conversation = True
        else:
            raw_conv = data.get("conversation_id")
            if isinstance(raw_conv, str) and raw_conv.strip() and len(raw_conv.strip()) <= 128:
                conversation_id = raw_conv.strip()

    elif action == ActionType.WAIT:
        if context.current_action is not None:
            raise InvalidModelOutput("cannot WAIT while moving")
        if target is not None:
            raise InvalidModelOutput(f"WAIT target must be null, got {target!r}")
        activity_description = _clean_text(data.get("activity_description"), MAX_ACTIVITY_DESCRIPTION_CHARS)
        raw_dur = data.get("duration_ms")
        if isinstance(raw_dur, int) and not isinstance(raw_dur, bool) and raw_dur > 0:
            duration_ms = max(MIN_WAIT_DURATION_MS, min(MAX_WAIT_DURATION_MS, raw_dur))
        else:
            duration_ms = DEFAULT_MODEL_WAIT_DURATION_MS
        if context.location_id is not None:
            location_note = _clean_text(data.get("location_note"), MAX_LOCATION_NOTE_CHARS)

    elif action == ActionType.JOIN_ACTIVITY:
        if context.current_action is not None:
            raise InvalidModelOutput("cannot JOIN_ACTIVITY while moving")
        if target is None:
            raise InvalidModelOutput("JOIN_ACTIVITY requires target")
        matched = next(
            (
                act for act in context.known_activities
                if act.activity_id == target or act.location_id == target
            ),
            None,
        )
        if matched is None:
            raise InvalidModelOutput(f"unknown activity target: {target!r}")
        same_loc = context.location_id == matched.location_id
        same_arena = context.arena_id is not None and context.arena_id == matched.arena_id
        if not (same_loc or same_arena):
            raise InvalidModelOutput(f"actor is not nearby activity {matched.activity_id}")
        target = matched.activity_id
        activity_description = _clean_text(data.get("activity_description"), MAX_ACTIVITY_DESCRIPTION_CHARS)
        raw_dur = data.get("duration_ms")
        if isinstance(raw_dur, int) and not isinstance(raw_dur, bool) and raw_dur > 0:
            duration_ms = max(MIN_WAIT_DURATION_MS, min(MAX_WAIT_DURATION_MS, raw_dur))
        if context.location_id is not None:
            location_note = _clean_text(data.get("location_note"), MAX_LOCATION_NOTE_CHARS)

    # Tolerant metadata normalization
    allowed_memory_ids = {mem.memory_id for mem in context.retrieved_memories}
    raw_refs = data.get("memory_refs")
    memory_refs: list[str] = []
    if isinstance(raw_refs, list):
        for ref in raw_refs:
            if isinstance(ref, str) and ref in allowed_memory_ids and ref not in memory_refs:
                memory_refs.append(ref)
                if len(memory_refs) >= MAX_MEMORY_REFS:
                    break

    summary = _clean_text(data.get("summary"), MAX_SUMMARY_CHARS)
    if summary is None:
        if action == ActionType.TALK:
            summary = f"与{target}交流"
        elif action == ActionType.MOVE:
            loc_name = next((loc.name for loc in context.known_locations if loc.location_id == target), target)
            summary = f"前往{loc_name}"
        elif action == ActionType.JOIN_ACTIVITY:
            summary = activity_description or f"参加活动{target}"
        else:
            summary = activity_description or "在当前位置停留片刻"

    proposal = ActionProposal(
        agent_id=context.agent_id,
        action=action,
        target=target,
        source="model",
        summary=summary,
        memory_refs=tuple(memory_refs),
        message=message,
        end_conversation=end_conversation,
        conversation_id=conversation_id,
        activity_description=activity_description,
        emoji=emoji,
        duration_ms=duration_ms,
        location_note=location_note,
    )
    importance_updates = _parse_importance_updates(
        data.get("memory_importance_updates"),
        allowed_memory_ids,
    )
    return ParsedLLMDecision(proposal=proposal, importance_updates=importance_updates)
