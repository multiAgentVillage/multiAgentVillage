"""Operator command for matched 36h+ surprise birthday party A/B templates & read-only metrics."""
import argparse
import asyncio
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import random
import time
import urllib.error
import urllib.request
from uuid import uuid4

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert

from app.bootstrap import build_resources
from app.config import Settings
from app.domain.campus_clock import clock_for
from app.domain.configuration import default_v3_config, validate_config
from app.domain.maps import assign_initial_agent_positions, load_map_manifest
from app.infrastructure.postgres.experiments import _profile_values, creation_intent_hash
from app.infrastructure.postgres.models import AgentProfile, EventRecord, Experiment, Run
from app.stage10a_pair import routine_signature

IDS = ("stage10a-birthday-a-v2", "stage10a-birthday-b-v2")
TITLES = ("A · 清华园惊喜生日会 v2 · 单轮对照", "B · 清华园惊喜生日会 v2 · 多轮认知")
PARTY_AT = "2026-09-08T19:00"
PARTY_LOCATIONS = ("canteen-coffee-lounge", "canteen-coffee-bar")
BIRTHDAY_PERSON = "王悦"
PLANNERS = ("李沐", "林夏")

# Pure configuration hooks: the birthday party is NEVER added to system activities.
# Only li-mu (301 roommate) and lin-xia (grad 202) know at t=0; wang-yue only knows 2026-09-08 is her birthday;
# the other 14 residents start completely uninformed.
HOOKS = {
    "li-mu": (
        [
            "2026年9月8日是室友王悦的生日，我和林夏学姐商量好，9月8日19:00在紫荆咖啡角沙发座（canteen-coffee-lounge）为她办一场轻松的惊喜生日会，直接用咖啡角的饮品和甜点庆生。",
            "这场9月8日19:00的惊喜生日会必须对王悦本人严格保密，在她面前千万别说漏嘴；但我要找个自然的日常借口（比如约她9月8日19:00去紫荆咖啡角沙发座一起看秋日写生配图）把她准时带到现场，约好后提醒她记清9月8日19:00这个具体日期时间。",
            "我想趁9月7日和9月8日白天在宿舍、食堂和校园活动里遇到熟悉同学时，口头悄悄邀请大家9月8日19:00到紫荆咖啡角沙发座一起给王悦庆生，并请大家帮着保密和继续转告朋友；已经邀请过的同学记在心里，不用反复再请。",
            "等到9月8日19:00前后，一旦在紫荆咖啡角看到王悦到场，我就当众（TALK 时设 aloud=true）向她喊出生日快乐并招呼在场的所有同学一起围过来庆生。",
        ],
        [
            "借日常碰面悄悄邀请不同宿舍的同学9月8日19:00到紫荆咖啡角沙发座参加王悦惊喜生日会，遇到王悦严守秘密",
            "找个自然借口约王悦9月8日19:00去紫荆咖啡角沙发座，9月8日19:00准时到场，见到王悦后当众喊出惊喜招呼大家一起庆生",
        ],
    ),
    "lin-xia": (
        [
            "2026年9月8日是王悦的生日，我和李沐约好9月8日19:00在紫荆咖啡角沙发座（canteen-coffee-lounge）给她办一场轻松的惊喜生日会，用咖啡角的饮品和甜点庆生，一定要对王悦本人保密。",
            "9月7日和9月8日白天在研博楼、大礼堂讲座、荷塘写生沙龙或大草坪遇到陈宇、沈知行老师或其他熟悉同学时，我想悄悄告诉他们9月8日19:00去紫荆咖啡角沙发座帮王悦庆生，请大家保密并顺便转告熟人；通知过的人就不再重复打扰。",
            "9月8日19:00前先到紫荆咖啡角沙发座等候，若看到王悦抵达现场，就当众（TALK 时设 aloud=true）祝她生日快乐并招呼在场的同学们一起开始庆生。",
        ],
        [
            "协助李沐悄悄通知研博同学、老师和参加活动的熟人9月8日19:00到紫荆咖啡角沙发座参加王悦惊喜生日会，面对王悦绝不剧透",
            "9月8日19:00前赶到紫荆咖啡角沙发座等候，见到王悦到场后当众送上祝福并和大家一起庆生",
        ],
    ),
    "wang-yue": (
        [
            "2026年9月8日是我的生日，不过我没特意张罗，准备9月7日和9月8日照常逛逛校园、画画水彩、和朋友轻松吃顿饭或赴约就好。",
        ],
        [],
    ),
}

