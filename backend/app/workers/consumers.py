"""Independent group loops and PostgreSQL reconciliation after stream loss."""
import asyncio
import socket
from uuid import uuid4

from app.bootstrap import Resources
from app.cognition.observers import CognitionObserver, RuleDecisionObserver
from app.domain.events import EventType
from app.infrastructure.postgres.observations import PostgresObservationStore
from app.infrastructure.postgres.rule_jobs import PostgresRuleJobStore, RULE_EVENTS
from app.infrastructure.realtime import ConnectionManager, RealtimeObserver
from app.infrastructure.redis.transport import EventHub, RedisStreamTransport, reconcile_once
from app.workers.base import repeat


async def run_group(resources: Resources, stop: asyncio.Event, group: str, hub: EventHub) -> None:
    transport = RedisStreamTransport(
        resources.redis, stream_name=resources.settings.event_stream,
        retry_idle_ms=resources.settings.consumer_retry_idle_ms,
    )
    consumer = f"{group}-{socket.gethostname()}-{uuid4().hex[:8]}"
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(repeat(
            f"{group} stream", stop, 0.1,
            lambda: transport.consume_once(group, consumer, hub),
        ))
        for observer_id in hub.observer_ids():
            tasks.create_task(repeat(
                f"{observer_id} reconciliation", stop, resources.settings.consumer_reconcile_interval_seconds,
                lambda observer_id=observer_id: reconcile_once(resources.sessions, observer_id, hub),
            ))


async def run_display(resources: Resources, connections: ConnectionManager, stop: asyncio.Event) -> None:
    hub = EventHub()
    observer = RealtimeObserver(resources.sessions, connections)
    for kind in EventType:
        hub.subscribe(kind, observer)
    await run_group(resources, stop, "display", hub)


async def run_cognition(resources: Resources, stop: asyncio.Event) -> None:
    hub = EventHub()
    hub.subscribe(EventType.NOTICE_PUBLISHED, CognitionObserver(PostgresObservationStore(resources.sessions)))
    observer = RuleDecisionObserver(PostgresRuleJobStore(resources.sessions))
    for kind in RULE_EVENTS:
        hub.subscribe(kind, observer)
    await run_group(resources, stop, "cognition", hub)
