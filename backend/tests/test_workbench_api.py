"""Exercise the public transport contract separately from transaction tests."""
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio

from app.api.main import create_app
from app.experiments.api import experiments
from app.simulation.api import runs
from app.realtime.workbench_api import facade, queries
from app.experiments.service import CreateExperimentResult, ExperimentService, ExperimentView
from app.simulation.runs import CreateRunResult, CreationRunSummary, RunCreationService
from app.realtime.queries import EventPage, RunList, RunSummary, RunView
from app.simulation.commands import CommandReceipt
from app.experiments.configuration import validate_config
from app.simulation.events import DomainEvent
from app.simulation.repositories import RequestConflict, RunNotFound


class Queries:
    async def list_runs(
        self,
        *,
        status=None,
        simulation_mode=None,
        map_id=None,
        q=None,
        limit=50,
        offset=0,
    ):
        item = RunSummary(
            run_id="run-1",
            experiment_id="experiment-1",
            name="演示",
            status="RUNNING",
            sim_time_ms=0,
            last_seq=2,
        )
        return RunList(items=(item,), total=1)

    async def state(self, run_id):
        if run_id == "missing":
            raise RunNotFound(run_id)
        return RunView(**(await self.list_runs()).items[0].model_dump(), locations=(), agents=())

    async def events(self, run_id, after_seq, limit):
        items = tuple(DomainEvent(
            event_id=f"evt-{seq}", run_id=run_id, seq=seq, type="NoticePublished",
            sim_time_ms=0, occurred_at="2026-11-05T00:00:00Z",
            correlation_id="cmd-1", causation_id="cmd-1",
            payload={"content": "活动通知", "recipient_agent_ids": ["chen-yu"]},
        ) for seq in range(after_seq + 1, min(3, after_seq + limit + 1)))
        return EventPage(items=items, next_seq=items[-1].seq if items else after_seq,
                         has_more=bool(items and items[-1].seq < 2))


class Facade:
    async def submit(self, envelope, *, correlation_id=None):
        if envelope.request_id == "conflict":
            raise RequestConflict()
        if envelope.request_id == "trace-test":
            assert correlation_id == "root-1"
        return CommandReceipt(command_id=envelope.command_id, status="accepted")


class Experiments:
    async def create(self, experiment_id, name, config):
        normalized = validate_config(config | {"name": name})
        experiment = ExperimentView(experiment_id=experiment_id, name=name, config=normalized,
                                    updated_at="2026-11-19T00:00:00Z")
        return CreateExperimentResult(created=experiment_id != "retry", experiment=experiment)


class Runs:
    async def create(self, run_id, experiment_id):
        run = CreationRunSummary(run_id=run_id, experiment_id=experiment_id, name="测试",
                                 status="DRAFT", sim_time_ms=0, last_seq=0)
        return CreateRunResult(created=run_id != "retry", run=run)


@pytest_asyncio.fixture
async def client():
    app = create_app(start_consumers=False)
    app.dependency_overrides[queries] = lambda: Queries()
    app.dependency_overrides[facade] = lambda: Facade()
    app.dependency_overrides[experiments] = lambda: ExperimentService(Experiments())
    app.dependency_overrides[runs] = lambda: RunCreationService(Runs())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def test_submission_returns_accepted_without_claiming_effective(client):
    response = await client.post("/runs/run-1/commands", json={
        "request_id": uuid4().hex, "type": "PublishNotice",
        "payload": {"content": "活动通知", "recipient_agent_ids": []},
    })
    assert response.status_code == 202
    assert response.json()["status"] == "accepted"
    assert response.json()["result_event_ids"] == []
    assert response.json()["command_id"].startswith("cmd-")


async def test_request_conflict_has_explicit_http_feedback(client):
    response = await client.post("/runs/run-1/commands", json={
        "request_id": "conflict", "type": "PublishNotice", "payload": {"content": "changed"},
    })
    assert response.status_code == 409
    assert "不同内容" in response.json()["detail"]


