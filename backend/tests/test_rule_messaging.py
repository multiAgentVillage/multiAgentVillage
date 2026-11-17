"""Cognition-group delivery order, unhandled-event safety and hub defaults."""
import json

from redis.exceptions import ResponseError

from app.domain.events import DomainEvent, EventType
from app.infrastructure.redis.transport import EventHub, RedisStreamTransport


def event(
    kind: EventType, *, seq: int, event_id: str, run_id: str = "run-1",
    payload: dict | None = None,
) -> DomainEvent:
    return DomainEvent.model_validate({
        "event_id": event_id, "run_id": run_id, "seq": seq, "type": kind.value,
        "schema_version": 1, "sim_time_ms": 0, "occurred_at": "2026-11-17T00:00:00Z",
        "correlation_id": "cmd-1", "causation_id": "cmd-1", "payload": payload if payload is not None else {},
    })


class FakeRedis:
    def __init__(self):
        self.messages = []
        self.groups = {}

    async def xadd(self, stream, fields):
        item = (f"{len(self.messages) + 1}-0", fields)
        self.messages.append(item)
        return item[0]

    async def xgroup_create(self, stream, group, **kwargs):
        if group in self.groups:
            raise ResponseError("BUSYGROUP")
        self.groups[group] = {"offset": 0, "pending": {}}

    async def xautoclaim(self, stream, group, consumer, **kwargs):
        return ["0-0", list(self.groups[group]["pending"].values()), []]

    async def xreadgroup(self, group, consumer, streams, **kwargs):
        state = self.groups[group]
        messages = self.messages[state["offset"]:]
        state["offset"] = len(self.messages)
        state["pending"].update(dict((item[0], item) for item in messages))
        return [(next(iter(streams)), messages)] if messages else []

    async def xack(self, stream, group, message_id):
        return self.groups[group]["pending"].pop(message_id, None) is not None


class RecordingObserver:
    def __init__(self, observer_id, fail=False):
        self.observer_id = observer_id
        self.events = []
        self.fail = fail

    async def on_event(self, event):
        if self.fail:
            self.fail = False
            raise ConnectionError("temporary failure")
        self.events.append(event)


async def test_messages_apply_in_seq_order_even_if_published_out_of_order():
    redis = FakeRedis()
    transport = RedisStreamTransport(redis)
    observer = RecordingObserver("recording")
    hub = EventHub()
    hub.subscribe(EventType.AGENT_ARRIVED, observer)
    await transport.publish(event(EventType.AGENT_ARRIVED, seq=2, event_id="evt-2"))
    await transport.publish(event(EventType.AGENT_ARRIVED, seq=1, event_id="evt-1"))
    assert await transport.consume_once("cognition", "cog-1", hub) == 2
    assert [item.event_id for item in observer.events] == ["evt-1", "evt-2"]


async def test_failure_stops_batch_so_later_events_are_not_acked():
    redis = FakeRedis()
    transport = RedisStreamTransport(redis)
    observer = RecordingObserver("recording", fail=True)
    hub = EventHub()
    hub.subscribe(EventType.AGENT_ARRIVED, observer)
    await transport.publish(event(EventType.AGENT_ARRIVED, seq=1, event_id="evt-1"))
    await transport.publish(event(EventType.AGENT_ARRIVED, seq=2, event_id="evt-2"))
    assert await transport.consume_once("cognition", "cog-1", hub) == 0
    assert len(redis.groups["cognition"]["pending"]) == 2
    # A replacement consumer reclaims both and applies them in order.
    replacement = RecordingObserver("replacement")
    fresh_hub = EventHub()
    fresh_hub.subscribe(EventType.AGENT_ARRIVED, replacement)
    assert await transport.consume_once("cognition", "cog-2", fresh_hub) == 2
    assert [item.event_id for item in replacement.events] == ["evt-1", "evt-2"]


async def test_unhandled_event_type_stays_pending_instead_of_silent_ack():
    redis = FakeRedis()
    transport = RedisStreamTransport(redis)
    hub = EventHub()  # no observers at all
    await transport.publish(event(EventType.DECISION_RECORDED, seq=1, event_id="evt-1"))
    assert await transport.consume_once("cognition", "cog-1", hub) == 0
    assert len(redis.groups["cognition"]["pending"]) == 1


async def test_default_observer_covers_unhandled_types_and_acks():
    redis = FakeRedis()
    transport = RedisStreamTransport(redis)
    hub = EventHub()
    default = RecordingObserver("cognition-skip")
    hub.set_default(default)
    await transport.publish(event(EventType.DECISION_RECORDED, seq=1, event_id="evt-1"))
    assert await transport.consume_once("cognition", "cog-1", hub) == 1
    assert [item.event_id for item in default.events] == ["evt-1"]
    assert not redis.groups["cognition"]["pending"]


async def test_notify_returns_invoked_observer_ids():
    hub = EventHub()
    specific = RecordingObserver("specific")
    hub.subscribe(EventType.AGENT_ARRIVED, specific)
    hub.set_default(RecordingObserver("default"))
    assert await hub.notify(event(EventType.AGENT_ARRIVED, seq=1, event_id="e1")) == ("specific",)
    assert await hub.notify(event(EventType.DECISION_RECORDED, seq=2, event_id="e2")) == ("default",)
    empty = EventHub()
    assert await empty.notify(event(EventType.DECISION_RECORDED, seq=3, event_id="e3")) == ()


async def test_publish_keeps_wire_json():
    redis = FakeRedis()
    transport = RedisStreamTransport(redis)
    published = event(EventType.RUN_STARTED, seq=1, event_id="evt-1", payload={})
    await transport.publish(published)
    assert json.loads(redis.messages[0][1]["event"])["event_id"] == "evt-1"
