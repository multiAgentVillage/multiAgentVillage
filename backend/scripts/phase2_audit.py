"""Read-only analysis of the four Stage 7 acceptance runs. No external dependencies."""
import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from html import escape
from pathlib import Path

START = datetime(2026, 9, 7, 6)
LABELS = {"control": "原时段对照", "competition-1": "重叠实验一", "competition-2": "重叠实验二", "knowledge": "七人知识专项"}


def time_of(ms):
    at = START + timedelta(milliseconds=ms * 60)
    return ("次日 " if at.day != START.day else "") + at.strftime("%H:%M:%S")


def analyse(rows):
    run, usage = rows[:2]
    names = run["actors"]
    activities = {a["activity_id"]: a for a in run["activities"]}
    audit = {r["seq"]: r for r in rows if r["kind"] == "opportunity"}
    receipts = defaultdict(list)
    for row in rows:
        if row["kind"] == "receipt":
            receipts[row["seq"]].append(row)

    stats = {a: dict(first=None, recovery=[], cuts=[], people={}, opportunities=[], speech=[]) for a in activities}
    ongoing, spans, talks, failures, issues = {}, [], [], Counter(), []
    decisions = Counter()
    seen_actions = set()
    mentions = Counter()
    for row in rows[2:]:
        if row["kind"] != "event":
            continue
        seq, ms, typ, p = row["seq"], row["ms"], row["type"], row["data"]
        actor, aid = p.get("actor"), p.get("activity")
        cfg = activities.get(aid, {})
        host = cfg.get("host_agent_id")
        current = stats.get(aid)
        if typ == "DecisionRecorded":
            decisions[p["source"]] += 1
            mentions.update(p.get("refs", ()))
        if typ == "ActionRejected":
            failures["reject_" + p["reason"]] += 1
        if typ == "ActionInterrupted":
            failures[p["reason"]] += 1
        if typ in ("ActionInterrupted", "AgentArrived", "ActionCompleted"):
            old = ongoing.get(actor)
            if old and p.get("id") == old["id"]:
                old.update(stop=min(old["stop"], ms), outcome=p.get("reason", typ))
                del ongoing[actor]
        if typ == "ActionStarted":
            if p["id"] in seen_actions:
                issues.append([seq, "重复动作"])
            seen_actions.add(p["id"])
            if actor in ongoing:
                old = ongoing[actor]
                old.update(stop=min(old["stop"], ms), outcome="被替换")
            action = dict(p, start=ms, seq=seq, stop=min(p["ends"], run["time"]), outcome="到期或记录截止")
            spans.append(action)
            ongoing[actor] = action
            if p["action"] == "JOIN_ACTIVITY":
                if not cfg["starts_at_ms"] <= ms < cfg["ends_at_ms"] or p["ends"] > cfg["ends_at_ms"]:
                    issues.append([seq, "活动时间"])
                places = [cfg["location_id"]] if host == actor else cfg.get("participant_location_ids") or [cfg["location_id"]]
                if p["place"] not in places:
                    issues.append([seq, "参与地点"])
                if (actor == host) != (p["role"] == "host"):
                    issues.append([seq, "角色身份"])
                if host and host != actor:
                    live = ongoing.get(host, {})
                    if live.get("activity") != aid or live.get("stop", 0) <= ms:
                        issues.append([seq, "主持缺席"])
                current["people"].setdefault(names[actor], []).append([seq, ms])
        if p.get("transition") == "opening":
            if current["first"] is not None or not p.get("speech"):
                issues.append([seq, "开场重复或无正文"])
            current["first"] = ms
        if p.get("transition") == "recovery":
            current["recovery"].append(seq)
        if p.get("transition") == "interrupted":
            current["cuts"].append(seq)
        if p.get("slot"):
            segment = current["opportunities"]
            if p["slot"] > 4 or (segment and p["slot"] <= segment[-1]["slot"]):
                issues.append([seq, "发言机会重复或超限"])
            call = audit.get(seq, {})
            segment.append(dict(seq=seq, ms=ms, slot=p["slot"], voiced=bool(p.get("speech")), source=p.get("source"),
                                outcome=p.get("outcome") or call.get("error"), version=call.get("version")))
        if speech := p.get("speech"):
            heard = speech["recipient_agent_ids"]
            if actor != host or speech["speaker_agent_id"] != host or ms >= cfg["ends_at_ms"]:
                issues.append([seq, "非法发言"])
            if speech["kind"] == "continuation":
                expected = {a for a, item in ongoing.items() if item.get("activity") == aid and item["stop"] > ms}
            else:
                expected = {host, *p.get("perceived", [])}
            if Counter(heard) != Counter(expected):
                issues.append([seq, "听众不一致"])
            if any(ongoing.get(a, {}).get("category") == "sleep" and ongoing[a]["stop"] > ms for a in heard):
                issues.append([seq, "睡眠收件"])
            memories = receipts[seq]
            if Counter(m["actor"] for m in memories) != Counter(heard):
                issues.append([seq, "收件与记忆不符"])
            if any(not m["match"] or m["topics"] != ["public_speech", aid, host] or
                   (m["seen"] is not None and m["seen"] < seq) for m in memories):
                issues.append([seq, "记忆归属、内容或水位"])
            current["speech"].append(dict(seq=seq, ms=ms, text=speech["message"], names=[names[a] for a in heard]))
        if typ == "MessageDelivered":
            if Counter(m["actor"] for m in receipts[seq]) != Counter([p["from"], p["to"]]):
                issues.append([seq, "私聊记忆名单"])
            talks.append(dict(seq=seq, ms=ms, src=names[p["from"]], dst=names[p["to"]],
                              conversation=p["conversation"], turn=p["turn"], codes=p.get("codes", [])))
    for item in stats.values():
        for speech in item["speech"]:
            speech["rows"] = {names[m["actor"]]: [m["importance"], m["recall"] or 0, mentions[m["mid"]]]
                              for m in receipts[speech["seq"]]}
    return dict(run=run, usage=usage, activity=stats, decisions=dict(decisions), failures=dict(failures),
                spans=spans, talks=talks, issues=issues)