async def test_incremental_page_uses_wire_envelope_and_client_cursor(client):
    first = await client.get("/runs/run-1/events?after_seq=0&limit=1")
    assert first.status_code == 200
    assert first.json()["next_seq"] == 1 and first.json()["has_more"]
    event = first.json()["items"][0]
    assert event["type"] == "NoticePublished" and isinstance(event["payload"], dict)
    assert event["causation_id"] == "cmd-1"
    second = (await client.get("/runs/run-1/events?after_seq=1&limit=1")).json()
    assert [item["seq"] for item in second["items"]] == [2]
    empty = (await client.get("/runs/run-1/events?after_seq=2")).json()
    assert empty == {"items": [], "next_seq": 2, "has_more": False}


@pytest.mark.parametrize("suffix", ["after_seq=-1", "limit=0", "limit=201"])
async def test_incremental_parameters_are_bounded(client, suffix):
    assert (await client.get(f"/runs/run-1/events?{suffix}")).status_code == 422


async def test_missing_run_is_404(client):
    assert (await client.get("/runs/missing/state")).status_code == 404


async def test_unknown_command_is_validation_error(client):
    response = await client.post("/runs/run-1/commands", json={
        "request_id": "req-1", "type": "ExecuteAnything", "payload": {},
    })
    assert response.status_code == 422


async def test_run_list_and_state_are_serializable(client):
    assert (await client.get("/runs")).json()["items"][0]["run_id"] == "run-1"
    assert (await client.get("/runs/run-1/state")).json()["status"] == "RUNNING"


async def test_template_and_actual_application_result_types_at_transport_boundary(client):
    template = await client.get("/templates/campus-w2")
    assert template.status_code == 200
    body = template.json()
    assert body["template_id"] == "campus-w2"
    assert len(body["config"]["locations"]) == 5
    assert len(body["config"]["agents"]) == 8
    for record_id, expected in (("exp-1", 201), ("retry", 200)):
        experiment = await client.post("/experiments", json={
            "experiment_id": record_id, "name": "新实验", "config": body["config"],
        })
        assert experiment.status_code == expected
        saved = experiment.json()
        assert saved["experiment_id"] == record_id
        assert saved["name"] == saved["config"]["name"] == "新实验"
        assert set(saved) == {"experiment_id", "name", "config", "updated_at"}
    for record_id, expected in (("run-1", 201), ("retry", 200)):
        reply = await client.post("/runs", json={"run_id": record_id, "experiment_id": "exp-1"})
        assert reply.status_code == expected
        assert reply.json() == {
            "run_id": record_id,
            "experiment_id": "exp-1",
            "name": "测试",
            "status": "DRAFT",
            "sim_time_ms": 0,
            "last_seq": 0,
            "schema_version": 1,
            "map_id": None,
            "simulation_mode": "rule",
            "agent_count": 0,
            "model_requests_used": 0,
            "max_model_requests": 0,
            "created_at": None,
            "updated_at": None,
        }


async def test_configuration_error_preserves_schedule_field_path(client):
    config = (await client.get("/templates/campus-w2")).json()["config"]
    config["agents"][0]["schedule"][0]["target_location_id"] = "unknown"
    response = await client.post("/experiments", json={
        "experiment_id": "bad", "name": "测试", "config": config,
    })
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == [
        "body", "config", "agents", 0, "schedule", 0, "target_location_id",
    ]


@pytest.mark.parametrize(("kind", "payload"), [
    ("ProposeAction", {}), ("CompleteAction", {}), ("StartRun", {"extra": 1}),
    ("PublishNotice", {"content": "活动通知", "role": "forged"}),
])
async def test_runtime_internal_commands_and_unrecognized_payload_fields_are_rejected(client, kind, payload):
    response = await client.post("/runs/run-1/commands", json={
        "request_id": "invalid", "type": kind, "schema_version": 1, "payload": payload,
    })
    assert response.status_code == 422


async def test_control_submission_propagates_optional_correlation_id(client):
    response = await client.post("/runs/run-1/commands", headers={"X-Correlation-ID": "root-1"}, json={
        "request_id": "trace-test", "type": "StartRun", "schema_version": 1, "payload": {},
    })
    assert response.status_code == 202
