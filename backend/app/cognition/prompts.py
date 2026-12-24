"""Unified compact JSON prompt builder, Stage 1 planner prompt, and tolerant-metadata parsers."""
from typing import get_args
from app.cognition.campus_prompts import campus_prompts
from app.cognition.continuity import history, personal_changes
from app.cognition.object_prompts import object_lines, object_rules, parse_object_action
from app.domain.activities import HOST_WAIT_MINUTES
from app.domain.decisions import ActivityKind
from app.domain.maps import load_map_manifest
from dataclasses import dataclass
import json
import re
from uuid import uuid4

from app.domain.decisions import (
    ActionProposal, ActionType, DecisionContext, KnownActivityView, MemoryImportanceUpdate, ScheduleUpdate,
)
from app.ports.model_gateway import InvalidModelOutput, ModelRequest

PROMPT_VERSION = "campus-v3-unified-2"
PLAN_PROMPT_VERSION = "campus-v3-plan-1"
DEFAULT_MODEL_WAIT_DURATION_MS = 20000
MAX_WAIT_DURATION_MS = 300000
MIN_WAIT_DURATION_MS = 1000
MAX_SUMMARY_CHARS = 200
MAX_ACTIVITY_DESCRIPTION_CHARS = 120
MAX_LOCATION_NOTE_CHARS = 120
MAX_EMOJI_CHARS = 16
MAX_IMPORTANCE_UPDATES = 5
MAX_MEMORY_REFS = 12
MAX_SCHEDULE_UPDATES_PER_DECISION = 5
MAX_PLAN_ITEMS = 4
MAX_DISPLAY_SCHEDULES = 8
MAX_SCHEDULE_DESCRIPTION_CHARS = 80
MIN_SCHEDULE_LEAD_SECONDS = 15
MAX_SCHEDULE_HORIZON_SECONDS = 600
PLAN_MAX_OUTPUT_TOKENS = 350

_PRIORITY_LABELS = {"high": "高", "normal": "中", "low": "低"}
_VALID_PRIORITIES = ("high", "normal", "low")

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)
_EMOJI_BASE = (
    r"(?:[\U0001F1E6-\U0001F1FF]{2}"
    r"|[\U0001F300-\U0001FAFF\U0001F000-\U0001F0FF\u2600-\u27BF\u2300-\u23FF\u2B00-\u2BFF"
    r"\u203C\u2049\u2122\u2139\u2194-\u2199\u21A9-\u21AA\u25AA-\u25AB\u25B6\u25C0\u25FB-\u25FE\u3030\u303D\u3297\u3299]"
    r"\uFE0F?[\U0001F3FB-\U0001F3FF]?)"
)
_EMOJI_CLUSTER_RE = re.compile(rf"{_EMOJI_BASE}(?:\u200D{_EMOJI_BASE})*")
_DEFAULT_WAIT_EMOJI: dict[str, str] = {
    "sleep": "😴",
    "rest": "🛋️",
    "meal": "🍽️",
    "wash": "🧼",
    "study": "📖",
    "work": "💻",
    "leisure": "☕",
    "other": "💭",
}

_PLAN_SYSTEM_PROMPT = """你是校园多智能体仿真中的日程规划模块。请完全代入该角色的人设、兴趣、目标、人际关系与最新记忆，为其接下来 1~5 分钟的校园生活规划 2~4 个有节奏、不同地点的后续日程块，避免反复原地停留或陷入单一话题死循环。

你必须且只能输出一个合法的 JSON 对象（禁止输出 Markdown 说明或额外文字），格式如下：
{
  "schedule_items": [
    {
      "after_seconds": 45,
      "target_location_id": "必须来自可前往开放地点的 location_id",
      "description": "到达后准备做的具体事项（<=80字）",
      "priority": "high | normal | low"
    }
  ]
}

规划硬性规则：
1. 规划 2~4 条，after_seconds 取值 20~360 秒并按时间递增拉开节奏（如 35s、110s、210s）。
2. target_location_id 必须严格来自“可前往地点”中的 location_id，优先安排贴合目标、兴趣或即将开始的校园活动的不同地点。
3. 重要目标或约好的校园活动设 priority="high"，日常自习/就餐/放松设 "normal" 或 "low"。"""