def table(headers, rows):
    def tr(cells, tag="td"):
        return "<tr>" + "".join(f"<{tag}>{escape(str(v))}</{tag}>" for v in cells) + "</tr>"
    return ("<div class='wide'><table><thead>" + tr(headers, "th") +
            "</thead><tbody>" + "".join(tr(row) for row in rows) + "</tbody></table></div>")


COLORS = dict(sleep="#384265", meal="#d4653b", wash="#67b5c6", study="#438472", work="#427068",
              JOIN_ACTIVITY="#8653a5", TALK="#d79529", MOVE="#7592ae")
KINDS = dict(sleep="睡眠", meal="用餐", wash="洗漱", study="学习", work="工作", TALK="交谈",
             JOIN_ACTIVITY="参加", MOVE="移动", leisure="休闲", rest="休息", other="其他", WAIT="停留")
STYLE = """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>agent小镇 · P8 实盘记录</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
*{box-sizing:border-box}body{font:15px/1.65 system-ui,sans-serif;color:#153943;margin:auto;max-width:1340px;
padding:1.6rem;background:#fafaf6}h1,h2,h3{line-height:1.35}h1{font-size:32px;margin-bottom:5px}
h2{margin-top:44px;font-size:24px;border-top:2px solid #274957;padding-top:20px}h3{font-size:18px;margin:24px 0 6px}
a,summary{color:#115d66;font-weight:bold;cursor:pointer}nav a{display:inline-block;margin:6px 22px 4px 0}
time,small{color:#566c79}.wide{overflow:auto}table{background:white;border-collapse:collapse;font-size:14px;width:100%}
td,th{padding:8px 11px;border-bottom:1px solid #dde6e6;text-align:left;vertical-align:top}th{background:#e5efeb;white-space:nowrap}
tr:hover{background:#fbf2de}details{margin:9px 0;background:#fff;padding:8px 14px;border:1px solid #e5e7e7}
.line{display:flex;align-items:center;gap:8px;margin:3px 0;font-size:13px}.label{width:52px;flex:none}
.track{height:26px;flex:1;background-color:#eef0ef;position:relative}.segment{display:block;position:absolute;top:3px;height:20px;
border-radius:2px;min-width:1px;border-right:1px solid #ffffff88}.segment:hover,.segment:focus{outline:2px solid #10191f;z-index:1}
.mark{position:absolute;margin-left:1px;font-size:12px;color:#455466}.timeline{min-width:830px}
.legend{display:inline-block;margin-right:14px}.swatch{display:inline-block;width:10px;height:10px;margin-right:5px}
.notice{background:#f8eed3;padding:10px}p{max-width:1050px}.top{font-size:13px;float:right}
</style><body id="top"><small>校园涌现实验　 /　A04　 /　STAGE 7 · PHASE 2</small>
<h1>公共活动与知识传播</h1>
<p>DeepSeek Flash 实盘 · 校园倍率 60× · 2026 年 9 月 7 日 06:00 起。时间取自服务器仿真时钟。按事件序号在回放工作台核对。公开发言是角色陈述，未核验史实。私聊不展示正文。</p>
<p>原时段对照的活动使用旧通用决策。两轮重叠实验与七人专项使用独立的定时续讲协议。对照与重叠实验之间同时改变了时段和提示，不能单独归因。下表不含另行记录的 14 次协议及四人测试。</p>"""


