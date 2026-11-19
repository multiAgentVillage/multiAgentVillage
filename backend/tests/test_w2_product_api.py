"""C transport contract tests with A service doubles; no fake database success."""
from copy import deepcopy

import httpx
import pytest
import pytest_asyncio

from app.api.configuration import experiment_service, run_creation_service
from app.api.main import create_app
from app.api.workbench import facade
from app.domain.commands import CommandReceipt
from app.application.configuration import ConfigurationInvalid
from app.infrastructure.postgres.repositories import RequestConflict
from app.infrastructure.postgres.workbench import ResourceNotFound


class Experiments:
    def __init__(self):
        self.records = {}
        self.intents = {}

    async def default_template(self):
        return {"template_id": "campus-w2", "name": "模板", "config": {"schema_version": 2}}

    async def list(self):
        return tuple({k: v for k, v in row.items() if k != "config"} for row in self.records.values())

    async def get(self, experiment_id):
        if experiment_id not in self.records:
            raise ResourceNotFound("experiment")
        return self.records[experiment_id]

    async def create(self, experiment_id, name, config):
        intent = (name, config.to_dict())
        if experiment_id in self.records:
            if self.intents[experiment_id] != intent:
                raise RequestConflict()
            return {"created": False, "experiment": self.records[experiment_id]}
        self.intents[experiment_id] = deepcopy(intent)
        row = {"experiment_id": experiment_id, "name": name, "config": {**config.to_dict(), "name": name, "agents": [{"agent_id": "normalized-agent"}]}, "updated_at": "2026-11-17T00:00:00Z"}
        self.records[experiment_id] = row
        return {"created": True, "experiment": row}

    async def replace(self, experiment_id, name, config):
        if config.get("schema_version") == 1:
            raise ConfigurationInvalid([{"loc": ["config", "schema_version"], "msg": "旧实验只读，请从campus-w2新建"}])
        row = await self.get(experiment_id)
        row.update(name=name, config=config.to_dict())
        return row


class Runs:
    def __init__(self):
        self.records = {}

    async def create(self, run_id, experiment_id):
        if run_id in self.records:
            if self.records[run_id]["experiment_id"] != experiment_id:
                raise RequestConflict()
            return {"created": False, "run": self.records[run_id]}
        row = {"run_id": run_id, "experiment_id": experiment_id, "name": "新运行", "status": "DRAFT", "sim_time_ms": 0, "last_seq": 0}
        self.records[run_id] = row
        return {"created": True, "run": row}


@pytest_asyncio.fixture
async def client():
    app = create_app(start_consumers=False)
    experiments = Experiments()
    runs = Runs()
    app.dependency_overrides[experiment_service] = lambda: experiments
    app.dependency_overrides[run_creation_service] = lambda: runs
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def test_template_and_experiment_normalization_retry_and_conflict(client):
    assert (await client.get("/templates/campus-w2")).json()["template_id"] == "campus-w2"
    body = {"experiment_id": "exp", "name": "校园", "config": {"schema_version": 2, "name": "old"}}
    first = await client.post("/experiments", json=body)
    assert first.status_code == 201
    assert "created" not in first.json()
    assert first.json()["config"]["agents"][0]["agent_id"] == "normalized-agent"
    assert first.json()["config"]["name"] == "校园"
    assert (await client.post("/experiments", json=body)).status_code == 200
    assert (await client.post("/experiments", json={**body, "name": "different"})).status_code == 409
    assert len((await client.get("/experiments")).json()["items"]) == 1
    assert (await client.get("/experiments/exp")).json() == first.json()
    assert (await client.get("/experiments/missing")).status_code == 404


async def test_replace_preserves_field_error_paths_and_old_schema_readonly(client):
    await client.post("/experiments", json={"experiment_id": "exp", "name": "校园", "config": {"schema_version": 2}})
    response = await client.put("/experiments/exp", json={"name": "new", "config": {"schema_version": 2}})
    assert response.status_code == 200 and response.json()["name"] == "new"
    invalid = await client.put("/experiments/exp", json={"name": "new", "config": {"schema_version": 1}})
    assert invalid.status_code == 422
    assert invalid.json()["detail"][0]["loc"] == ["body", "config", "schema_version"]


async def test_new_run_created_reused_and_conflict(client):
    body = {"run_id": "run-one", "experiment_id": "exp-one"}
    created = await client.post("/runs", json=body)
    assert created.status_code == 201
    assert created.json()["status"] == "DRAFT" and "created" not in created.json()
    assert (await client.post("/runs", json=body)).status_code == 200
    assert (await client.post("/runs", json={**body, "experiment_id": "other"})).status_code == 409


@pytest.mark.parametrize("path,body", [
    ("/experiments", {"experiment_id": "", "name": "x", "config": {}}),
    ("/experiments", {"experiment_id": "x", "name": "x", "config": {}, "unknown": True}),
    ("/runs", {"run_id": "x" * 129, "experiment_id": "exp"}),
    ("/runs", {"run_id": "r", "experiment_id": "exp", "status": "RUNNING"}),
])
async def test_transport_rejects_invalid_ids_and_unknown_fields(client, path, body):
    assert (await client.post(path, json=body)).status_code == 422


async def test_unassembled_services_are_explicit_503():
    app = create_app(start_consumers=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/templates/campus-w2")).status_code == 503
        response = await client.post("/runs", json={"run_id": "r", "experiment_id": "e"})
        assert response.status_code == 503 and "尚未装配" in response.json()["detail"]


async def test_optional_correlation_header_is_forwarded_without_rewriting_command():
    received = []

    class Facade:
        async def submit(self, envelope, *, correlation_id=None):
            received.append((envelope, correlation_id))
            return CommandReceipt(command_id=envelope.command_id, status="accepted")

    app = create_app(start_consumers=False)
    app.dependency_overrides[facade] = lambda: Facade()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/runs/r/commands", headers={"X-Correlation-ID": "root-trace"}, json={"request_id": "request", "type": "PauseRun", "schema_version": 1, "payload": {}})
        assert response.status_code == 202
        assert received[0][1] == "root-trace" and received[0][0].request_id == "request"
