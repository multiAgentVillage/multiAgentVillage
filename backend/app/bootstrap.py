"""Composition root: concrete infrastructure is assembled behind application ports."""
import asyncio
from dataclasses import dataclass
import logging
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from app.config import Settings

logger = logging.getLogger(__name__)


@dataclass
class Resources:
    settings: Settings
    engine: AsyncEngine
    redis: Redis

    @property
    def sessions(self) -> async_sessionmaker:
        return async_sessionmaker(self.engine, expire_on_commit=False)

    async def readiness(self) -> dict[str, str]:
        async def postgres_check() -> str:
            try:
                async with asyncio.timeout(self.settings.health_timeout_seconds):
                    async with self.engine.connect() as connection:
                        await connection.execute(text("SELECT 1"))
                return "ok"
            except Exception:
                logger.warning("postgres readiness check failed")
                return "unavailable"

        async def redis_check() -> str:
            try:
                async with asyncio.timeout(self.settings.health_timeout_seconds):
                    await self.redis.ping()
                return "ok"
            except Exception:
                logger.warning("redis readiness check failed")
                return "unavailable"

        postgres_status, redis_status = await asyncio.gather(postgres_check(), redis_check())
        return {"postgres": postgres_status, "redis": redis_status}

    async def close(self) -> None:
        try:
            await self.redis.aclose()
        finally:
            await self.engine.dispose()


def build_resources(settings: Settings) -> Resources:
    engine = create_async_engine(settings.sqlalchemy_url, pool_pre_ping=True)
    redis = Redis.from_url(
        settings.redis_url.get_secret_value(), decode_responses=True,
        socket_connect_timeout=settings.health_timeout_seconds,
        socket_timeout=settings.health_timeout_seconds,
    )
    return Resources(settings=settings, engine=engine, redis=redis)


def build_facade(resources: Resources):
    from app.application.simulation_facade import SimulationFacade
    from app.infrastructure.postgres.repositories import PostgresCommandInbox, PostgresReadService
    return SimulationFacade(
        PostgresCommandInbox(resources.sessions), PostgresReadService(resources.sessions), None,
    )


def build_queries(resources: Resources):
    from app.infrastructure.postgres.workbench import PostgresWorkbenchQueries
    return PostgresWorkbenchQueries(resources.sessions)


def build_processor(resources: Resources):
    from app.application.command_processor import CommandProcessor
    from app.infrastructure.postgres.repositories import PostgresUnitOfWork, PublishNoticeCodec
    return CommandProcessor(lambda: PostgresUnitOfWork(resources.sessions), PublishNoticeCodec())


def build_decision_reads(resources: Resources):
    from app.application.decision_read import DecisionReadService
    from app.infrastructure.postgres.decision_read import PostgresDecisionReadQueries
    return DecisionReadService(PostgresDecisionReadQueries(resources.sessions))


@dataclass
class RuleServices:
    decisions: Any
    store: Any
    wake: Any
    reads: Any
    runner: Any  # None until A's context reader and transactional writer are wired


def build_rule_services(
    resources: Resources, *, context_reader: Any = None, writer_factory: Any = None,
) -> RuleServices:
    """B's W2 rule-loop services.

    context_reader/writer_factory are A's contract section 7 entries
    (RuleContextReader, PostgresTransactionalCommandWriter). Until A delivers
    them the decision job loop idles with a degraded log; wake, receipts and
    reads keep working because they only need B-owned storage plus A-owned
    world tables read access.
    """
    from app.application.decision_jobs import DecisionJobRunner
    from app.application.decision_service import DecisionService
    from app.application.wake import DecisionWakeService
    from app.domain.strategies import RuleDecisionStrategy
    from app.infrastructure.postgres.rule_jobs import PostgresDecisionJobStore, PostgresWakeStore

    rule = RuleDecisionStrategy()
    decisions = DecisionService(rule, rule)
    store = PostgresDecisionJobStore(resources.sessions)
    wake = DecisionWakeService(PostgresWakeStore(resources.sessions), store)
    reads = build_decision_reads(resources)
    runner = None
    if context_reader is not None and writer_factory is not None:
        runner = DecisionJobRunner(
            store, context_reader, decisions, writer_factory, resources.sessions,
            lease_seconds=resources.settings.decision_job_lease_seconds,
            max_attempts=resources.settings.decision_job_max_attempts,
        )
    return RuleServices(decisions=decisions, store=store, wake=wake, reads=reads, runner=runner)


def build_cognition_loops(
    resources: Resources, *, context_reader: Any = None, writer_factory: Any = None,
):
    """Contract section 7: unified cognition-process assembly for bootstrap."""
    from app.workers.base import repeat
    from app.workers.consumers import run_cognition

    services = build_rule_services(
        resources, context_reader=context_reader, writer_factory=writer_factory,
    )

    async def decision_job_loop(resources: Resources, stop: asyncio.Event) -> None:
        if services.runner is None:
            logger.warning(
                "decision job loop degraded: A 的 RuleContextReader/PostgresTransactionalCommandWriter "
                "尚未装配（契约第7节），任务只能持久化领取，暂不执行"
            )
            await stop.wait()
            return
        await repeat(
            "DecisionJobs", stop, resources.settings.worker_poll_interval_seconds,
            services.runner.process_once,
        )

    async def wake_loop(resources: Resources, stop: asyncio.Event) -> None:
        await repeat(
            "DecisionWake", stop, resources.settings.decision_wake_interval_ms / 1000.0,
            services.wake.create_due,
        )

    return (run_cognition, decision_job_loop, wake_loop)
