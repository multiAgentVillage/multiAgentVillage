"""Event perception: determine which agents observe authoritative events."""
from app.domain.events import DomainEvent, EventType

EXPERIENCE_EVENTS = (EventType.AGENT_ARRIVED, EventType.ACTION_COMPLETED, EventType.ACTION_INTERRUPTED)
MEMORY_EVENTS = (
    *EXPERIENCE_EVENTS, EventType.ACTION_STARTED, EventType.DECISION_RECORDED,
    EventType.RUN_STARTED,
    EventType.NOTICE_PUBLISHED,
    EventType.MESSAGE_DELIVERED,
    EventType.AGENT_OBSERVED, EventType.OBJECT_OBSERVED, EventType.OBJECT_MOVED,
)


class PerceptionService:
    def visible_agents(self, event: DomainEvent) -> tuple[str, ...]:
        if speech := event.payload.get("public_speech"):
            return tuple(speech["recipient_agent_ids"])
        if event.type == EventType.NOTICE_PUBLISHED:
            if "perceived_agent_ids" in event.payload:
                return tuple(event.payload["perceived_agent_ids"])
            audience = event.payload.get("recipient_agent_ids")
            if not isinstance(audience, tuple) or not audience:
                raise ValueError("NoticePublished must freeze its non-empty audience")
            if any(not isinstance(agent_id, str) or not agent_id for agent_id in audience):
                raise ValueError("notice audience must contain agent identifiers")
            return tuple(dict.fromkeys(audience))
        if event.type == EventType.MESSAGE_DELIVERED:
            participants = [
                event.payload.get("from_agent_id"),
                event.payload.get("to_agent_id"),
                *(event.payload.get("overheard_agent_ids") or ()),
            ]
            valid = [aid for aid in participants if isinstance(aid, str) and aid]
            return tuple(dict.fromkeys(valid))
        if (event.type in (EventType.AGENT_OBSERVED, EventType.OBJECT_OBSERVED, EventType.OBJECT_MOVED)
                or (event.type in EXPERIENCE_EVENTS and event.payload.get("experience"))):
            agent_id = event.payload.get("agent_id")
            if isinstance(agent_id, str) and agent_id:
                return (agent_id,)
            return ()
        return ()
