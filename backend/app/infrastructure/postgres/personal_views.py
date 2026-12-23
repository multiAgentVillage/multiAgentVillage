"""Historical personal views. The next rating's old value is the value at the cursor."""
from sqlalchemy import select
from app.application.workbench import MemoryView
from app.cognition.continuity import LABELS
from app.infrastructure.postgres.models import CognitiveEntry as Entry, EventRecord, Memory


async def memory_views(session, rid, aid, seq, limit=100):
    scope = (Entry.run_id == rid, Entry.agent_id == aid)
    old_value = (select(Entry.data["previous"].astext)
        .where(*scope, Entry.item_id == "rating-" + Memory.memory_id, Entry.seq > seq)
        .order_by(Entry.seq).limit(1).correlate(Memory).scalar_subquery())
    base = (await session.execute(select(Memory, EventRecord.seq, old_value)
        .join(EventRecord, EventRecord.event_id == Memory.source_event_id)
        .where(Memory.run_id == rid, Memory.agent_id == aid, EventRecord.seq <= seq)
        .order_by(EventRecord.seq.desc(), Memory.memory_id).limit(limit))).all()
    views = [(s, MemoryView(memory_id=m.memory_id, source_event_id=m.source_event_id,
              content=m.content, sim_time_ms=m.sim_time_ms,
              importance=int(previous) if previous is not None else m.importance,
              category="他人说法" if ("dialogue" in m.topics and not m.content.startswith("我对")) else
                       "公开发言" if "public_speech" in m.topics else None)) for m, s, previous in base]
    notes = (await session.scalars(select(Entry).where(*scope, Entry.seq <= seq, Entry.kind.in_(LABELS))
                                   .order_by(Entry.seq.desc(), Entry.item_id).limit(limit))).all()
    for n in notes:
        status = {"done": "自评已完成", "cancelled": "已取消", "reminded": "已提醒"}.get(n.data["status"])
        label = LABELS[n.kind] if not status else status
        views.append((n.seq, MemoryView(memory_id=f"note-{n.seq}-{n.item_id}", source_event_id=n.event_id,
                     category=label, content=n.data["text"], sim_time_ms=n.sim_time_ms)))
    views.sort(key=lambda pair: (-pair[0], pair[1].memory_id))
    return tuple(m for _, m in views[:limit])
