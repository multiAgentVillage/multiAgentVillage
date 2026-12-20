"""One object reducer shared by the live world and replay. No decision side effects."""
from dataclasses import dataclass

from app.domain.events import EventType

from .models import WorldObject

OBJECT_EVENTS = (
    EventType.OBJECT_PLACED, EventType.OBJECT_MOVED,
    EventType.OBJECT_OBSERVED, EventType.OBJECT_REMOVED,
)


@dataclass(frozen=True)
class Change:
    kind: EventType
    obj: WorldObject
    agent_id: str | None = None
    action: str | None = None

    def payload(self) -> dict:
        data = self.obj.view().model_dump(mode="json")
        if self.agent_id is not None:
            data["agent_id"] = self.agent_id
        if self.action is not None:
            data["action"] = self.action
        return data


def apply_object_event(objects: dict[str, WorldObject], kind: EventType, payload: dict) -> None:
    oid = payload["object_id"]
    if kind == EventType.OBJECT_REMOVED:
        objects.pop(oid, None)
    elif kind == EventType.OBJECT_OBSERVED:
        current = objects.get(oid)
        if current and current.version == payload["version"]:
            objects[oid] = current.observe(payload["agent_id"])
    elif kind in (EventType.OBJECT_PLACED, EventType.OBJECT_MOVED):
        objects[oid] = WorldObject.model_validate({
            key: value for key, value in payload.items() if key not in ("agent_id", "action")
        })
    else:
        raise ValueError("not a world object event")
