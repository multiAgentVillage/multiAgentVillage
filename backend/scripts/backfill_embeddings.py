"""Backfill embedding vectors for existing memories (offline, idempotent).

Usage (from backend/, with EMBEDDING_* configured in .env):
    .venv/Scripts/python.exe scripts/backfill_embeddings.py [--batch N]

Only rows whose ``embedding`` is NULL are processed, so re-running is a no-op.
Vectors are stored in the v3 ``memories.embedding`` JSONB column via the same
``PostgresMemoryStore.save_embeddings`` interface used by the online path.
"""
import argparse
import asyncio
import logging
import sys

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import Settings
from app.cognition.model_gateway import EmbeddingRequest, EmbeddingUnavailable
from app.cognition.model_provider import OpenAICompatibleEmbeddingAdapter
from app.cognition.rule_context_store import PostgresMemoryStore
from app.kernel.models import Memory

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")


async def backfill(settings: Settings, batch_size: int) -> int:
    adapter = OpenAICompatibleEmbeddingAdapter(
        base_url=settings.embedding_base_url,
        api_key=settings.embedding_api_key.get_secret_value(),
        model=settings.embedding_model,
        timeout_seconds=settings.embedding_timeout_seconds,
    )
    engine = create_async_engine(settings.sqlalchemy_url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    total = 0
    try:
        while True:
            async with sessions() as session:
                rows = (await session.scalars(
                    select(Memory).where(Memory.embedding.is_(None)).limit(batch_size)
                )).all()
            if not rows:
                break
            contents = [row.content for row in rows if isinstance(row.content, str) and row.content.strip()]
            if not contents:
                # Defensive: mark empty-content rows as non-backfillable by skipping them.
                break
            try:
                response = await adapter.embed(
                    EmbeddingRequest(texts=tuple(contents), model=settings.embedding_model)
                )
            except EmbeddingUnavailable as error:
                logger.warning("embedding batch failed code=%s; aborting", error.error_code)
                break
            vectors = response.vectors
            if len(vectors) != len(rows):
                logger.warning("batch count mismatch expected=%s got=%s; aborting", len(rows), len(vectors))
                break
            # Reuse the v3 memory write interface (`PostgresMemoryStore.save_embeddings`)
            # used by the online lazy-embedding path; it is keyed by (run_id, agent_id).
            store = PostgresMemoryStore(sessions)
            grouped: dict[tuple[str, str], list[tuple[str, list[float], str]]] = {}
            for row, vec in zip(rows, vectors):
                grouped.setdefault((row.run_id, row.agent_id), []).append(
                    (row.memory_id, list(vec), settings.embedding_model)
                )
            for (run_id, agent_id), updates in grouped.items():
                await store.save_embeddings(run_id, agent_id, updates)
            total += len(rows)
            logger.info("backfilled %s memories so far", total)
    finally:
        await adapter.aclose()
        await engine.dispose()
    return total


async def main() -> None:
    settings = Settings()
    if not settings.embedding_enabled:
        print("EMBEDDING_ENABLED is false; set it true and configure EMBEDDING_BASE_URL / EMBEDDING_MODEL", file=sys.stderr)
        sys.exit(1)
    if not settings.embedding_base_url.strip() or not settings.embedding_model.strip():
        print("EMBEDDING_BASE_URL and EMBEDDING_MODEL are required", file=sys.stderr)
        sys.exit(1)

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", type=int, default=64, help="rows per embedding request (default 64)")
    args = parser.parse_args()

    count = await backfill(settings, args.batch)
    print(f"done: backfilled {count} memories")


if __name__ == "__main__":
    asyncio.run(main())
