"""Cognition entry point: durable observation and concurrent LLM/rule decision worker pool."""
import asyncio
from copy import copy
from app.infrastructure.providers.personal import PRESETS, PersonalGateway

from app.application.decision_service import DecisionService
from app.application.rule_jobs import RuleJobWorker
from app.bootstrap import Resources
from app.cognition.llm_strategy import LLMDecisionStrategy
from app.cognition.memory import MemoryRetriever
from app.infrastructure.postgres.budget import PostgresBudgetCoordinator
from app.infrastructure.postgres.rule_context import PostgresMemoryStore, PostgresRuleContextReader
from app.infrastructure.postgres.rule_jobs import PostgresRuleJobStore
from app.infrastructure.redis.diagnostics import OutputSamples
from app.infrastructure.providers.model import (
    OpenAICompatibleEmbeddingAdapter, OpenAICompatibleProviderAdapter,
)
from app.workers.base import Loop, run_process
from app.workers.consumers import run_cognition


def build_cognition_loops(resources: Resources, *, adapter: OpenAICompatibleProviderAdapter | None = None) -> tuple[Loop, ...]:
    settings = resources.settings
    sessions = resources.sessions
    memory_store = PostgresMemoryStore(sessions)
    budget = PostgresBudgetCoordinator(sessions, samples=OutputSamples(resources.redis))

    llm_adapter: OpenAICompatibleProviderAdapter | None = None
    preferred_strategy: LLMDecisionStrategy | None = None
    if settings.llm_enabled:
        llm_adapter = adapter or OpenAICompatibleProviderAdapter(
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key.get_secret_value(),
            model=settings.llm_model,
            timeout_seconds=settings.llm_timeout_seconds,
            provider_name=settings.llm_provider,
        )
        preferred_strategy = LLMDecisionStrategy(gateway=llm_adapter)

    embedding_adapter: OpenAICompatibleEmbeddingAdapter | None = None
    if settings.embedding_enabled:
        embedding_adapter = OpenAICompatibleEmbeddingAdapter(
            base_url=settings.embedding_base_url,
            api_key=settings.embedding_api_key.get_secret_value(),
            model=settings.embedding_model,
            timeout_seconds=settings.embedding_timeout_seconds,
        )

    retriever = MemoryRetriever(
        embedding_gateway=embedding_adapter,
        embedding_enabled=settings.embedding_enabled,
        embedding_model=settings.embedding_model,
        batch_max_texts=settings.embedding_batch_max_texts,
        save_embeddings=memory_store.save_embeddings,
    )
    reader = PostgresRuleContextReader(
        sessions,
        llm_enabled=settings.llm_enabled,
        personal_enabled=settings.byok_enabled,
        memory_retriever=retriever,
    )
    decisions = DecisionService(
        preferred=preferred_strategy,
        budget=budget,
        importance_writer=memory_store,
        max_retries=settings.llm_max_retries,
        provider_name=settings.llm_provider,
        model_name=settings.llm_model,
        llm_max_concurrency=settings.llm_max_concurrency,
    )
    personal_gateway = PersonalGateway(settings) if settings.byok_enabled else None
    if personal_gateway:
        for preset, (_, model) in PRESETS.items():
            # Share the original semaphore, budget coordinator and importance writer.
            scoped = copy(decisions)
            scoped.personal = {}
            scoped.provider_name = preset
            scoped.model_name = model
            scoped.preferred = LLMDecisionStrategy(gateway=personal_gateway)
            decisions.personal[preset] = scoped
    job_store = PostgresRuleJobStore(
        sessions,
        lease_seconds=settings.decision_job_lease_seconds,
        budget=budget,
    )
    worker = RuleJobWorker(
        job_store,
        reader,
        decisions,
        max_concurrency=settings.effective_worker_concurrency,
        reclaim_orphans=budget.reclaim_orphans,
    )

    async def run_jobs(_: Resources, stop: asyncio.Event) -> None:
        try:
            await worker.run(stop, poll_interval_seconds=settings.worker_poll_interval_seconds)
        finally:
            if personal_gateway:
                await personal_gateway.client.aclose()
            if llm_adapter is not None:
                await llm_adapter.aclose()
            if embedding_adapter is not None:
                await embedding_adapter.aclose()

    return run_cognition, run_jobs


async def run_cognition_process(resources: Resources, stop: asyncio.Event) -> None:
    async with asyncio.TaskGroup() as group:
        for loop in build_cognition_loops(resources):
            group.create_task(loop(resources, stop))


async def main() -> None:
    await run_process("cognition", (run_cognition_process,))


if __name__ == "__main__":
    asyncio.run(main())
