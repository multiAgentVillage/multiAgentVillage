"""pgvector semantic memory pre-filter integration tests (real PostgreSQL only).

Opt in with RUN_POSTGRES_TESTS=1 against a migrated, independent database whose
name contains 'test'. Covers the pgvector column round-trip, cosine-distance
ordering of the semantic pre-filter, and embedding-model filtering.
"""
import os
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import Settings
from app.experiments.configuration import default_config
from app.kernel.models import (
    AgentState, Base, EventRecord, Experiment, LocationState, Memory, Run,
)
from app.cognition.rule_context_store import PostgresRuleContextReader

if os.getenv("RUN_POSTGRES_TESTS") != "1":
    pytest.skip("requires RUN_POSTGRES_TESTS=1 and an independent migrated test DB", allow_module_level=True)

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def vector_sandbox():
    url = Settings().sqlalchemy_url
    if not url.database or "test" not in url.database.lower():
        pytest.fail("vector tests require an independent test database containing 'test'")
    engine = create_async_engine(url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    suffix = uuid4().hex
    experiment_id, run_id = f"vec-exp-{suffix}", f"vec-run-{suffix}"
    agent_id = "chen-yu"
    config = default_config()
    event_ids = tuple(f"vec-event-{suffix}-{i}" for i in range(3))
    try:
        async with sessions() as session, session.begin():
            session.add(Experiment(experiment_id=experiment_id, name="向量记忆测试", config=config))
            await session.flush()
            session.add(Run(run_id=run_id, experiment_id=experiment_id, status="RUNNING",
                            config_snapshot=config, last_seq=3, sim_time_ms=5000))
            await session.flush()
            session.add_all([LocationState(run_id=run_id, location_id=item["location_id"], name=item["name"],
                                           state={"position": item["position"]}) for item in config["locations"]])
            await session.flush()
            session.add(AgentState(run_id=run_id, agent_id=agent_id, location_id="library",
                                   plan={"completed_schedule_ids": []}))
            session.add_all([EventRecord(event_id=eid, run_id=run_id, seq=i + 1, type="NoticePublished",
                                         sim_time_ms=1000, schema_version=1, occurred_at=datetime.now(timezone.utc),
                                         correlation_id="root", causation_id="notice-command",
                                         payload={"content": "test"})
                             for i, eid in enumerate(event_ids)])
            await session.flush()
            session.add_all([
                Memory(memory_id=f"{suffix}-food", run_id=run_id, agent_id=agent_id, source_event_id=event_ids[0],
                       sim_time_ms=1000, content="食堂新出了麻辣烫", importance=5, topics=["food"],
                       embedding_vector=[1.0, 0.0, 0.0], embedding_model="vec-test"),
                Memory(memory_id=f"{suffix}-library", run_id=run_id, agent_id=agent_id, source_event_id=event_ids[1],
                       sim_time_ms=2000, content="图书馆闭馆时间调整", importance=5, topics=["library"],
                       embedding_vector=[0.0, 1.0, 0.0], embedding_model="vec-test"),
                Memory(memory_id=f"{suffix}-sports", run_id=run_id, agent_id=agent_id, source_event_id=event_ids[2],
                       sim_time_ms=3000, content="操场翻新完成", importance=5, topics=["sports"],
                       embedding_vector=[0.0, 0.0, 1.0], embedding_model="vec-test"),
                Memory(memory_id=f"{suffix}-stale", run_id=run_id, agent_id=agent_id, source_event_id=event_ids[2],
                       sim_time_ms=3000, content="旧模型残留向量", importance=5, topics=["stale"],
                       embedding_vector=[1.0, 0.0, 0.0], embedding_model="old-model"),
            ])
        yield SimpleNamespace(sessions=sessions, run_id=run_id, agent_id=agent_id, suffix=suffix)
    finally:
        async with sessions() as session, session.begin():
            for table in reversed(Base.metadata.sorted_tables):
                if "run_id" in table.c:
                    await session.execute(delete(table).where(table.c.run_id == run_id))
                elif "experiment_id" in table.c:
                    await session.execute(delete(table).where(table.c.experiment_id == experiment_id))
        await engine.dispose()


async def test_semantic_prefilter_orders_by_cosine_distance_and_filters_model(vector_sandbox):
    reader = PostgresRuleContextReader(vector_sandbox.sessions)
    semantic = await reader._semantic_memories(
        run_id=vector_sandbox.run_id,
        agent_id=vector_sandbox.agent_id,
        sim_time_ms=5000,
        last_seq=3,
        query_vec=(1.0, 0.0, 0.0),
        active_model="vec-test",
    )
    suffix = vector_sandbox.suffix
    # query [1,0,0] is closest to the food vector; the stale old-model row is excluded.
    assert [m.memory_id for m in semantic] == [
        f"{suffix}-food",
        f"{suffix}-library",
        f"{suffix}-sports",
    ]