# Daily schedule contains BOTH independent non-overlapping activities (09:00, 16:00)
# AND overlapping interest-diverging activities (14:00-15:15 tech vs 14:15-15:30 arts).
# Zijing coffee corner has ZERO system activities on both days so 19:00 attendance is purely spontaneous.
DAILY_ACTIVITIES = (
    (
        "tsinghua-lecture", "hosted", "shen-zhixing",
        "auditorium-stage", ["auditorium-seats", "auditorium-hearth"],
        540, 615,
        ("大礼堂·建筑与园林讲座", "聊聊清华早期建筑空间、二校门旧闻与校园园林美学。"),
        ("大礼堂·古建测绘分享会", "结合老馆与大礼堂案例，交流校园建筑历史与空间尺度。"),
    ),
    (
        "xuetang-tech-seminar", "hosted", "lu-mingyuan",
        "xuetang-seminar-table", ["xuetang-seminar-table"],
        840, 915,
        ("清华学堂·AI 与系统研讨", "探讨多智能体系统、算法研究与嵌入式控制等工科前沿。"),
        ("清华学堂·智能硬件与算法沙龙", "交流算法设计、芯片硬件与系统架构的科研实践。"),
    ),
    (
        "lotus-art-salon", "hosted", "lin-xia",
        "lotus-pavilion", ["lotus-pavilion", "lotus-stone-bridge", "lotus-shore-bench"],
        855, 930,
        ("荷塘·秋日诗歌与水彩写生", "在荷塘边读诗、聊水彩写生、摄影构图与文艺创作。"),
        ("荷塘·水景摄影与人文茶叙", "分享校园摄影作品、手绘速写、舞台台词与人文随笔。"),
    ),
    (
        "lawn-campus-meetup", "open", None,
        "great-lawn-center", ["great-lawn-center", "plaza-benches"],
        960, 1020,
        ("大草坪·秋日社团音乐与交流", "大草坪自由散步、吉他弹唱、摄影打卡与跨院系闲聊，可随时加入。"),
        ("大草坪·午后漫步与社团交流", "晚饭前在大草坪晒太阳、听民谣聊天、交流校园新鲜事，可自由出入。"),
    ),
)

TECH_INTEREST_AGENTS = {"陆明远", "陈宇", "苏晴", "赵航", "何然", "沈一"}
ART_INTEREST_AGENTS = {"林夏", "王悦", "李沐", "顾泽", "宋琪", "唐墨", "白露", "许安", "孙可"}

_PARTY_KEYWORDS = ("生日会", "惊喜", "庆生", "派对", "聚会", "咖啡角", "19:00", "七点", "7点")
_INVITE_KEYWORDS = ("生日会", "惊喜", "庆生", "派对", "给王悦", "帮王悦", "为王悦")
_SPOILER_KEYWORDS = ("生日会", "惊喜", "庆生", "派对", "蛋糕", "保密", "悄悄")
_EXCUSE_KEYWORDS = ("咖啡角", "写生", "配图", "画", "喝咖啡", "拿铁", "19:00", "七点", "7点")
_CELEBRATE_KEYWORDS = ("生日快乐", "惊喜", "祝你生日", "庆生", "许愿", "蛋糕", "干杯", "生日")


def pair():
    base = default_v3_config("tsinghua17_hybrid")
    base.pop("cognition")
    base["name"] = "清华园 · 惊喜生日会与兴趣择场对照 v2"
    base["budget"]["max_model_requests"] = 3600
    clock = clock_for(base)

    name_to_id = {actor["name"]: actor["agent_id"] for actor in base["agents"]}
    for actor in base["agents"]:
        # Normalize preset Chinese-name relationship keys to agent_ids for clean ID remapping & frontend editing.
        actor["relationships"] = {
            name_to_id.get(k, k): v for k, v in (actor.get("relationships") or {}).items()
        }
        if hook := HOOKS.get(actor["agent_id"]):
            extra_memories, extra_goals = hook
            actor["initial_memories"].extend(extra_memories)
            actor["goals"].extend(extra_goals)

    activities = []
    for day in range(2):
        for slug, kind, host, loc, places, start, end, d1, d2 in DAILY_ACTIVITIES:
            title, desc = d1 if day == 0 else d2
            item = {
                "activity_id": f"d{day + 1}-{slug}",
                "activity_type": kind,
                "name": f"第{day + 1}日·{title}",
                "description": desc,
                "location_id": loc,
                "participant_location_ids": list(places),
                **clock.window(1440 * day + start, 1440 * day + end),
            }
            if host is not None:
                item["host_agent_id"] = host
            activities.append(item)
    base["activities"] = activities
    return validate_config(base), validate_config({**base, "cognition": {"version": 1, "budget_days": 2}})