_SYSTEM_PROMPT = """你是校园多智能体仿真中的一名角色。请完全代入自己的人设、兴趣、目标、人际关系、后续日程与记忆，根据当前所处时空与周边情况决定下一步唯一行动。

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
  ],
  "schedule_updates": [
    {"op": "add", "after_seconds": 60, "target_location_id": "地点ID", "description": "具体安排（<=80字）", "priority": "high"},
    {"op": "update", "schedule_id": "已有日程ID", "after_seconds": 90, "target_location_id": "新地点ID"},
    {"op": "cancel", "schedule_id": "已有日程ID"}
  ]
}

行动与硬性规则：
1. TALK：仅可向“周边可见角色”中状态不是 moving 的角色搭话，或回复“进行中的对话”里的对方；message 必须自然贴合人设且非空。若对话已达核心目的或即将达到轮次上限，请设 end_conversation=true 礼貌道别。刚结束对话后请推进后续日程或转换场景，避免原地重复搭话。
2. MOVE：target 必须是“可前往地点”中与当前位置不同的 location_id（若已在移动途中，输出原目标即继续当前路线，输出新目标即中途改道）。若收到重要消息（例如活动改址、同伴邀约），应果断调整路线前往新地点。
3. WAIT：target 必须为 null；请给出具体 activity_description、emoji 与停留时长 duration_ms（建议 15000~40000 毫秒），如需提醒路过同学可写 location_note。若当前正在停留中被日程到点唤醒，可输出 WAIT 续留或改用 MOVE/TALK 切换。
4. JOIN_ACTIVITY：仅当你已处于活动所在地点或区域时，才可选择该活动的 activity_id。
5. memory_importance_updates（可选，最多 5 条）：请结合自己的人设与目标，优先给标记为 [新记忆] 的记忆重评 1~10 整数重要度（1=琐碎日常，5=普通校园消息，8~10=直接影响个人目标或重要关系的关键线索）；旧记忆无明显变化无需重复输出。
6. schedule_updates（可选，最多 5 条）：当聊天、通知或便签带来新安排/改址/邀约时，可顺手通过 add（填 after_seconds、target_location_id、description、priority）、update（填已有 schedule_id 及变更字段）或 cancel（填已有 schedule_id）实时维护你的后续日程；无需调整时省略或填 []。"""


@dataclass(frozen=True)
class ParsedLLMDecision:
    proposal: ActionProposal
    importance_updates: tuple[MemoryImportanceUpdate, ...] = ()


def _format_sim_time(ms: int) -> str:
    sec = max(0, ms) // 1000
    return f"{sec // 60:02d}:{sec % 60:02d} ({ms}ms)"


