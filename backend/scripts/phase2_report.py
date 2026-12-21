"""Offline HTML evidence from committed activity events and their own memory rows."""
from collections import defaultdict
from html import escape

from sqlalchemy import select

from app.domain.campus_clock import clock_for
from app.infrastructure.postgres.models import EventRecord, Memory, Run


def table(headers, rows):
    def row(items, tag="td"):
        return "<tr>" + "".join(f"<{tag}>{escape(str(v))}</{tag}>" for v in items) + "</tr>"
    return ("<table><thead>" + row(headers, "th") + "</thead><tbody>"
            + "".join(row(r) for r in rows) + "</tbody></table>")


async def export(sessions, rid, path, *, fixture=False):
    async with sessions() as session:
        run = await session.scalar(select(Run).where(Run.run_id == rid).with_for_update(read=True))
        cfg = run.config_snapshot
        clock = clock_for(cfg)
        people = {a["agent_id"]: a["name"] for a in cfg["agents"]}
        labels = {a["activity_id"]: a["name"] for a in cfg["activities"]}
        locations = {l["location_id"]: l["name"] for l in cfg["locations"]}
        events = (await session.scalars(select(EventRecord).where(
            EventRecord.run_id == rid, EventRecord.seq <= run.last_seq).order_by(EventRecord.seq))).all()
        memories = (await session.scalars(select(Memory).where(Memory.run_id == rid))).all()
        end = run.sim_time_ms
    def stamp(ms):
        return clock.now(ms).isoformat(sep=" ", timespec="seconds")
    heard = defaultdict(list)
    for m in memories:
        if "public_speech" in m.topics:
            heard[m.source_event_id, m.agent_id].append(m)
    by_actor, timeline, matrix, speeches = defaultdict(list), [], [], []
    first = {}
    for e in events:
        p = e.payload
        speaker = p.get("agent_id", p.get("from_agent_id"))
        aid = p.get("activity_id") or (p.get("experience") or {}).get("activity_id")
        when = stamp(e.sim_time_ms)
        if p.get("activity_transition") == "opening":
            first[aid] = when
        if s := p.get("public_speech"):
            speeches.append(e)
            recipients = s["recipient_agent_ids"]
            timeline.append([e.seq, when, labels[aid], people[speaker],
                             f"第{s['speech_index']}段 · 机会{s['opportunity_index']} · {s['message']}",
                             "、".join(sorted(people[i] for i in recipients))])
        elif aid:
            timeline.append([e.seq, when, labels[aid], people[speaker],
                             p.get("activity_transition") or p.get("reason") or e.type, ""])
        if e.type in ("ActionStarted", "ActionCompleted", "ActionInterrupted", "AgentArrived", "MessageDelivered"):
            place = p.get("to_location_id") or p.get("location_id")
            detail = p.get("reason") or p.get("description") or p.get("activity_kind") or ""
            if e.type == "MessageDelivered":
                detail = "私聊给" + people[p["to_agent_id"]]
            elif p.get("type") == "TALK":
                detail = "私聊"
            by_actor[speaker].append([e.seq, when, e.type, p.get("type", ""), locations.get(place, ""), detail])
    for actor, name in people.items():
        cells = [name]
        for event in speeches:
            rows = heard[event.event_id, actor]
            recipient = actor in event.payload["public_speech"]["recipient_agent_ids"]
            if len(rows) != int(recipient):
                cells.append(f"异常 · 收件 {int(recipient)} / 记忆 {len(rows)}")
            else:
                cells.append(f"收到 · 重要度 {rows[0].importance}" if recipient else "—")
        matrix.append(cells)
    title = "程序化七人传播验证" if fixture else "校园活动实盘"
    parts = ["""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>body{max-width:1160px;margin:4% auto;padding:0 20px;font:16px/1.6 system-ui;color:#173a40}
table{border-collapse:collapse;width:100%;font-size:14px}td,th{padding:9px;border-bottom:1px solid #dae7e7;text-align:left}
th{background:#e9f3f2}details{margin:10px 0;overflow:auto}summary{cursor:pointer;color:#14635d}
h2{font-size:20px;margin-top:32px}tr:hover{background:#f7f9f9}</style>""",
             f"<title>{title}</title><h1>{title}</h1><p>记录截至 {stamp(end)} · # {events[-1].seq}</p>",
             "<p>公开发言仅代表说话人的陈述。收件与记忆按同一来源事件逐人核对。</p>",
             "<h2>计划与实际开场</h2>",
             table(["活动", "计划开始", "计划结束", "实际开场"], [
                 [a["name"], stamp(a["starts_at_ms"]), stamp(a["ends_at_ms"]),
                  first.get(a["activity_id"], "无开场记录")] for a in cfg["activities"]]),
             "<h2>公开发言与参与时间线</h2>", table(["序号", "校园时间", "活动", "角色", "事实或发言", "收件人"], timeline),
             "<h2>收件与记忆对照</h2>", table(["角色", *[f"来源 #{e.seq}" for e in speeches]], matrix),
             "<h2>角色行动记录</h2>"]
    if fixture:
        rows = [[e.seq, people[e.payload["from_agent_id"]], people[e.payload["to_agent_id"]],
                 e.payload["message"], "、".join(sorted(people[m.agent_id] for m in memories
                                                     if m.source_event_id == e.event_id))]
                for e in events if e.type == "MessageDelivered"]
        parts += ["<h2>程序化私聊转述</h2>", table(["序号", "直接来源", "对象", "转述", "有此记忆的角色"], rows)]
    for actor, name in people.items():
        parts += [f"<details><summary>{escape(name)} · {len(by_actor[actor])} 条</summary>",
                  table(["序号", "校园时间", "事件", "行动", "地点", "说明"], by_actor[actor]), "</details>"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(parts) + "</html>", encoding="utf-8")
