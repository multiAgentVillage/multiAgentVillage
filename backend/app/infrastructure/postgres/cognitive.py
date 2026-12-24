"""Private projections in the event's own transaction. No model calls or world mutations."""
from sqlalchemy import or_, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import aliased

from app.domain.campus_clock import clock_for
from app.domain.decisions import PersonalContext, PersonalNote, MemoryRefView
from app.domain.events import EventType
from app.infrastructure.postgres.models import CognitiveEntry as Entry, CommandRecord, DecisionJob, EventRecord, Memory
from app.infrastructure.postgres.observations import ensure_event_memories

REASONS = {"target_busy": "对方忙，没能交谈", "not_nearby": "未能碰面", "no_route": "无法到达目的地",
           "actor_busy": "自己仍在行动，这次尝试未执行", "invalid_target": "目标不可用"}


def latest(seq=None):
    newer = aliased(Entry)
    q = select(newer.seq).where(newer.run_id == Entry.run_id, newer.agent_id == Entry.agent_id,
                                newer.item_id == Entry.item_id, newer.seq > Entry.seq)
    if seq is not None:
        q = q.where(newer.seq <= seq)
    return ~q.correlate(Entry).exists()


def row(event, actor, item, kind, data, due=None):
    return dict(run_id=event.run_id, agent_id=actor, item_id=item, kind=kind, seq=event.seq,
                event_id=event.event_id, sim_time_ms=event.sim_time_ms, data=data, due_ms=due)


async def project(session, run, events):
    """Called after assigning sequence numbers but before committing events and outbox."""
    rows = []
    for e in events:
        p = e.payload
        if (p.get("experience") or p.get("public_speech") or e.type in
                (EventType.MESSAGE_DELIVERED, EventType.NOTICE_PUBLISHED, EventType.RUN_STARTED,
                 EventType.AGENT_OBSERVED, EventType.OBJECT_OBSERVED, EventType.OBJECT_MOVED)):
            await ensure_event_memories(session, run, e)
    for e in events:
        p = e.payload
        actor = p.get("agent_id")
        # Preserve what was actually interrupted, without treating it as a new promise.
        experience = p.get("experience") or {}
        if (e.type == EventType.ACTION_INTERRUPTED and actor and experience.get("description")
                and experience.get("type") in ("WAIT", "JOIN_ACTIVITY")
                and p.get("reason") == "conversation_started"):
            mid = await session.scalar(select(Memory.memory_id).where(
                Memory.run_id == e.run_id, Memory.agent_id == actor, Memory.source_event_id == e.event_id))
            if mid:
                rows.append(row(e, actor, "interruption", "interruption", {
                    "text": experience["description"][:120], "ref": mid, "action_id": p["action_id"],
                    "start": experience["started_at_ms"]}))
        if (e.type == EventType.ACTION_REJECTED and p.get("reason") in REASONS
                and any(a["agent_id"] == actor for a in run.config_snapshot["agents"])):
            rows.append(row(e, actor, "failure", "failure", {"text": REASONS[p["reason"]]}))

        # Player actions create memories, but are not autonomous decision turns.
        if e.type != EventType.DECISION_RECORDED or not actor or p.get("source") == "human":
            continue
        command = await session.get(CommandRecord, e.causation_id)
        job = None
        if command and command.request_id.startswith("proposal:"):
            job = await session.get(DecisionJob, command.request_id.removeprefix("proposal:"))
            if not (job and job.run_id == e.run_id and job.agent_id == actor and
                    (job.result or {}).get("proposal_command_id") == e.causation_id):
                job = None
        ctx = job.input_context.get("context", {}) if job else {}
        stimulus = ctx.get("trigger_event_type") or "自主行动"
        descriptions = {"MessageDelivered": "收到私聊", "AgentArrived": "抵达", "ActionCompleted": "动作结束",
                        "ScheduleDue": "日程到点", "ActionInterrupted": "动作中断", "Reminder": "约定将至"}
        stimulus_label = (
            "听到当众发言"
            if stimulus == "MessageDelivered" and str(ctx.get("trigger_summary") or "").startswith("在同区域听到")
            else descriptions.get(stimulus, "根据当时情况作出决定")
        )
        action = p["action"]
        if action == "TALK":
            target_id = p.get("target") or ""
            target_name = next((a.get("name", target_id) for a in run.config_snapshot.get("agents", [])
                                if isinstance(a, dict) and a.get("agent_id") == target_id), target_id)
            spoken = (p.get("message") or "").strip()
            if spoken:
                snippet = spoken[:60] + ("…" if len(spoken) > 60 else "")
                intent = f"对{target_name}说「{snippet}」"
            else:
                intent = p.get("summary") or f"与{target_name}交谈"
        else:
            intent = p.get("summary", "")
        if p.get("continue_current"):
            intent = "沿用原行动与原截止"
        turn = {"stimulus": stimulus_label,
                "text": f"{action} {p.get('target') or ''} {intent[:120]}",
                "rule": p["source"] == "rule"}
        turn["action_id"] = p.get("continue_current") or next((
            m.payload.get("action_id") for m in events
            if m.causation_id == e.causation_id and m.payload.get("agent_id") == actor
            and m.type in (EventType.ACTION_STARTED, EventType.AGENT_ARRIVED)
        ), None)
        rows.append(row(e, actor, "turn", "turn", turn))
        if not job:
            continue
        staged = {n["item_id"]: n for n in job.result.get("personal_notes", [])}
        if staged:
            job.result = {k: v for k, v in job.result.items() if k != "personal_notes"}
        # A reminder is consumed only when an action based on that view is accepted.
        due_notes = [] if ctx.get("speech_task") else (ctx.get("cognition") or {}).get("notes", [])
        for n in due_notes:
            if n.get("due_ms") is not None and n["due_ms"] <= ctx["sim_time_ms"]:
                staged.setdefault(n["item_id"], {**n, "due_ms": None, "status": "reminded"})
        for key, note in staged.items():
            anchor = e
            if note["kind"] == "promise" and note["status"] == "active":
                anchor = next((m for m in events if m.type == EventType.MESSAGE_DELIVERED
                               and m.causation_id == e.causation_id and m.payload.get("from_agent_id") == actor
                               and m.payload.get("to_agent_id") == note["peer"]), None)
                if not anchor:
                    continue
                mem = await session.scalar(select(Memory.memory_id).where(
                    Memory.run_id == run.run_id, Memory.agent_id == actor, Memory.source_event_id == anchor.event_id))
                if not mem:
                    continue
                note = {**note, "refs": [mem, *note["refs"]][:6]}
            if note["kind"] == "rating":
                memory = await session.get(Memory, note["refs"][0])
                if not memory or memory.run_id != e.run_id or memory.agent_id != actor:
                    continue
                note = {**note, "previous": memory.importance}
                memory.importance = int(note["text"])
            rows.append(row(anchor, actor, key, note["kind"], note, note.get("due_ms")))
    if rows:
        await session.execute(insert(Entry).values(rows).on_conflict_do_nothing())