def _format_schedule_lines(context: DecisionContext) -> list[str]:
    pending = context.pending_schedules()[:MAX_DISPLAY_SCHEDULES]
    if not pending:
        return ["【我的后续日程（固定板块）】暂无待办日程"]
    loc_map = {loc.location_id: loc.name for loc in context.known_locations}
    out = ["【我的后续日程（固定板块，不受记忆挤压，可根据新情报自主遵循、改期或取消）】"]
    for item in pending:
        target_label = loc_map.get(item.target_location_id, item.target_location_id)
        if item.at_sim_time_ms <= context.sim_time_ms:
            time_hint = "已到点"
        else:
            remain_sec = max(1, (item.at_sim_time_ms - context.sim_time_ms) // 1000)
            time_hint = f"约{remain_sec}秒后 ({_format_sim_time(item.at_sim_time_ms)})"
        prio_label = _PRIORITY_LABELS.get(item.priority, "中")
        desc = f" | 事项：{item.description}" if item.description else ""
        out.append(
            f"  - [{item.schedule_id}] {time_hint} | 前往 {target_label} ({item.target_location_id}) "
            f"| 优先级:{prio_label}{desc}"
        )
    return out


def build_plan_prompts(context: DecisionContext) -> tuple[str, str]:
    """Build compact (system_prompt, user_prompt) for Stage 1 dedicated batch schedule planning."""
    if context.campus_clock:
        return campus_prompts(context, planning=True)
    total_char_budget = max(1200, int(context.max_input_tokens_per_call * 1.7))
    user_budget = max(600, total_char_budget - len(_PLAN_SYSTEM_PROMPT))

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

    place_desc = context.location_name or context.location_id or "校园内"
    if context.arena_name or context.arena_id:
        place_desc += f"（区域: {context.arena_name or context.arena_id}）"
    lines.append(f"\n【当前时空】仿真时间 {_format_sim_time(context.sim_time_ms)} | 当前位置：{place_desc}")
    if context.trigger_summary:
        lines.append(f"当前触发：{context.trigger_summary}")

    pending = context.pending_schedules()
    if pending:
        lines.append("\n【已有待处理日程】")
        loc_map = {loc.location_id: loc.name for loc in context.known_locations}
        for item in pending[:4]:
            target_label = loc_map.get(item.target_location_id, item.target_location_id)
            desc = f"（{item.description}）" if item.description else ""
            lines.append(f"  - [{item.schedule_id}] {_format_sim_time(item.at_sim_time_ms)} 前往 {target_label}{desc}")

    if context.known_activities:
        lines.append("\n【校园活动】")
        for act in context.known_activities:
            if act.starts_at_ms > context.sim_time_ms:
                rel = f"约{(act.starts_at_ms - context.sim_time_ms) // 1000}秒后开始"
            elif act.ends_at_ms > context.sim_time_ms:
                rel = f"进行中，约{(act.ends_at_ms - context.sim_time_ms) // 1000}秒后结束"
            else:
                rel = "已接近尾声"
            lines.append(
                f"  - {act.name} (location_id={act.location_id}, {act.location_name}) | {rel} | "
                f"{_format_sim_time(act.starts_at_ms)}~{_format_sim_time(act.ends_at_ms)}"
            )

    if context.retrieved_memories:
        lines.append("\n【近期关键记忆】")
        for mem in context.retrieved_memories[:6]:
            lines.append(f"  - [重要度:{mem.importance}/10] {mem.content}")

    open_locations = [loc for loc in context.known_locations if loc.is_open]
    if open_locations:
        loc_entries = [f"{loc.location_id}({loc.name})" for loc in open_locations]
        lines.append(f"\n【可前往地点】{', '.join(loc_entries)}")

    user_prompt = "\n".join(lines)
    if len(user_prompt) > user_budget:
        user_prompt = user_prompt[: user_budget - 3] + "..."
    return _PLAN_SYSTEM_PROMPT, user_prompt


def build_plan_request(context: DecisionContext) -> ModelRequest:
    system_prompt, user_prompt = build_plan_prompts(context)
    return ModelRequest(
        history=history(context),
        system_prompt=system_prompt,
        prompt=user_prompt,
        max_output_tokens=min(context.max_output_tokens_per_call, 2048 if context.campus_clock else PLAN_MAX_OUTPUT_TOKENS),
        json_mode=True,
        temperature=0.7,
    )


def build_decision_prompts(context: DecisionContext) -> tuple[str, str]:
    """Build compact (system_prompt, user_prompt) respecting max_input_tokens_per_call."""
    # Conservative Chinese/English mixed char budget (~1.7 chars/token).
    if context.campus_clock:
        return campus_prompts(context, planning=False)
    total_char_budget = max(1200, int(context.max_input_tokens_per_call * 1.7))
    system = _SYSTEM_PROMPT + object_rules(context)
    user_budget = max(600, total_char_budget - len(system))

    lines = object_lines(context)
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
            f"{context.current_action.to_location_id}"
            "（若决定继续原路线请输出 MOVE 原目标地点；若中途改道请输出 MOVE 新地点）"
        )
    elif context.ongoing_action is not None:
        rem_sec = max(0, (context.ongoing_action.ends_at_ms - context.sim_time_ms) // 1000)
        act_label = "校园活动" if context.ongoing_action.type == "JOIN_ACTIVITY" else "停留活动"
        desc = context.ongoing_action.description or act_label
        lines.append(
            f"当前状态：正在进行{act_label}「{desc}」（约剩{rem_sec}秒结束；"
            "可输出 WAIT/JOIN_ACTIVITY 继续当前活动，也可直接 MOVE 或 TALK 切换行动）"
        )
    if context.trigger_summary:
        lines.append(f"本轮触发：{context.trigger_summary}")

    # Fixed schedule board placed before memories so high-frequency chat never crowds it out.
    lines.append("")
    lines.extend(_format_schedule_lines(context))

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

    if context.arena_environment_info:
        lines.append("\n【当前区域环境概况（只读）】")
        for info in context.arena_environment_info:
            lines.append(f"  - {info}")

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

    if context.retrieved_memories:
        lines.append("\n【相关记忆（Top-K）】")
        for mem in context.retrieved_memories:
            tag = "[新记忆]" if mem.is_new else ""
            lines.append(
                f"  - {mem.memory_id}{tag} [重要度:{mem.importance}/10, t={mem.sim_time_ms}ms] {mem.content}"
            )

    open_locations = [loc for loc in context.known_locations if loc.is_open]
    if open_locations:
        loc_entries = [
            f"{loc.location_id}({loc.name})"
            for loc in open_locations
            if loc.location_id != context.location_id or context.current_action is not None
        ]
        lines.append(f"\n【可前往地点】{', '.join(loc_entries)}")

    user_prompt = "\n".join(lines)
    if len(user_prompt) > user_budget:
        user_prompt = user_prompt[: user_budget - 3] + "..."
    return system, user_prompt


def build_decision_request(context: DecisionContext) -> ModelRequest:
    system_prompt, user_prompt = build_decision_prompts(context)
    return ModelRequest(
        history=history(context),
        system_prompt=system_prompt,
        prompt=user_prompt,
        max_output_tokens=min(768, context.max_output_tokens_per_call) if context.campus_clock else context.max_output_tokens_per_call,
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


def _clean_emoji(value: object) -> str | None:
    """Extract at most one valid pictographic emoji cluster; never pass prose/dialogue."""
    if not isinstance(value, str):
        return None
    match = _EMOJI_CLUSTER_RE.search(value.strip())
    if not match:
        return None
    glyph = match.group(0)
    return glyph if len(glyph) <= MAX_EMOJI_CHARS else None


def _parse_future_time_ms(entry: dict, sim_time_ms: int, clock=None) -> int | None:
    if clock:
        if ("at" in entry) == ("after_minutes" in entry):
            return None
        try:
            if "at" in entry:
                at = clock.at(entry["at"])
            else:
                minutes = entry["after_minutes"]
                if type(minutes) is not int or minutes < 1:
                    return None
                at = sim_time_ms + clock.duration(minutes)
                clock.now(at)
            return at if at > sim_time_ms else None
        except (ValueError, OverflowError):
            return None
    """Prefer relative after_seconds clamped to [15s, 600s]; tolerantly accept valid future at_sim_time_ms."""
    min_ms = sim_time_ms + MIN_SCHEDULE_LEAD_SECONDS * 1000
    max_ms = sim_time_ms + MAX_SCHEDULE_HORIZON_SECONDS * 1000
    raw_after = entry.get("after_seconds")
    if isinstance(raw_after, (int, float)) and not isinstance(raw_after, bool):
        clamped_sec = max(MIN_SCHEDULE_LEAD_SECONDS, min(MAX_SCHEDULE_HORIZON_SECONDS, int(round(raw_after))))
        return sim_time_ms + clamped_sec * 1000
    raw_at = entry.get("at_sim_time_ms")
    if isinstance(raw_at, int) and not isinstance(raw_at, bool) and raw_at > sim_time_ms:
        return max(min_ms, min(max_ms, raw_at))
    return None


def _parse_priority(raw: object) -> str | None:
    if isinstance(raw, str):
        val = raw.strip().lower()
        if val in _VALID_PRIORITIES:
            return val
    return None


def parse_llm_plan(raw_text: str, context: DecisionContext) -> tuple[ScheduleUpdate, ...]:
    """Tolerant parser for Stage 1 batch schedule planning output."""
    data = _extract_json_object(raw_text)
    raw_items = data.get("schedule_items")
    if not isinstance(raw_items, list):
        if context.campus_clock:
            raise InvalidModelOutput("missing schedule_items")
        return ()
    open_location_ids = {loc.location_id for loc in context.known_locations if loc.is_open}
    updates: list[ScheduleUpdate] = []
    for entry in raw_items:
        if len(updates) >= (20 if context.campus_clock else MAX_PLAN_ITEMS):
            break
        if not isinstance(entry, dict):
            continue
        target = entry.get("target_location_id")
        if not isinstance(target, str) or target.strip() not in open_location_ids:
            continue
        at_ms = _parse_future_time_ms(entry, context.sim_time_ms, context.campus_clock)
        if at_ms is None:
            continue
        description = _clean_text(entry.get("description"), MAX_SCHEDULE_DESCRIPTION_CHARS) or ""
        priority = _parse_priority(entry.get("priority")) or "normal"
        updates.append(ScheduleUpdate(
            op="add",
            schedule_id=f"dyn-{uuid4().hex[:10]}",
            at_sim_time_ms=at_ms,
            target_location_id=target.strip(),
            description=description,
            priority=priority,
            source="plan",
        ))
    if context.campus_clock and raw_items and not updates:
        raise InvalidModelOutput("no valid schedule items")
    return tuple(updates)


def _parse_schedule_updates(raw: object, context: DecisionContext) -> tuple[ScheduleUpdate, ...]:
    """Tolerant metadata parser for real-time schedule_updates inside unified decision JSON."""
    if not isinstance(raw, list):
        return ()
    open_location_ids = {loc.location_id for loc in context.known_locations if loc.is_open}
    allowed_ids = {item.schedule_id for item in context.pending_schedules()}
    updates: list[ScheduleUpdate] = []
    for entry in raw:
        if len(updates) >= (10 if context.campus_clock else MAX_SCHEDULE_UPDATES_PER_DECISION):
            break
        if not isinstance(entry, dict):
            continue
        raw_op = entry.get("op")
        if not isinstance(raw_op, str):
            continue
        op = raw_op.strip().lower()
        if op == "add":
            target = entry.get("target_location_id")
            if not isinstance(target, str) or target.strip() not in open_location_ids:
                continue
            at_ms = _parse_future_time_ms(entry, context.sim_time_ms, context.campus_clock)
            if at_ms is None:
                continue
            new_id = f"dyn-{uuid4().hex[:10]}"
            allowed_ids.add(new_id)
            updates.append(ScheduleUpdate(
                op="add",
                schedule_id=new_id,
                at_sim_time_ms=at_ms,
                target_location_id=target.strip(),
                description=_clean_text(entry.get("description"), MAX_SCHEDULE_DESCRIPTION_CHARS) or "",
                priority=_parse_priority(entry.get("priority")) or "normal",
                source="adjusted",
            ))
        elif op == "update":
            sid = entry.get("schedule_id")
            if not isinstance(sid, str) or sid.strip() not in allowed_ids:
                continue
            sid = sid.strip()
            target_val: str | None = None
            if "target_location_id" in entry and entry["target_location_id"] is not None:
                raw_target = entry["target_location_id"]
                if not isinstance(raw_target, str) or raw_target.strip() not in open_location_ids:
                    continue
                target_val = raw_target.strip()
            at_ms = _parse_future_time_ms(entry, context.sim_time_ms, context.campus_clock)
            if context.campus_clock and ("at" in entry or "after_minutes" in entry) and at_ms is None:
                continue
            desc = _clean_text(entry.get("description"), MAX_SCHEDULE_DESCRIPTION_CHARS) if "description" in entry else None
            prio = _parse_priority(entry.get("priority")) if "priority" in entry else None
            if target_val is None and at_ms is None and desc is None and prio is None:
                continue
            updates.append(ScheduleUpdate(
                op="update",
                schedule_id=sid,
                at_sim_time_ms=at_ms,
                target_location_id=target_val,
                description=desc,
                priority=prio,
                source="adjusted",
            ))
        elif op == "cancel":
            sid = entry.get("schedule_id")
            if not isinstance(sid, str) or sid.strip() not in allowed_ids:
                continue
            sid = sid.strip()
            allowed_ids.discard(sid)
            updates.append(ScheduleUpdate(
                op="cancel",
                schedule_id=sid,
                source="adjusted",
            ))
    return tuple(updates)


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


def _defer_join(ctx: DecisionContext, activity: KnownActivityView) -> bool:
    """Only a time or host barrier at an otherwise legal destination allows waiting."""
    clock, now = ctx.campus_clock, ctx.sim_time_ms
    if (not clock or now >= activity.ends_at_ms
            or ctx.location_id not in (activity.places or (activity.location_id,))
            or any(loc.location_id == ctx.location_id and not loc.is_open for loc in ctx.known_locations)):
        raise InvalidModelOutput("invalid activity target")
    if now < activity.starts_at_ms:
        if activity.status != "not_started" or activity.starts_at_ms - now > clock.duration(1440):
            raise InvalidModelOutput("invalid activity target")
        return True
    if activity.activity_type == "hosted" and activity.status in ("waiting_host", "interrupted"):
        return activity.host_agent_id != ctx.agent_id
    if activity.status != ("open" if activity.activity_type == "open" else "active"):
        raise InvalidModelOutput("invalid activity target")
    return False


def parse_llm_decision(raw_text: str, context: DecisionContext) -> ParsedLLMDecision:
    """Strict-core + tolerant-metadata parser matching v3-contracts.md §6.3."""
    data = _extract_json_object(raw_text)

    clock = context.campus_clock
    continuing = clock and data.get("continue_current") is True
    if continuing:
        current = context.ongoing_action
        if not current or current.activity_kind == "sleep" or current.ends_at_ms <= context.sim_time_ms:
            raise InvalidModelOutput("no ongoing action to continue")
        if any(k in data for k in ("until", "duration_minutes")):
            raise InvalidModelOutput("continuation preserves deadline")
        if (data.get("action") not in (None, current.type)
                or data.get("target") not in (None, current.activity_id)):
            raise InvalidModelOutput("conflicting continuation action")
        data = {**data, "action": current.type, "target": current.activity_id}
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

    if clock and context.active_conversation and action not in (ActionType.TALK, ActionType.MOVE):
        raise InvalidModelOutput("conflicting conversation action")
    if clock and action not in (ActionType.JOIN_ACTIVITY, ActionType.TALK) and data.get("message"):
        raise InvalidModelOutput("conflicting message")
    # Core strict validation per action type
    open_location_ids = {loc.location_id for loc in context.known_locations if loc.is_open}
    talkable_ids = {
        peer.agent_id for peer in context.nearby_agents
        if peer.status not in ("moving", "talking") and not peer.hosting
    }
    if context.active_conversation is not None:
        talkable_ids.add(context.active_conversation.partner_agent_id)

    message: str | None = None
    end_conversation = False
    aloud = False
    conversation_id: str | None = None
    activity_description: str | None = None
    duration_ms: int | None = None
    deferred = None
    location_note: str | None = None
    emoji = _clean_emoji(data.get("emoji"))

    object_version = None
    hide = False
    object_summary = None
    if action in (ActionType.PICK_UP, ActionType.PLACE):
        object_version, hide, object_summary = parse_object_action(context, action, target, data)
    elif action == ActionType.MOVE:
        if target is None or target not in open_location_ids:
            raise InvalidModelOutput(f"invalid MOVE target: {target!r}")
        if context.current_action is None and target == context.location_id:
            raise InvalidModelOutput("MOVE target equals current stationary location")

    elif action == ActionType.TALK:
        if context.current_action is not None:
            raise InvalidModelOutput("cannot TALK while moving")
        if target is None or target == context.agent_id or target not in talkable_ids:
            raise InvalidModelOutput(f"invalid or non-nearby TALK target: {target!r}")
        raw_message = data.get("message")
        if context.cognition and isinstance(raw_message, str):
            # Some providers append the protocol flag to the line. Only the JSON
            # boolean may change the conversation lease.
            raw_message = re.sub(r"\s*end_conversation\s*=\s*(?:true|false)\s*$", "", raw_message)
        message = _clean_text(raw_message, context.dialogue_max_message_chars)
        if message is None:
            raise InvalidModelOutput("TALK requires non-empty message")
        raw_end = data.get("end_conversation")
        end_conversation = bool(raw_end) if isinstance(raw_end, bool) else False
        raw_aloud = data.get("aloud")
        aloud = bool(raw_aloud) if isinstance(raw_aloud, bool) else False
        if context.active_conversation is not None and context.active_conversation.partner_agent_id == target:
            if context.active_conversation.turn >= context.dialogue_max_turns:
                raise InvalidModelOutput("dialogue turn limit already reached")
            conversation_id = context.active_conversation.conversation_id
            if context.active_conversation.turn + 1 >= context.dialogue_max_turns:
                end_conversation = True
        else:
            if clock and context.dialogue_max_turns > 1:
                # Opening turn of a campus conversation always leaves room for the recipient to reply.
                end_conversation = False
            raw_conv = data.get("conversation_id")
            if not context.cognition and isinstance(raw_conv, str) and raw_conv.strip() and len(raw_conv.strip()) <= 128:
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
        if not clock and context.location_id is not None:
            location_note = _clean_text(data.get("location_note"), MAX_LOCATION_NOTE_CHARS)

    elif action == ActionType.JOIN_ACTIVITY:
        if context.current_action is not None:
            raise InvalidModelOutput("cannot JOIN_ACTIVITY while moving")
        if target is None:
            raise InvalidModelOutput("JOIN_ACTIVITY requires target")
        matched = next(
            (
                act for act in context.known_activities
                if act.activity_id == target or (not act.activity_type and act.location_id == target)
            ),
            None,
        )
        if matched is None:
            raise InvalidModelOutput(f"unknown activity target: {target!r}")
        if matched.activity_type:
            host = matched.host_agent_id == context.agent_id
            if _defer_join(context, matched):
                if continuing:
                    raise InvalidModelOutput("conflicting continuation action")
                deferred = matched
            if host and (matched.status == "active") != bool(continuing):
                raise InvalidModelOutput("conflicting host action")
            raw = data.get("message")
            if raw is not None and not (deferred and host):
                if (not host or continuing or not isinstance(raw, str) or not raw.strip() or len(raw) > 160
                        or (matched.status == "interrupted" and not matched.opportunity_index)):
                    raise InvalidModelOutput("invalid public message")
                message = raw.strip()
            if host and matched.status == "waiting_host" and not message:
                raise InvalidModelOutput("missing opening message")
        else:
            # Legacy activities accept the whole arena. Typed activities checked the exact places above.
            same_loc = context.location_id == matched.location_id
            same_arena = context.arena_id is not None and context.arena_id == matched.arena_id
            if not (same_loc or same_arena):
                raise InvalidModelOutput(f"actor is not nearby activity {matched.activity_id}")
        target = matched.activity_id
        activity_description = _clean_text(data.get("activity_description"), MAX_ACTIVITY_DESCRIPTION_CHARS)
        raw_dur = data.get("duration_ms")
        if isinstance(raw_dur, int) and not isinstance(raw_dur, bool) and raw_dur > 0:
            duration_ms = max(MIN_WAIT_DURATION_MS, min(MAX_WAIT_DURATION_MS, raw_dur))
        if not clock and context.location_id is not None:
            location_note = _clean_text(data.get("location_note"), MAX_LOCATION_NOTE_CHARS)

    kind = until = None
    if deferred:
        # Only the decision to wait survives. Discard any premature words, notes and timing.
        action, target, kind = ActionType.WAIT, None, "other"
        activity_description = "等待活动开始" if deferred.status == "not_started" else "等待主持人开讲"
        emoji = location_note = None
        until = deferred.starts_at_ms if deferred.status == "not_started" else None
        duration_ms = None if until else clock.duration(HOST_WAIT_MINUTES)
    elif clock and action in (ActionType.WAIT, ActionType.JOIN_ACTIVITY):
        duration_ms = None
        if action == ActionType.WAIT:
            kind = data.get("activity_kind", "other")
            if kind not in get_args(ActivityKind):
                raise InvalidModelOutput("invalid activity_kind")
        if "until" in data and "duration_minutes" in data:
            raise InvalidModelOutput("conflicting duration fields")
        if "until" in data:
            try:
                until = clock.at(data["until"])
            except (ValueError, OverflowError) as error:
                raise InvalidModelOutput("invalid deadline") from error
            if not 0 < until - context.sim_time_ms <= clock.duration(1440):
                raise InvalidModelOutput("deadline outside action window")
        elif "duration_minutes" in data:
            minutes = data["duration_minutes"]
            if type(minutes) is not int or not 1 <= minutes <= 1440:
                raise InvalidModelOutput("invalid duration")
            duration_ms = clock.duration(minutes)
        elif kind == "sleep":
            raise InvalidModelOutput("sleep requires an explicit duration")
        elif kind and not continuing:
            duration_ms = clock.duration(30)
        if kind == "sleep" and not continuing:
            sleep_ms = (until - context.sim_time_ms) if until is not None else (duration_ms or 0)
            bed = context.initial_location_id
            if (
                context.map_id == "tsinghua-grid-v1"
                and isinstance(bed, str)
                and bed
                and context.location_id != bed
                and sleep_ms > clock.duration(60)
                and any(loc.location_id == bed and loc.is_open for loc in context.known_locations)
            ):
                bed_spot = load_map_manifest(context.map_id).spot(bed)
                if bed_spot and "bed" in bed_spot.default_tags:
                    raise InvalidModelOutput("long sleep requires own bed")
        if continuing:
            kind = None
            location_note = None
        elif action == ActionType.WAIT and emoji is None:
            emoji = _DEFAULT_WAIT_EMOJI.get(kind or "other", "💭")

    # Tolerant metadata normalization
    allowed_memory_ids = {mem.memory_id for mem in context.retrieved_memories}
    if context.cognition:
        shown = set()
        campus_prompts(context, planning=False, shown=shown)
        allowed_memory_ids = {m.memory_id for i, m in enumerate(context.retrieved_memories)
                              if ("相关记忆", i) in shown}
    raw_refs = data.get("memory_refs")
    memory_refs: list[str] = []
    if isinstance(raw_refs, list):
        for ref in raw_refs:
            if isinstance(ref, str) and ref in allowed_memory_ids and ref not in memory_refs:
                memory_refs.append(ref)
                if len(memory_refs) >= MAX_MEMORY_REFS:
                    break

    summary = activity_description if deferred else _clean_text(data.get("summary"), MAX_SUMMARY_CHARS)
    if summary is None:
        if object_summary:
            summary = object_summary
        elif action == ActionType.TALK:
            summary = f"与{target}交流"
        elif action == ActionType.MOVE:
            loc_name = next((loc.name for loc in context.known_locations if loc.location_id == target), target)
            summary = f"前往{loc_name}"
        elif action == ActionType.JOIN_ACTIVITY:
            summary = activity_description or f"参加活动{target}"
        else:
            summary = activity_description or "在当前位置停留片刻"

    schedule_updates = _parse_schedule_updates(data.get("schedule_updates"), context)

    proposal = ActionProposal(
        agent_id=context.agent_id,
        action=action,
        target=target,
        object_version=object_version, hide=hide,
        source="model",
        summary=summary,
        memory_refs=tuple(memory_refs),
        message=message,
        end_conversation=end_conversation,
        aloud=aloud,
        conversation_id=conversation_id,
        activity_description=activity_description,
        emoji=emoji,
        duration_ms=duration_ms,
        until_sim_time_ms=until,
        deferred_join=deferred.activity_id if deferred else None,
        transition_version=deferred.transition_version if deferred else None,
        activity_kind=kind,
        continue_current=context.ongoing_action.action_id if continuing else None,
        location_note=location_note,
        schedule_updates=schedule_updates,
    )
    importance_updates = _parse_importance_updates(
        data.get("memory_importance_updates"),
        allowed_memory_ids,
    )
    if context.cognition:
        changes = personal_changes(context, proposal, data.get("personal"), allowed_memory_ids)
        proposal = proposal.model_copy(update={"personal_notes": changes})
    return ParsedLLMDecision(proposal=proposal, importance_updates=importance_updates)
