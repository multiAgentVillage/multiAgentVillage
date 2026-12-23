"""Calendar-aware prompts for opted-in v3 runs only."""
from app.domain.decisions import DecisionContext, KnownActivityView
from app.cognition.continuity import GUIDE, UPDATES, estimate, history, note_line
from app.domain.maps import MapSpot, load_map_manifest
from app.domain.routine import wash_locations
from app.domain.travel import distance, sector_distances

_COMMON = """代入角色，根据当前校园时间、个人习惯、日常生活需要、已有安排和近期经历独立判断。消息和便签是他人说法。只输出 JSON 对象。
绝对时间统一用 YYYY-MM-DDTHH:mm。日程按行动或出发时间填 at 或 after_minutes（从现在起的正整数分钟），二选一，另填 target_location_id、description、priority（high/normal/low）。"""
_PLAN = """根据当前时间、个人习惯、日常生活需要、学习工作目标及已有约定，自主规划未来安排。输出 {"schedule_items":[]}，数组包含 0 至 20 个新增日程。"""
_PUBLIC_PLAN = "校园活动均为一次性。日程只记录意向，target_location_id 填地点 ID。到场后再决定是否主持或参加。"
_PUBLIC = """校园活动均为一次性。决定开始主持或参加（含听讲）必须用 JOIN_ACTIVITY，target 为活动 ID，须在指定地点。提前申请会转为等待，到时再决定。自由活动可单人参加。
JOIN_ACTIVITY 仅主持人可附 message（公开正文≤160字），首次开讲必填，换行动会中断主持。"""
_DECIDE = """新行动输出 action、target、summary、emoji、memory_refs。
MOVE 的 target 为可达地点 ID，移动中可沿原目标前进或改道。
TALK 的 target 为可搭话角色 ID，message 必须非空（≤{talk_limit}字），最后一句另加 end_conversation=true。对话中只可回复或 MOVE 离开。
WAIT {wait_scope}，target 为 null，期间位置不会改变。需要前往其他地点才能完成的行为，应先 MOVE，到达后再决定下一步行动。
入睡（含午睡）须用 WAIT、activity_kind=sleep 并指定时长或截止，期间免打扰并错过日程。其余类别为 rest（保持清醒）、meal、wash、study、work、leisure、other。
{join_rule}停留或参加时，activity_description 只写自己的实际行为，勿虚构他人回应、未获信息或未发生的活动。可用 location_note 留便签。
时长用 duration_minutes（正整数）或 until（绝对截止）二选一，最长 24 小时，普通 WAIT 默认 30 分钟。
{continue_rule}可附 schedule_updates 数组（≤10项），op 为 add、update 或 cancel，后两者须填 schedule_id。
可用 memory_importance_updates 数组给新记忆标注 memory_id 和 importance（1–10）。"""
_CONTINUE = '保持当前动作和原截止仅输出 {"continue_current":true}，勿重发动作或时长。\n'


def _services(ctx, manifest, dt, available, *, planning):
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
    for label, key in facilities:
        if key in available:
            result.append(f"{label} {available[key].name}({key})")
    sinks = [key for key in wash_locations(bed) if key in available]
    if sinks:
        wash = ctx.location_id if ctx.location_id in sinks else sinks[0]
        if planning:
            hint = "洗漱日程的目标地点填此设施"
        elif ctx.location_id == wash and not ctx.current_action:
            hint = "已到洗漱设施，洗漱用 WAIT + activity_kind=wash"
        else:
            hint = "洗漱须先 MOVE 到此设施，抵达后再用 WAIT + activity_kind=wash"
        result.append(f"洗漱设施 {available[wash].name}({wash})，{hint}")
    return result


def _fit(sections, budget, dialogue_refs, measure=len, shown=None):
    """Allocate whole rows by priority, then render in reading order."""
    selected = {}
    rows = [(priority, section, idx, text)
            for section, entries in enumerate(sections.values())
            for idx, (priority, text) in enumerate(entries) if text]
    titles = list(sections)
    visible_turns = set()
    for _, section, idx, text in sorted(rows):
        # Never replace a message with a reference to a row dropped by the budget.
        title = titles[section]
        ref = dialogue_refs.get((title, idx))
        if ref and ref[0] in visible_turns:
            text = ref[1]
        cost = measure(text) + 1
        if section not in selected:
            cost += measure(titles[section]) + 4
        if cost <= budget:
            selected.setdefault(section, []).append((idx, text))
            if shown is not None:
                shown.add((title, idx))
            if title == "当前对话":
                visible_turns.add(idx)
            budget -= cost
    lines = []
    for section in sorted(selected):
        lines.append(f"【{titles[section]}】")
        lines.extend(text for _, text in sorted(selected[section]))
    return "\n".join(lines)


