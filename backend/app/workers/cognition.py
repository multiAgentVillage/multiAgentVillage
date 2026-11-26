"""Cognition entry point: durable observation and a separate rule job loop."""
import asyncio

from app.application.decision_service import DecisionService
from app.application.rule_jobs import RuleJobWorker
from app.bootstrap import Resources
from app.infrastructure.postgres.factories import build_rule_context_reader
from app.infrastructure.postgres.rule_jobs import PostgresRuleJobStore
from app.workers.base import Loop, repeat, run_process
from app.workers.consumers import run_cognition


def build_cognition_loops(resources: Resources) -> tuple[Loop, ...]:
    worker = RuleJobWorker(
        PostgresRuleJobStore(resources.sessions), build_rule_context_reader(resources), DecisionService(),
    )

    async def run_jobs(_: Resources, stop: asyncio.Event) -> None:
        await repeat("rule jobs", stop, 0.25, worker.process_once)

    return run_cognition, run_jobs


async def run_cognition_process(resources: Resources, stop: asyncio.Event) -> None:
    async with asyncio.TaskGroup() as group:
        for loop in build_cognition_loops(resources):
            group.create_task(loop(resources, stop))


async def main() -> None:
    await run_process("cognition", (run_cognition_process,))


if __name__ == "__main__":
    asyncio.run(main())
