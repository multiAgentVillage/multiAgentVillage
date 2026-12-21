"""Calendar-aware prompts for opted-in v3 runs only."""
from app.domain.decisions import DecisionContext
from app.domain.maps import load_map_manifest
from app.domain.routine import wash_locations
from app.domain.travel import distance, sector_distances

_COMMON = """代入角色，根据当前校园时间、个人习惯、日常生活需要、已有安排和近期经历独立判断。只输出 JSON 对象。
日程时间表示开始行动或出发。使用 at（YYYY-MM-DDTHH:mm，含日期）或 after_minutes（从现在起的正整数分钟），二选一。
日程条目包括 target_location_id、description、priority（high/normal/low）。消息和便签是他人说法。"""
_PLAN = """根据当前时间、个人习惯、日常生活需要、学习工作目标及已有约定，自主规划未来安排。输出 {"schedule_items":[]}，数组包含 0 至 20 个新增日程。"""
_PUBLIC = """校园活动均为一次性，可自主取舍。JOIN_ACTIVITY 的 target 为活动 ID，须在指定地点，尚未开放时将原地等待。自由活动可单人参加。主持首次开讲须提供 message（公开正文≤160字），换行动会中断主持。公开言论仅代表发言人陈述。"""
_DECIDE = """选择当前行动。输出 action、target、summary、emoji、memory_refs。
MOVE 到可达地点，target 为地点 ID，移动中可沿原目标前进或改道。
TALK 对可搭话角色，target 为角色 ID，message 不超过 160 字，end_conversation 表示是否结束。对话中只可回复或 MOVE 离开。
WAIT 在当前位置持续行动，target 为 null，期间位置不会改变。需要前往其他地点才能完成的行为，应先 MOVE，到达后再决定下一步行动。
activity_kind 取 sleep（入睡，含午睡与夜间睡眠，期间免打扰并错过日程）、rest（保持清醒的短暂休息）、meal、wash、study、work、leisure、other。
JOIN_ACTIVITY 参加同区域活动，target 为活动 ID。停留或参加时以 activity_description 说明行为，可选 location_note 留便签。
时长用 duration_minutes 正整数或 until 完整日期时间，至多 24 小时。睡眠必须给出时长或截止，普通 WAIT 缺省 30 分钟。
继续当前停留或参与可单独输出 continue_current=true 保持原截止。可附 schedule_updates 数组即时调整最多 10 项，op 为 add、update 或 cancel，后两者给出 schedule_id。
可用 memory_importance_updates 数组给新记忆标注 memory_id 和 importance（1–10）。"""


def _services(ctx, manifest, dt, available):
    if not manifest or manifest.map_id != "tsinghua-grid-v1" or not ctx.meal_hours:
        return []
    hours = ctx.meal_hours
    result = []
    if "canteen-counter" in available:
        result.append("紫荆园食堂，每日供应")
        minute = dt.hour * 60 + dt.minute
        for label, (start, end) in (("早餐", hours.breakfast), ("午餐", hours.lunch), ("晚餐", hours.dinner)):
            state = ""
            if start <= dt.strftime("%H:%M") < end:
                remaining = int(end[:2]) * 60 + int(end[3:]) - minute
                state = f"（供应中，剩余{remaining}分钟）"
            result.append(f"{label} {start}–{end}{state}")

    bed = ctx.initial_location_id or ""
    spot = manifest.spot(bed)
    facilities = [("打餐台", "canteen-counter"), ("餐桌", "canteen-dining-tables")]
    if spot and "bed" in spot.default_tags:
        facilities.append(("个人住所", bed))
    wash = next((key for key in wash_locations(bed) if key in available), None)
    facilities.append(("洗漱设施", wash))
    for label, key in facilities:
        if key in available:
            result.append(f"{label} {available[key].name}({key})")
    return result


def _fit(sections, budget):
    """Allocate whole rows by priority, then render in reading order."""
    selected = {}
    rows = [(priority, section, idx, text)
            for section, entries in enumerate(sections.values())
            for idx, (priority, text) in enumerate(entries) if text]
    titles = list(sections)
    for _, section, idx, text in sorted(rows):
        cost = len(text) + 1
        if section not in selected:
            cost += len(titles[section]) + 3
        if cost <= budget:
            selected.setdefault(section, []).append((idx, text))
            budget -= cost
    lines = []
    for section in sorted(selected):
        lines.append(f"【{titles[section]}】")
        lines.extend(text for _, text in sorted(selected[section]))
    return "\n".join(lines)