async def load_personal(session, run, actor):
    scope = (Entry.run_id == run.run_id, Entry.agent_id == actor, Entry.seq <= run.last_seq,
             Entry.sim_time_ms <= run.sim_time_ms)
    turns = (await session.scalars(select(Entry).where(*scope, Entry.kind == "turn")
                                   .order_by(Entry.seq.desc()).limit(4))).all()
    failures = (await session.scalars(select(Entry).where(*scope, Entry.kind == "failure",
        Entry.seq > (turns[0].seq if turns else 0)).order_by(Entry.seq.desc()).limit(1))).all()
    interruption = await session.scalar(select(Entry).where(*scope, Entry.kind == "interruption")
                                        .order_by(Entry.seq.desc()).limit(1))
    if interruption is not None:
        clock = clock_for(run.config_snapshot)
        stale_window = clock.duration(120) if clock else 120_000
        if run.sim_time_ms - interruption.sim_time_ms > stale_window:
            interruption = None
        else:
            resolved = await session.scalar(select(EventRecord.seq).where(
                EventRecord.run_id == run.run_id,
                EventRecord.seq > interruption.seq,
                EventRecord.seq <= run.last_seq,
                EventRecord.sim_time_ms <= run.sim_time_ms,
                EventRecord.type == EventType.ACTION_COMPLETED.value,
                EventRecord.payload["agent_id"].astext == actor,
                EventRecord.payload["type"].astext.in_(("WAIT", "JOIN_ACTIVITY")),
            ).limit(1))
            if resolved is not None:
                interruption = None
    notes = []
    for kinds, limit in [(("promise", "goal"), 12), (("insight", "impression", "lesson"), 12)]:
        rows = (await session.scalars(select(Entry).where(*scope, Entry.kind.in_(kinds), latest(run.last_seq),
            Entry.data["status"].astext.in_(("active", "reminded")))
            .order_by(Entry.due_ms.asc().nulls_last(), Entry.seq.desc(), Entry.item_id).limit(limit))).all()
        notes.extend(PersonalNote.model_validate({**r.data, "seq": r.seq}) for r in rows)
    last = await session.scalar(select(Entry).where(*scope, Entry.kind == "compact")
                                .order_by(Entry.seq.desc()).limit(1))
    cursor = last.data["seq"] if last else 0
    cursor_id = last.data["refs"][0] if last and last.data.get("refs") else ""
    batch = (await session.execute(select(Memory, EventRecord.seq).join(
        EventRecord, EventRecord.event_id == Memory.source_event_id).where(
        Memory.run_id == run.run_id, Memory.agent_id == actor, EventRecord.run_id == run.run_id,
        Memory.sim_time_ms <= run.sim_time_ms, EventRecord.seq <= run.last_seq,
        tuple_(EventRecord.seq, Memory.memory_id) > (cursor, cursor_id),
        ~Memory.topics.contains(["initial"]),
        ~Memory.topics.contains(["observation"]),
        or_(Memory.importance >= 4, EventRecord.type == EventType.ACTION_INTERRUPTED.value)
    ).order_by(EventRecord.seq, Memory.memory_id).limit(24))).all()
    evidence = tuple(MemoryRefView(memory_id=m.memory_id, seq=seq, topics=tuple(m.topics), source_event_id=m.source_event_id,
                                    sim_time_ms=m.sim_time_ms, content=m.content, importance=m.importance)
                     for m, seq in reversed(batch))
    ids = {t.data["action_id"] for t in turns if t.data.get("action_id")}
    outcomes = {}
    if ids:
        records = (await session.execute(select(EventRecord.type, EventRecord.payload["action_id"].astext)
            .where(EventRecord.run_id == run.run_id, EventRecord.seq.between(turns[-1].seq, run.last_seq),
                   EventRecord.sim_time_ms <= run.sim_time_ms, EventRecord.payload["agent_id"].astext == actor,
                   EventRecord.payload["action_id"].astext.in_(ids),
                   EventRecord.type.in_(("ActionCompleted", "ActionInterrupted", "AgentArrived")))
            .order_by(EventRecord.seq).limit(4))).all()
        labels = {"ActionCompleted": "动作结束", "ActionInterrupted": "被中断", "AgentArrived": "已抵达"}
        outcomes = {aid: labels[kind] for kind, aid in records}
    history, result = [], ""
    for t in reversed(turns):
        history.append((result + t.data["stimulus"], ("规则代行 " if t.data["rule"] else "我的选择 ") + t.data["text"]))
        actual = outcomes.get(t.data.get("action_id"))
        result = f"上次行动{actual}。" if actual else ""
    return PersonalContext(
        turns=tuple(history), notes=tuple(notes), evidence=evidence,
        interruption=MemoryRefView(memory_id=interruption.data["ref"], source_event_id=interruption.event_id,
            seq=interruption.seq, content=interruption.data["text"], sim_time_ms=interruption.sim_time_ms,
            importance=4) if interruption else None,
        feedback=tuple(filter(None, [result, *(r.data["text"] for r in failures)])))


async def long_term(session, run, actor, personal, nearby, recent):
    """Bounded lookups also run when embedding is disabled, including personal sessions."""
    ids = [mid for n in personal.notes for mid in n.refs]
    cutoff = recent[-1][1] if recent else run.last_seq + 1
    base = select(Memory, EventRecord.seq).join(EventRecord, EventRecord.event_id == Memory.source_event_id).where(
        Memory.run_id == run.run_id, Memory.agent_id == actor, EventRecord.run_id == run.run_id,
        EventRecord.seq <= run.last_seq, Memory.sim_time_ms <= run.sim_time_ms)
    out = {}
    for predicate, limit in [(Memory.memory_id.in_(ids), 12),
                             (or_(False, *(Memory.topics.contains([a.agent_id]) for a in nearby)), 10),
                             (Memory.topics.contains(["public_speech"]), 5),
                             (Memory.importance >= 6, 5)]:
        matches = (await session.execute(base.where(predicate, EventRecord.seq < cutoff)
                   .order_by(Memory.importance.desc(), Memory.sim_time_ms.desc(), Memory.memory_id)
                   .limit(limit))).all()
        for m, seq in matches:
            out[m.memory_id] = (m, seq)
    return list(out.values())
