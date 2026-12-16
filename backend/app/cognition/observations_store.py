"""PostgreSQL adapter: a cognition receipt and its memories share a transaction (zero external I/O). 规范位置：app.cognition.observations_store。"""
import logging
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.simulation.events import DomainEvent, EventType
from app.kernel.models import AgentState, ConsumerReceipt, EventRecord, Memory, Run

logger = logging.getLogger(__name__)


async def ensure_event_memories(
    session: AsyncSession,
    run: Run,
    event: DomainEvent,
    *,
    notice_agent_ids: tuple[str, ...] | None = None,
) -> int:
    """Idempotently persist baseline plain-text memories for an authoritative event."""
    profiles = {
        agent["agent_id"]: agent
        for agent in run.config_snapshot.get("agents", [])
        if isinstance(agent, dict) and isinstance(agent.get("agent_id"), str)
    }
    rows: list[dict] = []

    if event.type == EventType.RUN_STARTED:
        agent_ids_in_run = set((await session.scalars(
            select(AgentState.agent_id).where(AgentState.run_id == event.run_id),
        )).all())
        for agent_id, profile in profiles.items():
            if agent_id not in agent_ids_in_run:
                continue
            initial_memories = profile.get("initial_memories") or ()
            for idx, text in enumerate(initial_memories):
                if not isinstance(text, str) or not text.strip():
                    continue
                memory_id = "mem-" + str(uuid5(NAMESPACE_URL, f"initial:{event.run_id}:{agent_id}:{idx}"))
                rows.append({
                    "memory_id": memory_id,
                    "run_id": event.run_id,
                    "agent_id": agent_id,
                    "source_event_id": event.event_id,
                    "sim_time_ms": 0,
                    "content": text.strip(),
                    "importance": 6,
                    "topics": ["initial"],
                })

    elif event.type == EventType.NOTICE_PUBLISHED:
        content = event.payload.get("content")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("notice content is required")
        target_ids = notice_agent_ids
        if target_ids is None:
            raw_audience = event.payload.get("recipient_agent_ids")
            if isinstance(raw_audience, (list, tuple)):
                target_ids = tuple(dict.fromkeys(aid for aid in raw_audience if isinstance(aid, str) and aid))
            else:
                target_ids = ()
        if not target_ids:
            return 0
        actual_agents = set((await session.scalars(
            select(AgentState.agent_id).where(
                AgentState.run_id == event.run_id, AgentState.agent_id.in_(target_ids),
            ),
        )).all())
        if actual_agents != set(target_ids):
            raise ValueError("notice audience contains an agent outside this run")
        for agent_id in target_ids:
            memory_id = "mem-" + str(uuid5(NAMESPACE_URL, f"{event.event_id}:{agent_id}"))
            rows.append({
                "memory_id": memory_id,
                "run_id": event.run_id,
                "agent_id": agent_id,
                "source_event_id": event.event_id,
                "sim_time_ms": event.sim_time_ms,
                "content": content,
                "importance": 5,
                "topics": ["notice"],
            })

    elif event.type == EventType.MESSAGE_DELIVERED:
        from_id = event.payload.get("from_agent_id")
        to_id = event.payload.get("to_agent_id")
        message = event.payload.get("message")
        conv_id = event.payload.get("conversation_id")
        if not (isinstance(from_id, str) and isinstance(to_id, str) and isinstance(message, str) and message.strip()):
            return 0
        actual_agents = set((await session.scalars(
            select(AgentState.agent_id).where(
                AgentState.run_id == event.run_id, AgentState.agent_id.in_((from_id, to_id)),
            ),
        )).all())
        from_name = profiles.get(from_id, {}).get("name", from_id)
        to_name = profiles.get(to_id, {}).get("name", to_id)
        conv_topic = [conv_id] if isinstance(conv_id, str) and conv_id else []
        for agent_id, other_id, text in (
            (from_id, to_id, f"我对{to_name}说：{message.strip()}"),
            (to_id, from_id, f"{from_name}对我说：{message.strip()}"),
        ):
            if agent_id not in actual_agents:
                continue
            memory_id = "mem-" + str(uuid5(NAMESPACE_URL, f"{event.event_id}:{agent_id}"))
            rows.append({
                "memory_id": memory_id,
                "run_id": event.run_id,
                "agent_id": agent_id,
                "source_event_id": event.event_id,
                "sim_time_ms": event.sim_time_ms,
                "content": text,
                "importance": 7,
                "topics": ["dialogue", other_id, *conv_topic],
            })

    elif event.type == EventType.AGENT_OBSERVED:
        agent_id = event.payload.get("agent_id")
        arena_id = event.payload.get("arena_id")
        notes = event.payload.get("observed_notes") or ()
        if not isinstance(agent_id, str) or not agent_id or not notes:
            return 0
        exists_agent = await session.get(AgentState, (event.run_id, agent_id))
        if exists_agent is None:
            return 0
        topics = ["observation"] + ([arena_id] if isinstance(arena_id, str) and arena_id else [])
        for idx, note_text in enumerate(notes):
            if not isinstance(note_text, str) or not note_text.strip():
                continue
            memory_id = "mem-" + str(uuid5(NAMESPACE_URL, f"{event.event_id}:{agent_id}:note:{idx}"))
            rows.append({
                "memory_id": memory_id,
                "run_id": event.run_id,
                "agent_id": agent_id,
                "source_event_id": event.event_id,
                "sim_time_ms": event.sim_time_ms,
                "content": f"在当前区域看到环境便签：{note_text.strip()}",
                "importance": 4,
                "topics": topics,
            })

    if not rows:
        return 0
    inserted = (await session.scalars(
        insert(Memory).values(rows).on_conflict_do_nothing(
            index_elements=[Memory.memory_id],
        ).returning(Memory.memory_id)
    )).all()
    await session.flush()
    return len(inserted)


class PostgresObservationStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def record(self, event: DomainEvent, agent_ids: tuple[str, ...]) -> bool:
        async with self.sessions.begin() as session:
            record = await session.get(EventRecord, event.event_id)
            if record is None:
                if await session.get(Run, event.run_id) is None:
                    logger.info(
                        "Skipping observation for deleted run_id=%s event_id=%s",
                        event.run_id,
                        event.event_id,
                    )
                    return False
                raise ValueError("observation must match a committed authoritative event")
            if DomainEvent.model_validate(record, from_attributes=True) != event:
                raise ValueError("observation must match a committed authoritative event")
            claimed = await session.scalar(
                insert(ConsumerReceipt).values(
                    consumer_name="cognition", event_id=event.event_id, run_id=event.run_id,
                ).on_conflict_do_nothing(
                    index_elements=["consumer_name", "event_id"],
                ).returning(ConsumerReceipt.event_id)
            )
            if claimed is None:
                return False
            run = await session.get(Run, event.run_id)
            if run is None:
                raise ValueError("observation references unknown run")
            await ensure_event_memories(
                session,
                run,
                event,
                notice_agent_ids=agent_ids if event.type == EventType.NOTICE_PUBLISHED else None,
            )
            return True
