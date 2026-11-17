"""Independent group loops and PostgreSQL reconciliation after stream loss."""
import asyncio
import socket
from uuid import uuid4

from app.bootstrap import Resources
from app.cognition.observers import CognitionObserver, RuleObserver
from app.domain.events import EventType
from app.infrastructure.postgres.observations import PostgresObservationStore
from app.infrastructure.postgres.rule_jobs import (
    PostgresReceiptOnlyObserver, PostgresRuleObservationStore,
)
from app.infrastructure.realtime import ConnectionManager, RealtimeObserver
from app.infrastructure.redis.transport import EventHub, RedisStreamTransport, reconcile_once
from app.workers.base import repeat


async def run_group(
    resources: Resources, stop: asyncio.Event, group: str, hub: EventHub,
    *, reconciles: tuple[tuple[str, EventHub, tuple[str, ...] | None], ...] = (),
) -> None:
    transport = RedisStreamTransport(
        resources.redis, stream_name=resources.settings.event_stream,
        retry_idle_ms=resources.settings.consumer_retry_idle_ms,
    )
    consumer = f"{group}-{socket.gethostname()}-{uuid4().hex[:8]}"
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(repeat(
            f"{group} stream", stop, resources.settings.worker_poll_interval_seconds,
            lambda: transport.consume_once(group, consumer, hub),
        ))
        for consumer_name, reconcile_hub, event_types in reconciles:
            tasks.create_task(repeat(
                f"{group} reconciliation {consumer_name}", stop,
                resources.settings.consumer_reconcile_interval_seconds,
                lambda cn=consumer_name, rh=reconcile_hub, et=event_types: reconcile_once(
                    resources.sessions, cn, rh, event_types=et,
                ),
            ))


async def run_display(resources: Resources, connections: ConnectionManager, stop: asyncio.Event) -> None:
    hub = EventHub()
    observer = RealtimeObserver(resources.sessions, connections)
    for kind in EventType:  # every world event refreshes the workbench
        hub.subscribe(kind, observer)
    await run_group(resources, stop, "display", hub, reconciles=(("display", hub, None),))


async def run_cognition(resources: Resources, stop: asyncio.Event) -> None:
    memory = CognitionObserver(PostgresObservationStore(resources.sessions))
    rule = RuleObserver(PostgresRuleObservationStore(resources.sessions))
    skip = PostgresReceiptOnlyObserver(resources.sessions, "cognition")

    stream_hub = EventHub()
    stream_hub.subscribe(EventType.NOTICE_PUBLISHED, memory)
    for kind in RuleObserver.RULE_EVENT_TYPES:
        stream_hub.subscribe(kind, rule)
    stream_hub.set_default(skip)

    memory_reconcile_hub = EventHub()
    memory_reconcile_hub.subscribe(EventType.NOTICE_PUBLISHED, memory)
    memory_reconcile_hub.set_default(skip)
    rule_reconcile_hub = EventHub()
    for kind in RuleObserver.RULE_EVENT_TYPES:
        rule_reconcile_hub.subscribe(kind, rule)

    await run_group(resources, stop, "cognition", stream_hub, reconciles=(
        ("cognition", memory_reconcile_hub, None),
        ("rule-decisions-v1", rule_reconcile_hub, tuple(kind.value for kind in RuleObserver.RULE_EVENT_TYPES)),
    ))