def storage_pair():
    """Assign globally unique, reproducible agent IDs with matched rule routine signatures."""
    a, b = pair()
    rng = random.Random("stage10a-birthday-v2")
    maps = [{}, {}]
    for index, actor in enumerate(a["agents"]):
        def draw():
            return f"agent-{index:02x}{rng.getrandbits(120):030x}"

        left = draw()
        signature = routine_signature(a, actor, left)
        for _ in range(10000):
            right = draw()
            if routine_signature(b, actor, right) == signature:
                break
        else:
            raise ValueError("No matching rule schedule found")
        maps[0][actor["agent_id"]] = left
        maps[1][actor["agent_id"]] = right
    for cfg, ids in zip((a, b), maps):
        for agent in cfg["agents"]:
            agent["agent_id"] = ids[agent["agent_id"]]
            agent["relationships"] = {ids.get(k, k): v for k, v in agent["relationships"].items()}
        for activity in cfg["activities"]:
            if activity.get("host_agent_id"):
                activity["host_agent_id"] = ids[activity["host_agent_id"]]
    verify_pair(a, b)
    return a, b


def comparable(config):
    data = deepcopy(config)
    data.pop("cognition", None)
    mapping = {a["agent_id"]: a["name"] for a in data["agents"]}
    manifest = load_map_manifest(data["map_id"])
    positions = assign_initial_agent_positions(manifest, data["agents"])
    for agent in data["agents"]:
        aid = agent.pop("agent_id")
        agent["slot"] = positions[aid]
        agent["routine"] = routine_signature(config, agent, aid)
        agent["relationships"] = {mapping.get(k, k): v for k, v in agent["relationships"].items()}
    for activity in data["activities"]:
        if activity.get("host_agent_id"):
            activity["host_agent_id"] = mapping[activity["host_agent_id"]]
    return data


def verify_pair(a, b):
    if ("cognition" in a or b.get("cognition") != {"version": 1, "budget_days": 2}
            or comparable(a) != comparable(b)):
        raise ValueError("Birthday A/B conditions differ")


async def install(sessions):
    """Idempotently install both matched birthday templates without overwriting edited templates."""
    configs = storage_pair()
    result = {}
    async with sessions.begin() as session:
        for eid, title, config in zip(IDS, TITLES, configs):
            intent = creation_intent_hash(eid, title, config)
            created = await session.scalar(insert(Experiment).values(
                experiment_id=eid, name=title, config=config, creation_intent_hash=intent,
            ).on_conflict_do_nothing(index_elements=[Experiment.experiment_id]).returning(Experiment.experiment_id))
            record = await session.get(Experiment, eid, with_for_update=True)
            if record.config != config or record.name != title or record.creation_intent_hash != intent:
                raise ValueError(f"Template {eid} already edited, no changes made")
            if created:
                session.add_all(AgentProfile(**_profile_values(eid, a)) for a in config["agents"])
                await session.flush()
            profiles = (await session.scalars(select(AgentProfile).where(AgentProfile.experiment_id == eid))).all()
            expected = {a["agent_id"]: _profile_values(eid, a) for a in config["agents"]}
            if len(profiles) != len(expected) or any(
                    any(getattr(p, k) != v for k, v in expected[p.agent_id].items()) for p in profiles):
                raise ValueError(f"Profile mismatch in {eid}")
            result[eid] = "created" if created else "unchanged"
    return result


