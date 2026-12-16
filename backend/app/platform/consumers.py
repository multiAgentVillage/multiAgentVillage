"""Independent group loops and PostgreSQL reconciliation after stream loss. 规范位置：app.platform.consumers。"""
import asyncio
import socket
from uuid import uuid4

from app.platform.runtime import Resources
from app.simulation.events import EventType
from app.realtime.realtime import ConnectionManager, RealtimeObserver
from app.platform.transport import EventHub, RedisStreamTransport, reconcile_once
from app.platform.base import Loop, repeat


async def run_group(resources: Resources, stop: asyncio.Event, group: str, hub: EventHub) -> None:
    transport = RedisStreamTransport(
        resources.redis, stream_name=resources.settings.event_stream,
        retry_idle_ms=resources.settings.consumer_retry_idle_ms,
    )
    consumer = f"{group}-{socket.gethostname()}-{uuid4().hex[:8]}"
    batch_size = resources.settings.stream_consume_batch_size
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(repeat(
            f"{group} stream", stop, 0.1,
            lambda: transport.consume_once(group, consumer, hub, count=batch_size),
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


def cognition_consumer(command_writer_factory) -> Loop:
    """Build the cognition consumer loop; the command writer is injected by the shell."""
    from app.cognition.consumer import build_cognition_observers

    async def run(resources: Resources, stop: asyncio.Event) -> None:
        hub = EventHub()
        for kinds, observer in build_cognition_observers(
            resources.sessions,
            lease_seconds=resources.settings.decision_job_lease_seconds,
            command_writer_factory=command_writer_factory,
        ):
            for kind in kinds:
                hub.subscribe(kind, observer)
        await run_group(resources, stop, "cognition", hub)

    return run
