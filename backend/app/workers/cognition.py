"""Cognition entry point: durable observation and concurrent LLM/rule decision worker pool."""
import asyncio

from app.cognition.decision_service import DecisionService
from app.cognition.rule_jobs import RuleJobWorker
from app.platform.runtime import Resources
from app.cognition.llm_strategy import LLMDecisionStrategy
from app.cognition.memory import MemoryRetriever
from app.cognition.budget import PostgresBudgetCoordinator
from app.cognition.rule_context_store import PostgresMemoryStore, PostgresRuleContextReader
from app.cognition.rule_jobs_store import PostgresRuleJobStore
from app.cognition.model_provider import (
    OpenAICompatibleEmbeddingAdapter, OpenAICompatibleProviderAdapter,
)
from app.platform.base import Loop, run_process
from app.platform.consumers import cognition_consumer
from app.simulation.repositories import PostgresTransactionalCommandWriter


def build_cognition_loops(resources: Resources) -> tuple[Loop, ...]:
    settings = resources.settings
    sessions = resources.sessions
    command_writer_factory = lambda s: PostgresTransactionalCommandWriter(s)
    memory_store = PostgresMemoryStore(sessions)
    budget = PostgresBudgetCoordinator(sessions)

    llm_adapter: OpenAICompatibleProviderAdapter | None = None
    preferred_strategy: LLMDecisionStrategy | None = None
    if settings.llm_enabled:
        llm_adapter = OpenAICompatibleProviderAdapter(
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
    job_store = PostgresRuleJobStore(
        sessions,
        lease_seconds=settings.decision_job_lease_seconds,
        budget=budget,
        command_writer_factory=command_writer_factory,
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
            if llm_adapter is not None:
                await llm_adapter.aclose()
            if embedding_adapter is not None:
                await embedding_adapter.aclose()

    return cognition_consumer(command_writer_factory), run_jobs


async def run_cognition_process(resources: Resources, stop: asyncio.Event) -> None:
    async with asyncio.TaskGroup() as group:
        for loop in build_cognition_loops(resources):
            group.create_task(loop(resources, stop))


async def main() -> None:
    await run_process("cognition", (run_cognition_process,))


if __name__ == "__main__":
    asyncio.run(main())