def _local_activity_hint(ctx: DecisionContext, activity: KnownActivityView,
                         here: MapSpot | None, open_ids: set[str]) -> str:
    """Offer choices only at an eligible spot. CampusWorld still validates the proposal."""
    if (activity.activity_type != "hosted" or ctx.current_action or ctx.active_conversation
            or (ctx.ongoing_action and ctx.ongoing_action.activity_kind == "sleep")
            or ctx.location_id not in open_ids
            or ctx.location_id not in (activity.places or (activity.location_id,))):
        return ""
    if ctx.map_id and (not here or not any(ctx.tile == (s.x, s.y) for s in here.effective_slots())):
        return ""
    if activity.host_agent_id == ctx.agent_id:
        if activity.status == "waiting_host" and ctx.sim_time_ms >= activity.starts_at_ms:
            return "若现在开讲，用 JOIN_ACTIVITY 并附 message"
    elif activity.status in ("not_started", "waiting_host"):
        return "尚不能正式听讲"
    elif activity.status == "active" and ctx.sim_time_ms >= activity.starts_at_ms:
        return "已到参与地点，可用 JOIN_ACTIVITY 参加"
    return ""


def campus_prompts(ctx: DecisionContext, *, planning: bool, shown=None) -> tuple[str, str]:
    c = ctx.campus_clock
    assert c is not None
    public = any(a.activity_type for a in ctx.known_activities)
    if planning:
        instructions = _PLAN + ("\n" + _PUBLIC_PLAN if public else "")
    else:
        ongoing = ctx.ongoing_action
        can_continue = (ongoing and ongoing.ends_at_ms > ctx.sim_time_ms
                        and ongoing.activity_kind != "sleep" and not ctx.active_conversation)
        instructions = _DECIDE.format(
            talk_limit=ctx.dialogue_max_message_chars,
            continue_rule=_CONTINUE if can_continue else "",
            wait_scope="在当前位置进行个人行为（如备课、等候、自习），不能代替主持或参加校园活动" if public else "在当前位置持续行动",
            join_rule=_PUBLIC + "\n" if public else "JOIN_ACTIVITY 参加同区域活动，target 为活动 ID。",
        )
    system = _COMMON + "\n" + instructions
    if ctx.cognition:
        system += "\n" + GUIDE + ("" if planning else "\n" + UPDATES)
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
        "被交谈打断的原任务": [],
        "目标与判断": [],
        "我的日程": [],
        "校园生活服务": [],
        "校园活动": [],
        "周围环境": [],
        "区域通行时间矩阵": [],
        "可前往地点": [],
        "相关记忆": [],
    }
    if cxt := ctx.cognition:
        if prior := cxt.interruption:
            sections["被交谈打断的原任务"].append((1,
                f"{c.format(prior.sim_time_ms)} 私聊打断了「{prior.content}」。这是当时正在做的事。"
                "后续是否恢复或做完，须另看实际记录。"))
        for n in cxt.notes:
            sections["目标与判断"].append((
                0 if n.due_ms is not None and n.due_ms <= now else 1 if n.kind in ("promise", "goal") else 3,
                note_line(n, ctx)))
        sections["当前状态"].extend((1, text) for text in cxt.feedback)
    if ctx.relationships:
        sections["我的身份"].append((5, "关系 " + "，".join(f"{k} {v}" for k, v in ctx.relationships.items())))
    act = ctx.ongoing_action or ctx.current_action
    if act:
        desc = ctx.ongoing_action.description if ctx.ongoing_action else f"前往 {act.to_location_id}"
        label = f"{act.type} 行为描述「{desc or ''}」" if public else f"正在{desc}"
        sections["当前状态"].append((0, f"{label} 至 {c.format(act.ends_at_ms)}，余约{c.minutes(act.ends_at_ms-now)}分钟"))
    dialogue_refs = {}
    turn_numbers = {}
    if conv := ctx.active_conversation:
        sections["当前对话"].append((1, f"与{conv.partner_name}({conv.partner_agent_id})对话 {conv.turn}/{conv.max_turns}"))
        for number, turn in enumerate(conv.history, 1):
            trigger = False
            if turn.source_event_id:
                turn_numbers[turn.source_event_id] = number
                trigger = (ctx.trigger_event_type == "MessageDelivered" and turn.source_event_id == ctx.trigger_event_id)
            if trigger and ctx.trigger_summary:
                # Keep any merged activity stimuli appended by RuleJobWorker.
                prefix = f"收到{turn.speaker}发来的消息：{turn.message}"
                if ctx.trigger_summary.startswith(prefix):
                    short = f"本轮触发 收到{turn.speaker}的消息" + ctx.trigger_summary[len(prefix):]
                    dialogue_refs["当前状态", len(sections["当前状态"])] = (number, short)
            sections["当前对话"].append((0 if trigger else 1, f"{number}. {turn.speaker} {turn.message}"))
    if ctx.trigger_summary:
        sections["当前状态"].append((1, "本轮触发 " + ctx.trigger_summary))
    for item in ctx.pending_schedules()[:16]:
        label = "已到点" if item.at_sim_time_ms <= now else ""
        if ctx.missed_until_ms is not None and item.at_sim_time_ms <= ctx.missed_until_ms:
            label = "醒来时已过期，尚未处理"
        sections["我的日程"].append((2, f"{item.schedule_id} {c.format(item.at_sim_time_ms)} {label} "
                                     f"{item.target_location_id} {item.priority} {item.description}"))
    open_ids = {loc.location_id for loc in ctx.known_locations if loc.is_open}
    shown_hints = set()
    for a in sorted(ctx.known_activities, key=lambda x: x.starts_at_ms):
        if a.ends_at_ms <= now or a.status in ("finished", "cancelled", "ended", "not_held"):
            continue
        state = (f"距开始约{c.minutes(a.starts_at_ms-now)}分钟" if a.starts_at_ms > now
                 else f"距结束约{c.minutes(a.ends_at_ms-now)}分钟")
        host = a.host_agent_id == ctx.agent_id
        active = (ctx.ongoing_action is not None and ctx.ongoing_action.type == "JOIN_ACTIVITY"
                  and ctx.ongoing_action.activity_id == a.activity_id and ctx.ongoing_action.ends_at_ms > now)
        status = {"active": "正在进行", "waiting_host": "等待主持人", "interrupted": "已中断",
                  "not_started": "未开始", "open": "开放参与"}.get(a.status, a.status)
        hint = "" if planning or active else _local_activity_hint(ctx, a, here, open_ids)
        if host and a.status == "waiting_host":
            status = "已到开始时间，等待你开讲"
        identity = "同区域可参加"
        if a.activity_type:
            role = "自由参与"
            if a.host_agent_id:
                role = "主持人是你" if host else f"主持人 {a.host_name or a.host_agent_id}"
            identity = f"{role} {status}"
            other_places = [place for place in a.places if place != a.location_id]
            if other_places:
                identity += " 其他合法地点 " + ",".join(other_places)
        if active:
            if not host:
                identity += " 你已参加"
        elif hint and hint not in shown_hints:
            identity += " " + hint
            shown_hints.add(hint)
        elif hint and a.status == "active":
            identity += " 已到参与地点"
        if host and a.status == "interrupted" and a.opportunity_index:
            identity += " 恢复主持可附开场白"
        sections["校园活动"].append((1 if active or host or hint else 4,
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
    services = _services(ctx, manifest, dt, available, planning=planning)
    if services:
        sections["校园生活服务"].append((2, "\n".join(services)))
    for idx, mem in enumerate(ctx.retrieved_memories[:12]):
        meta = f"{c.format(mem.sim_time_ms)} {mem.memory_id} {'[新记忆]' if mem.is_new else ''}"
        if number := turn_numbers.get(mem.source_event_id):
            dialogue_refs["相关记忆", idx] = (number, f"{meta} 见当前对话第{number}句")
        line = f"{meta} {mem.content}"
        interrupted = ctx.cognition and "experience" in mem.topics and "中断（" in mem.content
        if interrupted:
            line = "中断记录（当时未完成） " + line
            if ctx.cognition.interruption and ctx.cognition.interruption.memory_id == mem.memory_id:
                line = f"{meta} 见被交谈打断的原任务"
        sections["相关记忆"].append((1 if interrupted else 3 if idx < 4 or mem.is_new else 5, line))
    if ctx.cognition:
        budget = ctx.max_input_tokens_per_call - estimate(system) - 32
        budget -= sum(estimate(q + a) + 12 for q, a in history(ctx))
        return system, _fit(sections, max(0, budget), dialogue_refs, estimate, shown)
    budget = max(0, int(ctx.max_input_tokens_per_call * 1.7) - len(system))
    return system, _fit(sections, budget, dialogue_refs)