def analyze_events(config: dict, events: list[dict]) -> dict:
    """Pure read-only analysis of birthday emergence, secrecy, deduplication, and activity selection."""
    clock = clock_for(config)
    names = {a["agent_id"]: a["name"] for a in config["agents"]}
    beds = {a["agent_id"]: a["initial_location_id"] for a in config["agents"]}
    party_ms = clock.at(PARTY_AT)
    window_start = party_ms - clock.duration(30)   # 18:30
    window_end = party_ms + clock.duration(90)     # 20:30

    informed_at: dict[str, dict] = {
        name: {"at": clock.format(0), "seq": 0, "by": "initial"} for name in PLANNERS
    }
    invite_edges = Counter()
    spoilers_to_birthday = []
    excuses_to_birthday = []
    party_arrivals: dict[str, str] = {}
    party_talks = []
    aloud_party_talks = []
    party_waits = []
    activity_joins: dict[str, set[str]] = {}
    sleep_nights: dict[str, list[dict]] = {}
    total_messages = 0

    for ev in events:
        etype, ms, seq, p = ev["type"], ev["sim_time_ms"], ev["seq"], ev["payload"]
        if etype == "MessageDelivered":
            total_messages += 1
            frm = names.get(p.get("from_agent_id", ""), p.get("from_agent_id", ""))
            to = names.get(p.get("to_agent_id", ""), p.get("to_agent_id", ""))
            msg = str(p.get("message") or "")
            loc = p.get("location_id")

            if to == BIRTHDAY_PERSON:
                if ms < window_start:
                    if any(k in msg for k in _SPOILER_KEYWORDS):
                        spoilers_to_birthday.append({"seq": seq, "at": clock.format(ms), "from": frm, "message": msg})
                    elif any(k in msg for k in _EXCUSE_KEYWORDS):
                        excuses_to_birthday.append({"seq": seq, "at": clock.format(ms), "from": frm, "message": msg})
            elif any(k in msg for k in _INVITE_KEYWORDS) and any(k in msg for k in _PARTY_KEYWORDS):
                invite_edges[(frm, to)] += 1
                if to not in informed_at and to != BIRTHDAY_PERSON:
                    informed_at[to] = {"at": clock.format(ms), "seq": seq, "by": frm}

            if window_start <= ms <= window_end and loc in PARTY_LOCATIONS:
                party_arrivals.setdefault(frm, clock.format(ms))
                party_arrivals.setdefault(to, clock.format(ms))
                if any(k in msg for k in _CELEBRATE_KEYWORDS):
                    entry = {
                        "seq": seq,
                        "at": clock.format(ms),
                        "from": frm,
                        "to": to,
                        "aloud": bool(p.get("aloud")),
                        "overheard_count": len(p.get("overheard_agent_ids") or ()),
                        "message": msg,
                    }
                    party_talks.append(entry)
                    if entry["aloud"]:
                        aloud_party_talks.append(entry)

        elif etype == "AgentArrived":
            who = names.get(p.get("agent_id", ""), "")
            if window_start <= ms <= window_end and p.get("location_id") in PARTY_LOCATIONS and who:
                party_arrivals.setdefault(who, clock.format(ms))

        elif etype == "ActionStarted":
            who = names.get(p.get("agent_id", ""), "")
            kind = p.get("type")
            if kind == "JOIN_ACTIVITY" and p.get("activity_id") and who:
                activity_joins.setdefault(p["activity_id"], set()).add(who)
            elif kind == "WAIT" and who:
                loc = p.get("location_id")
                desc = str(p.get("description") or "")
                if window_start <= ms <= window_end and loc in PARTY_LOCATIONS:
                    party_arrivals.setdefault(who, clock.format(ms))
                    if any(k in desc for k in _CELEBRATE_KEYWORDS + ("派对", "生日会", "等王悦", "布置")):
                        party_waits.append({"seq": seq, "at": clock.format(ms), "agent": who, "description": desc})
                if p.get("activity_kind") == "sleep":
                    sleep_nights.setdefault(who, []).append({
                        "at": clock.format(ms),
                        "at_bed": loc == beds.get(p.get("agent_id")),
                    })

    spread_invited = {k: v for k, v in informed_at.items() if k not in PLANNERS}
    repeat_invites = {f"{a}->{b}": c for (a, b), c in invite_edges.items() if c > 1}

    overlap_audit = {}
    for day in (1, 2):
        tech = sorted(activity_joins.get(f"d{day}-xuetang-tech-seminar", set()))
        arts = sorted(activity_joins.get(f"d{day}-lotus-art-salon", set()))
        overlap_audit[f"day{day}"] = {
            "tech_seminar": tech,
            "tech_interest_match": sum(1 for n in tech if n in TECH_INTEREST_AGENTS),
            "art_salon": arts,
            "art_interest_match": sum(1 for n in arts if n in ART_INTEREST_AGENTS),
            "lecture_independent": sorted(activity_joins.get(f"d{day}-tsinghua-lecture", set())),
            "lawn_independent": sorted(activity_joins.get(f"d{day}-lawn-campus-meetup", set())),
        }

    return {
        "party_target": {"at": PARTY_AT, "locations": list(PARTY_LOCATIONS), "birthday_person": BIRTHDAY_PERSON},
        "total_messages": total_messages,
        "propagation": {
            "initial_planners": list(PLANNERS),
            "newly_informed_count": len(spread_invited),
            "newly_informed": spread_invited,
            "total_invite_mentions": sum(invite_edges.values()),
            "unique_invite_pairs": len(invite_edges),
            "repeat_invite_pairs": repeat_invites,
        },
        "secrecy": {
            "spoiler_count_to_birthday": len(spoilers_to_birthday),
            "spoilers": spoilers_to_birthday,
            "cover_excuse_count": len(excuses_to_birthday),
            "cover_excuses": excuses_to_birthday,
        },
        "convergence": {
            "window": f"{clock.format(window_start)}~{clock.format(window_end)}",
            "attendee_count": len(party_arrivals),
            "birthday_person_arrived": BIRTHDAY_PERSON in party_arrivals,
            "informed_attendee_count": sum(1 for n in party_arrivals if n in informed_at),
            "attendees": party_arrivals,
            "celebration_talks": len(party_talks),
            "aloud_party_talks": len(aloud_party_talks),
            "celebration_waits": len(party_waits),
            "sample_celebration_talks": party_talks[:10],
        },
        "activity_interest_selection": overlap_audit,
        "sleep_summary": {
            "agents_slept": len(sleep_nights),
            "sleep_events_total": sum(len(v) for v in sleep_nights.values()),
            "sleep_at_own_bed": sum(1 for items in sleep_nights.values() for x in items if x["at_bed"]),
        },
    }


