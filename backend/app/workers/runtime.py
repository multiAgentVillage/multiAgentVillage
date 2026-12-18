"""Runtime entry point: owns Scheduler/CommandProcessor and OutboxDispatcher loops."""
import asyncio

from app.simulation.scheduler import Scheduler
from app.platform.runtime import Resources
from app.bootstrap import build_processor
from app.simulation.scheduler_store import PostgresSchedulerSource
from app.platform.base import run_process
from app.platform.outbox import run as outbox_loop


async def scheduler_loop(resources: Resources, stop: asyncio.Event) -> None:
    scheduler = Scheduler(
        PostgresSchedulerSource(resources.sessions),
        build_processor(resources),
        command_batch_size=resources.settings.scheduler_command_batch_size,
    )
    await scheduler.run(stop)


async def main() -> None:
    await run_process("runtime", (scheduler_loop, outbox_loop))


if __name__ == "__main__":
    asyncio.run(main())