def campus_prompts(ctx: DecisionContext, *, planning: bool) -> tuple[str, str]:
    c = ctx.campus_clock
    assert c is not None
    system = _COMMON + "\n" + (_PLAN if planning else _DECIDE)
    now = ctx.sim_time_ms
    dt = c.now(now)
    manifest = load_map_manifest(ctx.map_id) if ctx.map_id else None
    zones = {s.sector_id: s.name for s in manifest.sectors} if manifest else {}
    here = manifest.spot(ctx.location_id) if manifest and ctx.location_id else None
    location = " / ".join(filter(None, (
        zones.get(here.sector_id) if here else None, ctx.arena_name, ctx.location_name or "途中",
    )))
    sections = {
        "当前时空": [(0, f"{c.format(now, weekday=True)} 今日余约{1440-dt.hour*60-dt.minute}分钟")],
        "我的身份": [(0, f"{ctx.agent_name}({ctx.agent_id})"), (1, ctx.biography),
                     (2, "兴趣 " + "、".join(ctx.interests) + " 目标 " + "、".join(ctx.goals))],
        "当前位置": [(0, f"{location} {ctx.location_id or ''}")],
        "当前状态": [],
        "当前对话": [],
        "我的日程": [],
        "校园生活服务": [],
        "校园活动": [],
        "周围环境": [],
        "区域通行时间矩阵": [],
        "可前往地点": [],
        "相关记忆": [],
    }
    if ctx.relationships:
        sections["我的身份"].append((5, "关系 " + "，".join(f"{k} {v}" for k, v in ctx.relationships.items())))
    act = ctx.ongoing_action or ctx.current_action
    if act:
        desc = ctx.ongoing_action.description if ctx.ongoing_action else f"前往 {act.to_location_id}"
        sections["当前状态"].append((0, f"正在{desc} 至 {c.format(act.ends_at_ms)}，余约{c.minutes(act.ends_at_ms-now)}分钟"))
    if ctx.trigger_summary:
        sections["当前状态"].append((1, "本轮触发 " + ctx.trigger_summary))
    if conv := ctx.active_conversation:
        sections["当前对话"].append((1, f"与{conv.partner_name}({conv.partner_agent_id})对话 {conv.turn}/{conv.max_turns}"))
        sections["当前对话"].extend((1, f"{turn.speaker} {turn.message}") for turn in conv.history)
    for item in ctx.pending_schedules()[:16]:
        label = "已到点" if item.at_sim_time_ms <= now else ""
        if ctx.missed_until_ms is not None and item.at_sim_time_ms <= ctx.missed_until_ms:
            label = "醒来时已过期，尚未处理"
        sections["我的日程"].append((2, f"{item.schedule_id} {c.format(item.at_sim_time_ms)} {label} "
                                     f"{item.target_location_id} {item.priority} {item.description}"))
    for a in sorted(ctx.known_activities, key=lambda x: x.starts_at_ms):
        if a.ends_at_ms <= now or a.status in ("finished", "cancelled"):
            continue
        state = (f"距开始约{c.minutes(a.starts_at_ms-now)}分钟" if a.starts_at_ms > now
                 else f"距结束约{c.minutes(a.ends_at_ms-now)}分钟")
        role = "主持" if a.host_agent_id == ctx.agent_id else "听众" if a.host_agent_id else "自由参与"
        active = ctx.ongoing_action and ctx.ongoing_action.activity_id == a.activity_id
        status = {"active": "正在进行", "waiting_host": "等待主持人", "interrupted": "已中断",
                  "not_started": "未开始", "open": "开放参与"}.get(a.status, a.status)
        identity = f"{role} {status} 合法地点 {','.join(a.places)}" if a.activity_type else "同区域可参加"
        if a.host_name and a.host_agent_id != ctx.agent_id:
            identity += f" 主持人 {a.host_name}"
        if active:
            identity += " 当前正在参与"
        if role == "主持" and a.status == "interrupted" and a.opportunity_index:
            identity += " 恢复主持可附开场白"
        sections["校园活动"].append((1 if active or role == "主持" else 4,
            f"{a.name} {a.activity_id} {a.location_name}({a.location_id}) {identity} "
            f"{c.format(a.starts_at_ms)}~{c.format(a.ends_at_ms)} {state} {a.description or ''}"))
    environment = sections["周围环境"]
    environment.extend((4, f"邻近 {p.name}({p.agent_id}) {p.status} {p.activity_description or ''}") for p in ctx.nearby_agents)
    environment.extend((6, text) for text in ctx.arena_environment_info)
    environment.extend((6, "便签 " + note) for note in ctx.nearby_notes[-6:])
    if planning and manifest:
        matrix = sector_distances(ctx.map_id)
        rows = [zones[zone] + " " + " ".join(str(c.minutes(n*c.ms_per_tile)) if n is not None else "-"
                                               for n in row) for zone, row in matrix]
        sections["区域通行时间矩阵"].append((5, "估算分钟，列顺序同各行\n" + "\n".join(rows)))

    grouped = {}
    available = {}
    for loc in ctx.known_locations:
        if not loc.is_open:
            continue
        spot = manifest.spot(loc.location_id) if manifest else None
        if manifest and not spot:
            continue
        suffix = ""
        if ctx.tile and manifest:
            steps = distance(ctx.map_id, ctx.tile, loc.location_id)
            if steps is None:
                continue
            if not planning:
                suffix = f"，约{c.minutes(steps*c.ms_per_tile)}分"
        available[loc.location_id] = loc
        zone = zones[spot.sector_id] if spot else ""
        grouped.setdefault(zone, []).append(f"{loc.name}({loc.location_id}){suffix}")
    for zone, places in grouped.items():
        sections["可前往地点"].append((4, "\n".join([zone, *places]).strip()))
    services = _services(ctx, manifest, dt, available)
    if services:
        sections["校园生活服务"].append((2, "\n".join(services)))
    for idx, mem in enumerate(ctx.retrieved_memories[:12]):
        line = f"{c.format(mem.sim_time_ms)} {mem.memory_id} {'[新记忆]' if mem.is_new else ''} {mem.content}"
        sections["相关记忆"].append((3 if idx < 4 or mem.is_new else 5, line))
    if any(a.activity_type for a in ctx.known_activities):
        system = system.replace("JOIN_ACTIVITY 参加同区域活动，target 为活动 ID。", "")
        system += "\n" + _PUBLIC
    budget = max(0, int(ctx.max_input_tokens_per_call * 1.7) - len(system))
    return system, _fit(sections, budget)