async def analyze_run(session, run_id: str) -> dict:
    run = await session.get(Run, run_id)
    if not run:
        raise ValueError(f"Run {run_id} not found")
    rows = (await session.scalars(select(EventRecord).where(
        EventRecord.run_id == run_id, EventRecord.seq <= run.last_seq,
    ).order_by(EventRecord.seq))).all()
    events = [{"seq": r.seq, "type": r.type, "sim_time_ms": r.sim_time_ms, "payload": r.payload} for r in rows]
    metrics = analyze_events(run.config_snapshot, events)
    return {
        "run_id": run_id,
        "experiment_id": run.experiment_id,
        "status": run.status,
        "cognition": run.config_snapshot.get("cognition"),
        "sim_time_ms": run.sim_time_ms,
        "campus_time": clock_for(run.config_snapshot).format(run.sim_time_ms),
        "model_requests_used": run.model_requests_used,
        "model_requests_reserved": run.model_requests_reserved,
        **metrics,
    }


def _api_json(base_url: str, method: str, path: str, body: dict | None = None) -> dict:
    url = base_url.rstrip("/") + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{method} {path} -> HTTP {exc.code}: {detail}") from exc


def _submit_cmd(base_url: str, run_id: str, cmd_type: str, payload: dict | None = None) -> dict:
    return _api_json(base_url, "POST", f"/runs/{run_id}/commands", {
        "request_id": f"req-{uuid4().hex[:12]}",
        "type": cmd_type,
        "schema_version": 1,
        "payload": payload or {},
    })


