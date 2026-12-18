"""Requeue a failed technical rule job when its run and actor are still eligible."""
import argparse
import asyncio

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings
from app.cognition.rule_jobs_store import PostgresRuleJobStore
from app.simulation.repositories import PostgresTransactionalCommandWriter


async def retry(job_id: str) -> bool:
    engine = create_async_engine(Settings().sqlalchemy_url)
    try:
        store = PostgresRuleJobStore(
            async_sessionmaker(engine, expire_on_commit=False),
            command_writer_factory=lambda s: PostgresTransactionalCommandWriter(s),
        )
        try:
            return await store.retry_failed(job_id)
        except IntegrityError as error:
            if "uq_decision_jobs_unfinished_agent" not in str(error.orig):
                raise
            return False
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--job-id", required=True)
    args = parser.parse_args()
    if not asyncio.run(retry(args.job_id)):
        parser.exit(1, "任务当前不符合重试条件\n")
    print(f"{args.job_id}: pending")


if __name__ == "__main__":
    main()
