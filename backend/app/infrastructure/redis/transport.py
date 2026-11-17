"""Redis Streams transport and the process-local GoF Observer subject.

Delivery is at-least-once: consumers ACK only after their database effects
commit. Batches are processed in event seq order (which preserves per-run
order), processing stops at the first failure so later messages stay pending
and are reclaimed, and event types with no observer are never silently ACKed.
A separate PostgreSQL compensation loop repairs lost stream history per
consumer name.
"""
import logging

from redis.asyncio import Redis
from redis.exceptions import ResponseError
from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cognition.observers import EventObserver
from app.domain.events import DomainEvent, EventType
from app.infrastructure.postgres.models import ConsumerReceipt, EventRecord

logger = logging.getLogger(__name__)


class EventHub:
    """Each process registers its own observers; Redis handles group broadcast."""

    def __init__(self) -> None:
        self._subscriptions: dict[EventType, dict[str, EventObserver]] = {}
        self._default: EventObserver | None = None

    def subscribe(self, kind: EventType, observer: EventObserver) -> None:
        self._subscriptions.setdefault(kind, {})[observer.observer_id] = observer

    def unsubscribe(self, kind: EventType, observer_id: str) -> None:
        self._subscriptions.get(kind, {}).pop(observer_id, None)

    def set_default(self, observer: EventObserver) -> None:
        """Observer invoked for event types with no dedicated subscription.

        Used for receipt-only coverage so a group never drops or re-delivers
        events it will never act on.
        """
        self._default = observer

    async def notify(self, event: DomainEvent) -> tuple[str, ...]:
        """Invoke handlers; returns the invoked observer ids (empty = unhandled)."""
        observers = self._subscriptions.get(event.type)
        if observers:
            ids = tuple(observers.keys())
            for observer in tuple(observers.values()):
                await observer.on_event(event)
            return ids
        if self._default is not None:
            await self._default.on_event(event)
            return (self._default.observer_id,)
        return ()


class RedisStreamTransport:
    def __init__(
        self, redis: Redis, stream_name: str = "campus:events", retry_idle_ms: int = 1000,
    ) -> None:
        self.redis = redis
        self.stream_name = stream_name
        self.retry_idle_ms = retry_idle_ms
        self._claim_cursors: dict[tuple[str, str], str] = {}

    async def publish(self, event: DomainEvent) -> None:
        # Redis IDs are transport offsets, never domain seq values.
        await self.redis.xadd(self.stream_name, {"event": event.model_dump_json()})

    async def _ensure_group(self, group: str) -> None:
        try:
            await self.redis.xgroup_create(self.stream_name, group, id="0-0", mkstream=True)
        except ResponseError as error:
            if "BUSYGROUP" not in str(error):
                raise

    async def consume_once(self, group: str, consumer: str, hub: EventHub) -> int:
        """Reclaim idle pending messages, then read new ones; ACK after effects.

        Messages are applied in event seq order. Any failure stops the batch:
        the failed message and everything after it stay pending so per-run
        effect order is never skipped. Unhandled event types stay pending.
        """
        await self._ensure_group(group)
        key = (group, consumer)
        result = await self.redis.xautoclaim(
            self.stream_name, group, consumer, min_idle_time=self.retry_idle_ms,
            start_id=self._claim_cursors.get(key, "0-0"), count=50,
        )
        self._claim_cursors[key] = result[0]
        messages = result[1]
        if not messages:
            streams = await self.redis.xreadgroup(
                group, consumer, {self.stream_name: ">"}, count=50, block=100,
            )
            messages = [message for _, batch in streams for message in batch]
        acknowledged = 0
        try:
            ordered = sorted(
                ((message_id, fields) for message_id, fields in messages),
                key=lambda pair: DomainEvent.model_validate_json(pair[1]["event"]).seq,
            )
        except Exception:
            # A malformed payload is a poison message: keep it pending and
            # report instead of ACKing away a possibly meaningful event.
            logger.exception("unparsable event payload stays pending group=%s", group)
            return acknowledged
        for message_id, fields in ordered:
            try:
                event = DomainEvent.model_validate_json(fields["event"])
                handled = await hub.notify(event)
                if not handled:
                    # Never ACK an event no observer consumed: it would be
                    # lost. It stays pending until a handler is registered.
                    logger.warning(
                        "unhandled event stays pending group=%s type=%s event=%s",
                        group, event.type.value, event.event_id,
                    )
                    continue
                await self.redis.xack(self.stream_name, group, message_id)
                acknowledged += 1
            except Exception:
                # A handler/DB failure, or a crash after commit before XACK,
                # leaves a recoverable pending delivery. Stopping here keeps
                # later same-run events from being applied out of order.
                logger.exception("event delivery remains pending group=%s message=%s", group, message_id)
                break
        return acknowledged


async def reconcile_once(
    sessions: async_sessionmaker[AsyncSession], consumer_name: str, hub: EventHub,
    limit: int = 100, event_types: tuple[str, ...] | None = None,
) -> int:
    """Repair missing observations even when Redis lost published data.

    Run separately from stream reads: Redis failure must not block PG recovery.
    event_types limits the scan to the events this consumer will ever act on;
    None selects every event lacking the consumer's receipt.
    """
    statement = select(EventRecord).where(
        ~exists(select(ConsumerReceipt.event_id).where(
            ConsumerReceipt.consumer_name == consumer_name,
            ConsumerReceipt.event_id == EventRecord.event_id,
        )),
    )
    if event_types:
        statement = statement.where(EventRecord.type.in_(event_types))
    async with sessions() as session:
        records = (await session.scalars(statement.order_by(
            EventRecord.run_id, EventRecord.seq,
        ).limit(limit))).all()
        events = [DomainEvent.model_validate(record, from_attributes=True) for record in records]
    handled = 0
    for event in events:
        try:
            if await hub.notify(event):
                handled += 1
        except Exception:
            logger.exception(
                "event reconciliation failed consumer=%s event=%s", consumer_name, event.event_id,
            )
    return handled