def _wait_status(base_url: str, run_id: str, expected: tuple[str, ...], timeout_seconds: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout_seconds
    while True:
        state = _api_json(base_url, "GET", f"/runs/{run_id}/state")
        if state.get("status") in expected:
            return state
        if time.monotonic() >= deadline:
            raise RuntimeError(f"Timed out waiting for {run_id} in {expected}, got {state.get('status')}")
        time.sleep(0.5)


async def run_control_groups(
    sessions,
    *,
    groups: tuple[str, ...],
    api_url: str,
    target_campus_time: str,
    poll_seconds: float,
    out_dir: Path | None,
) -> dict:
    from app.diagnostics import report as diagnostics_report
    from app.stage10a_report import report as stage10a_report

    id_by_group = {"a": IDS[0], "b": IDS[1]}
    completed = {}
    for group in groups:
        runs = _api_json(api_url, "GET", "/runs").get("items", [])
        active = [r["run_id"] for r in runs if r.get("status") == "RUNNING"]
        if active:
            raise RuntimeError(f"Aborting: active RUNNING runs detected: {active}")
        exp_id = id_by_group[group]
        run_id = f"bday-{group}-{uuid4().hex[:12]}"
        print(f"[{group.upper()}] Creating run {run_id} from {exp_id}...", flush=True)
        _api_json(api_url, "POST", "/runs", {"experiment_id": exp_id, "run_id": run_id})
        _submit_cmd(api_url, run_id, "ValidateConfig")
        _wait_status(api_url, run_id, ("READY", "RUNNING", "FAILED"))
        _submit_cmd(api_url, run_id, "StartRun")
        _wait_status(api_url, run_id, ("RUNNING", "FINISHED", "FAILED"))
        print(f"[{group.upper()}] Running {run_id} until campus_time >= {target_campus_time}...", flush=True)
        try:
            while True:
                state = _api_json(api_url, "GET", f"/runs/{run_id}/state")
                campus_time = state.get("campus_time") or ""
                status = state.get("status")
                budget = state.get("budget") or {}
                at_coffee = [
                    a["name"] for a in state.get("agents", [])
                    if a.get("location_id") in PARTY_LOCATIONS
                ]
                print(
                    f"[{group.upper()}] {campus_time} | status={status} | seq={state.get('last_seq')} "
                    f"| budget={budget.get('used', 0)}+{budget.get('reserved', 0)}/{budget.get('max', 0)} "
                    f"| coffee({len(at_coffee)})={','.join(at_coffee)}",
                    flush=True,
                )
                if status in ("FINISHED", "FAILED"):
                    break
                if campus_time and campus_time >= target_campus_time:
                    print(f"[{group.upper()}] Stopping {run_id} at {campus_time}...", flush=True)
                    _submit_cmd(api_url, run_id, "StopRun")
                    for _ in range(45):
                        await asyncio.sleep(1.0)
                        final = _api_json(api_url, "GET", f"/runs/{run_id}/state")
                        if final.get("status") in ("FINISHED", "FAILED") and (final.get("budget") or {}).get("reserved", 0) == 0:
                            break
                    break
                await asyncio.sleep(poll_seconds)
        except KeyboardInterrupt:
            _submit_cmd(api_url, run_id, "PauseRun")
            raise

        completed[group] = run_id
        if out_dir is not None:
            dest = out_dir / f"{group}-{run_id}"
            dest.mkdir(parents=True, exist_ok=True)
            async with sessions() as session:
                await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
                metrics = await analyze_run(session, run_id)
                summary = await stage10a_report(session, run_id, evidence=False)
                evidence = await stage10a_report(session, run_id, evidence=True)
                diag = await diagnostics_report(session, run_id)
            (dest / "birthday-metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
            (dest / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
            (dest / "diagnostics.json").write_text(json.dumps(diag, ensure_ascii=False, indent=2), encoding="utf-8")
            (dest / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False), encoding="utf-8")
            print(f"[{group.upper()}] Exported reports to {dest}", flush=True)
    return {"completed_runs": completed}


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("preview", help="Print the matched A/B birthday configs without touching DB")
    sub.add_parser("install", help="Idempotently install both matched birthday templates in DB")
    ap = sub.add_parser("analyze", help="Read-only birthday emergence & activity-choice analysis for a Run")
    ap.add_argument("run_id")
    rp = sub.add_parser("run", help="Launch, monitor, gracefully stop, and export A/B birthday runs via live API")
    rp.add_argument("--group", choices=("a", "b", "both"), default="both")
    rp.add_argument("--api-url", default="http://127.0.0.1:8000")
    rp.add_argument("--target-campus-time", default="2026-09-08T21:30")
    rp.add_argument("--poll-seconds", type=float, default=15.0)
    rp.add_argument("--out-dir", type=Path, default=None)
    args = parser.parse_args()

    if args.action == "preview":
        return dict(zip(IDS, pair()))
    resources = build_resources(Settings())
    try:
        if args.action == "install":
            return await install(resources.sessions)
        if args.action == "run":
            groups = ("a", "b") if args.group == "both" else (args.group,)
            return await run_control_groups(
                resources.sessions,
                groups=groups,
                api_url=args.api_url,
                target_campus_time=args.target_campus_time,
                poll_seconds=args.poll_seconds,
                out_dir=args.out_dir,
            )
        async with resources.sessions() as session:
            await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            return await analyze_run(session, args.run_id)
    finally:
        await resources.close()


if __name__ == "__main__":
    print(json.dumps(asyncio.run(main()), ensure_ascii=False, indent=2))
