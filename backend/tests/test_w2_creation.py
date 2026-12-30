"""Real PostgreSQL creation, snapshot isolation and concurrent idempotency checks."""
import asyncio
from copy import deepcopy
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import Settings
from app.domain.configuration import ConfigurationError, default_config
from app.infrastructure.postgres.experiments import build_experiment_service
from app.infrastructure.postgres.models import Activity, AgentProfile, AgentState, Base, Experiment, LocationState, Run
from app.infrastructure.postgres.repositories import RequestConflict
from app.infrastructure.postgres.runs import build_run_creation_service

if os.getenv("RUN_POSTGRES_TESTS") != "1":
    pytest.skip("requires RUN_POSTGRES_TESTS=1 and an independent test DB", allow_module_level=True)

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def sandbox():
    url = Settings().sqlalchemy_url
    if not url.database or "test" not in url.database.lower():
        pytest.fail("creation tests require an independent test database")
    engine = create_async_engine(url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    prefix = f"w2-create-{uuid4().hex}"
    try:
        yield SimpleNamespace(sessions=sessions, prefix=prefix,
                              experiments=build_experiment_service(sessions), runs=build_run_creation_service(sessions))
    finally:
        async with sessions() as session, session.begin():
            for table in reversed(Base.metadata.sorted_tables):
                if "run_id" in table.c:
                    await session.execute(delete(table).where(table.c.run_id.like(prefix + "%")))
                elif "experiment_id" in table.c:
                    await session.execute(delete(table).where(table.c.experiment_id.like(prefix + "%")))
        await engine.dispose()


async def test_web_budget_checked_against_locked_template_and_existing_run(sandbox):
    from app.application.runs import RequestLimitExceeded
    from app.domain.configuration import default_v3_config
    config = default_v3_config(preset="tsinghua17_hybrid")
    experiment_id = sandbox.prefix + "-budget"
    run_id = sandbox.prefix + "-limited"
    await sandbox.experiments.create(experiment_id, config["name"], config)
    ceiling = config["budget"]["max_model_requests"]
    with pytest.raises(RequestLimitExceeded):
        await sandbox.runs.create(run_id, experiment_id, request_limit=ceiling - 1)
    async with sandbox.sessions() as db:
        assert await db.get(Run, run_id) is None
    result = await sandbox.runs.create(run_id, experiment_id, request_limit=ceiling)
    assert result.run.max_model_requests == ceiling
    with pytest.raises(RequestLimitExceeded):
        await sandbox.runs.create(run_id, experiment_id, request_limit=0)


async def test_parallel_creation_reuses_ids_and_rejects_different_intent(sandbox):
    exp_id = sandbox.prefix + "-exp"
    results = await asyncio.gather(*[
        sandbox.experiments.create(exp_id, "实验", default_config()) for _ in range(10)
    ])
    assert sum(item.created for item in results) == 1
    assert len({tuple(agent["agent_id"] for agent in item.experiment.config["agents"]) for item in results}) == 1
    assert all(agent["agent_id"].startswith("agent-") for agent in results[0].experiment.config["agents"])
    with pytest.raises(RequestConflict):
        await sandbox.experiments.create(exp_id, "不同实验", default_config())
    other = await sandbox.experiments.create(sandbox.prefix + "-other", "其他实验", default_config())
    assert {agent["agent_id"] for agent in other.experiment.config["agents"]}.isdisjoint(
        agent["agent_id"] for agent in results[0].experiment.config["agents"])
    run_id = sandbox.prefix + "-run"
    runs = await asyncio.gather(*[sandbox.runs.create(run_id, exp_id) for _ in range(10)])
    assert sum(item.created for item in runs) == 1
    assert all(item.run.status == "DRAFT" and item.run.last_seq == item.run.sim_time_ms == 0 for item in runs)
    with pytest.raises(RequestConflict):
        await sandbox.runs.create(run_id, other.experiment.experiment_id)
    async with sandbox.sessions() as session:
        for model, expected in [(AgentState, 8), (LocationState, 5), (Activity, 1)]:
            assert await session.scalar(select(func.count()).select_from(model).where(model.run_id == run_id)) == expected


async def test_edit_keeps_creation_metadata_and_existing_run_snapshot(sandbox):
    exp_id = sandbox.prefix + "-exp"
    created = await sandbox.experiments.create(exp_id, "原始名称", default_config())
    before = created.experiment.config.to_dict()
    await sandbox.runs.create(sandbox.prefix + "-old", exp_id)
    changed = deepcopy(before)
    changed["agents"][0]["biography"] = "更新简介"
    changed["agents"][0]["schedule"][0]["at_sim_time_ms"] = 20000
    updated = await sandbox.experiments.replace(exp_id, "新名称", changed)
    assert updated.config["name"] == "新名称"
    await sandbox.runs.create(sandbox.prefix + "-new", exp_id)
    retry = await sandbox.experiments.create(exp_id, "原始名称", default_config())
    assert not retry.created and retry.experiment.name == "新名称"
    async with sandbox.sessions() as session:
        old_run = await session.get(Run, sandbox.prefix + "-old")
        new_run = await session.get(Run, sandbox.prefix + "-new")
        assert old_run.config_snapshot == before
        assert new_run.config_snapshot["name"] == "新名称"
        assert new_run.config_snapshot["agents"][0]["schedule"][0]["at_sim_time_ms"] == 20000
        assert (await session.get(Experiment, exp_id)).creation_intent_hash is not None
    changed["agents"][0]["agent_id"] = "forged"
    with pytest.raises(ConfigurationError):
        await sandbox.experiments.replace(exp_id, "不能保存", changed)


async def test_legacy_experiment_is_read_only_and_invalid_config_saves_nothing(sandbox):
    exp_id = sandbox.prefix + "-legacy"
    async with sandbox.sessions() as session, session.begin():
        session.add(Experiment(experiment_id=exp_id, name="旧实验", config={"schema_version": 1}))
    assert (await sandbox.experiments.get(exp_id)).name == "旧实验"
    with pytest.raises(ConfigurationError):
        await sandbox.runs.create(sandbox.prefix + "-run", exp_id)
    with pytest.raises(ConfigurationError):
        await sandbox.experiments.replace(exp_id, "新名称", default_config())
    invalid = default_config()
    invalid["agents"][0]["initial_location_id"] = "missing"
    with pytest.raises(ConfigurationError):
        await sandbox.experiments.create(sandbox.prefix + "-invalid", "无效", invalid)
    async with sandbox.sessions() as session:
        assert await session.get(Experiment, sandbox.prefix + "-invalid") is None
        assert await session.get(Run, sandbox.prefix + "-run") is None


async def test_failure_after_agent_flush_rolls_back_the_entire_run_creation(sandbox, monkeypatch):
    exp_id, run_id = sandbox.prefix + "-exp", sandbox.prefix + "-run"
    await sandbox.experiments.create(exp_id, "原子初始化", default_config())
    original_flush = AsyncSession.flush

    async def failing_flush(self, objects=None):
        has_agents = any(isinstance(item, AgentState) for item in self.new)
        await original_flush(self, objects)
        if has_agents:
            raise ConnectionError("injected after initial agents insert")

    monkeypatch.setattr(AsyncSession, "flush", failing_flush)
    with pytest.raises(ConnectionError, match="injected"):
        await sandbox.runs.create(run_id, exp_id)
    monkeypatch.setattr(AsyncSession, "flush", original_flush)
    async with sandbox.sessions() as session:
        assert await session.get(Run, run_id) is None
        for model in (AgentState, LocationState, Activity):
            assert await session.scalar(select(func.count()).select_from(model).where(model.run_id == run_id)) == 0
    assert (await sandbox.runs.create(run_id, exp_id)).created


async def test_schedule_id_tampering_is_rejected_without_partial_save(sandbox):
    exp_id = sandbox.prefix + "-exp"
    created = await sandbox.experiments.create(exp_id, "原始名称", default_config())
    original = created.experiment.config.to_dict()
    tampered = deepcopy(original)
    tampered["agents"][0]["biography"] = "不得部分保存此简介"
    tampered["agents"][0]["schedule"][0]["schedule_id"] = "client-replaced-id"
    with pytest.raises(ConfigurationError):
        await sandbox.experiments.replace(exp_id, "不得部分保存此名称", tampered)
    async with sandbox.sessions() as session:
        record = await session.get(Experiment, exp_id)
        assert record.name == "原始名称" and record.config == original
        profile = await session.get(AgentProfile, original["agents"][0]["agent_id"])
        assert profile.biography == original["agents"][0]["biography"]
        assert profile.schedule == original["agents"][0]["schedule"]
    edited = deepcopy(original)
    edited["agents"][0]["schedule"][0].update(at_sim_time_ms=12345, target_location_id="library")
    edited["agents"][1]["schedule"] = [{"at_sim_time_ms": 1000, "target_location_id": "dormitory"}]
    updated = await sandbox.experiments.replace(exp_id, "已更新", edited)
    assert updated.config["agents"][0]["schedule"][0]["schedule_id"] == original["agents"][0]["schedule"][0]["schedule_id"]
    new_id = updated.config["agents"][1]["schedule"][0]["schedule_id"]
    assert new_id.startswith("schedule-")
    saved_again = await sandbox.experiments.replace(exp_id, "再保存", updated.config.to_dict())
    assert saved_again.config["agents"][1]["schedule"][0]["schedule_id"] == new_id