def page(slot, result):
    run, usage = result["run"], result["usage"]
    names, spots = run["actors"], run["spots"]
    acts = {a["activity_id"]: a for a in run["activities"]}
    stats = result["activity"]
    people = defaultdict(list)
    for span in result["spans"]:
        people[span["actor"]].append(span)
    hours = 2 if slot == "knowledge" else 24
    end = hours * 60000
    tick = 1 if hours == 2 else 2
    title = LABELS[slot]
    parts = [f'<h2 id="{slot}"><a class="top" href="#top">返回目录</a>{title}</h2>',
             f'<small>{escape(run["id"])}　·　{len(names)} 人　·　{run["last"]:,} 条事件　·　{run["snapshots"]} 份快照　·　{run["memories"]:,} 条记忆</small>',
             table(["HTTP 尝试", "提示输入", "模型输出", "平均耗时", "P95 耗时", "模型决策", "规则决策", "对话", "发言轮次"],
                   [[run["used"], usage["input"], usage["output"], str(usage["latency"])+" ms",
                     str(usage["p95"])+" ms", result["decisions"].get("model", 0), result["decisions"].get("rule", 0),
                     len({t["conversation"] for t in result["talks"]}), len(result["talks"])]]),
             "<h3>角色时间线</h3><p>悬停查看动作。色块按实际结束或中断时刻截断，空白表示无持续动作。展开角色记录查看短动作与同刻顺序。</p>"]
    if usage["missing"]:
        parts.insert(-1, f'<p class="notice">{usage["missing"]} 次请求未返回用量。Token 只计已知值，HTTP 包含所有尝试。</p>')
    for kind in [*COLORS, "other"]:
        parts.append(f'<span class="legend"><i class="swatch" style="background:{COLORS.get(kind,"#a9b6a3")}"></i>{KINDS[kind]}</span>')
    parts.append('<div class="wide"><div class="timeline"><div class="line"><div class="label">校园时</div><div class="track">')
    for index in range(0, hours * 60, 15 if hours == 2 else tick * 60):
        parts.append(f'<span class="mark" style="left:{index/(hours*60)*100:.2f}%">{time_of(index*1000)[-8:-3]}</span>')
    parts.append("</div></div>")
    detail = []
    for actor, name in sorted(names.items(), key=lambda x:x[1]):
        parts.append(f'<div class="line"><div class="label">{escape(name)}</div><div class="track">')
        rows = []
        for item in people[actor]:
            start, stop = item["start"], min(end, item["stop"])
            kind = item.get("category", item["action"])
            verb = "主持" if item.get("role") == "host" else KINDS.get(kind, kind)
            place = spots.get(item.get("place"), "")
            text = item.get("text", "")
            if item.get("activity"):
                text = acts[item["activity"]]["name"] + "　" + text
            if item.get("action") == "TALK":
                text = "私聊"
            seq = item["seq"]
            title = escape(f"#{seq} {time_of(start)}–{time_of(stop)} {name} {verb} {place} {text}")
            if stop > start:
                color = COLORS.get(kind, "#a9b6a3")
                parts.append(f'<span class="segment" title="{title}" style="background:{color};left:{start/end*100:.5f}%;width:{(stop-start)/end*100:.5f}%"></span>')
            rows.append([seq,time_of(start),time_of(item["stop"]),verb,place,text,item["outcome"]])
        parts.append("</div></div>")
        detail.append(f'<details><summary>{escape(name)}　·　{len(rows)} 段</summary>'+
                      table(["序号","开始","结束","动作","地点或目标","行动描述","结束事件或原因"],rows)+"</details>")
    parts.append("</div></div><h3>活动参与</h3>")
    summaries = []
    for aid, cfg in sorted(acts.items(),key=lambda pair:pair[1]["starts_at_ms"]):
        s = stats[aid]
        first = time_of(s["first"]) if s["first"] is not None else "未举办" if cfg.get("host_agent_id") else "自由参与"
        summaries.append([cfg["name"], names.get(cfg.get("host_agent_id"), "—"),
                          time_of(cfg["starts_at_ms"])+"–"+time_of(cfg["ends_at_ms"]), first,
                          len(s["people"]), len(s["cuts"]), len(s["recovery"]), len(s["speech"])])
    parts.append(table(["活动","主持","计划","实际开场","去重含主持","中断","恢复","公开发言"],summaries))
    activity_rows = []
    for span in result["spans"]:
        if span["action"] == "JOIN_ACTIVITY":
            activity_rows.append([span["seq"],acts[span["activity"]]["name"],names[span["actor"]],
                                  "主持" if span["role"]=="host" else "参与",spots[span["place"]],
                                  time_of(span["start"]),time_of(span["stop"]),span["outcome"]])
    parts.append("<details><summary>各场参加、离场与重入时刻</summary>"+table(
        ["序号","活动","角色","身份","地点","开始","结束","结束事件或原因"],activity_rows)+"</details>")
    parts.append("<h3>公开发言与来源记忆</h3>")
    all_speeches = sorted([(s["seq"],aid,s) for aid,a in stats.items() for s in a["speech"]])
    voice = {seq:s for seq,aid,s in all_speeches}
    records = []
    for aid,s in stats.items():
        for o in s["opportunities"]:
            speech = voice.get(o["seq"])
            reason = o.get("outcome") or ("规则兜底" if o["source"]=="rule" else "无正文")
            records.append([o["seq"],time_of(o["ms"]),names[acts[aid]["host_agent_id"]],o["slot"],
                            speech["text"] if speech else reason,"、".join(speech["names"]) if speech else "—",
                            o.get("version") or "见行动记录"])
    parts.append(table(["序号","校园时间","发言者","机会","正文或结果","实际收件人","模型协议"],sorted(records)))
    parts.append("<p>每格依次为记忆最终重要度、进入后续任务检索上下文的次数、决策显式引用次数。检索与引用都不能证明理解。横线表示没有该来源的记忆。</p>")
    parts.append(table(["角色",*[f"#{seq}" for seq,_,_ in all_speeches]],
                       [[name,*[" / ".join(map(str,s["rows"][name])) if name in s["rows"] else "—"
                                for _,_,s in all_speeches]] for name in sorted(names.values())]))
    if slot=="knowledge":
        matches = [[t["seq"],time_of(t["ms"]),t["src"],t["dst"],"、".join(t["codes"])] for t in result["talks"] if t["codes"]]
        parts.append("<h3>专项代号的私聊转述</h3>")
        parts.append(table(["序号","时间","直接来源","接收人","命中代号"],matches) if matches else "<p>本轮私聊没有检出完整实验代号。</p>")
    parts.append("<h3>按角色查看持续动作</h3>")
    parts.extend(detail)
    parts.append("<details><summary>拒绝、中断和模型诊断</summary>"+table(
        ["原因","次数"],sorted({**result["failures"],**(usage["errors"] or {})}.items()))+"</details>")
    return "".join(parts)


def render(results, path):
    links = "".join(f'<a href="#{slot}">{LABELS[slot]}</a>' for slot in LABELS if slot in results)
    body = "".join(page(slot, results[slot]) for slot in LABELS if slot in results)
    Path(path).write_text(STYLE + "<nav>"+links+"</nav>" + body + "</body></html>", encoding="utf8")
