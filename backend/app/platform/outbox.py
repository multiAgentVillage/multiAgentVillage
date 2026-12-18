"""OutboxDispatcher loop, hosted in the Runtime process. 规范位置：app.platform.outbox。"""
import asyncio

from app.platform.outbox_dispatcher import OutboxDispatcher
from app.platform.runtime import Resources
from app.platform.transport import RedisStreamTransport
from app.platform.dispatch import PostgresDispatchQueue
from app.platform.base import repeat


async def run(resources: Resources, stop: asyncio.Event) -> None:
    publisher = RedisStreamTransport(resources.redis, stream_name=resources.settings.event_stream)
    dispatcher = OutboxDispatcher(PostgresDispatchQueue(resources.sessions), publisher)
    batch_size = resources.settings.outbox_batch_size
    await repeat(
        "OutboxDispatcher",
        stop,
        resources.settings.worker_poll_interval_seconds,
        lambda: dispatcher.drain(max_events=batch_size),
    )
