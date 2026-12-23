"""No database, Redis or real credentials. Exercise the actual gateway routes."""

import asyncio
from types import SimpleNamespace as NS

import httpx
import pytest
from fastapi import FastAPI

from app.api.model_session import Vault, router, IDLE
from app.config import Settings
from app.domain.configuration import (
    ConfigurationError,
    default_v3_config,
    normalize_config,
    validate_config,
)
from app.infrastructure.providers.personal import PersonalGateway
from app.ports.model_gateway import ModelRequest, ModelUnavailable

ORIGIN = "http://127.0.0.1:5173"
HEADERS = {"origin": ORIGIN, "x-campus-action": "model"}
TOKEN = "internal-testing-only-" * 3


class FakeDB:
    def __init__(self):
        self.calls = {}
        self.runs = {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def get(self, _, rid):
        return self.runs.get(rid)

    async def execute(self, stmt):
        key = next(x for x in stmt.compile().params.values() if x in self.calls)
        return NS(first=lambda: self.calls[key])


def test_personal_snapshot_not_template():
    cfg = default_v3_config("tsinghua17_hybrid")
    assert "model_access" not in cfg
    cfg["model_access"] = dict(preset="openai", owner="0" * 64, version="1" * 32)
    assert validate_config(cfg)["model_access"] == cfg["model_access"]
    with pytest.raises(ConfigurationError):
        normalize_config("test", cfg)
    with pytest.raises(ConfigurationError):
        validate_config(dict(cfg, simulation_mode="rule"))


def test_personal_isolation():
    asyncio.run(exercise())


async def exercise():
    settings = Settings(_env_file=None, byok_enabled=True, byok_service_token=TOKEN)
    app = FastAPI()
    app.include_router(router)
    db = FakeDB()
    app.state.resources = NS(sessions=lambda: db)
    vault = app.state.vault = Vault(settings)
    seen = []

    def provider(request):
        import json

        seen.append((request.headers["authorization"], json.loads(request.content)))
        if "quota" in seen[-1][0]:
            return httpx.Response(429, text="insufficient_quota")
        if "reflect" in seen[-1][0]:
            return httpx.Response(
                200, json={"choices": [{"message": {"content": seen[-1][0]}}]}
            )
        if "rejected" in seen[-1][0]:
            return httpx.Response(401, text="rejected-test-secret")
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    await vault.client.aclose()
    vault.client = httpx.AsyncClient(transport=httpx.MockTransport(provider))

    def client(**kw):
        return httpx.AsyncClient(
            base_url=ORIGIN, transport=httpx.ASGITransport(app=app), **kw
        )

    worker = PersonalGateway(settings)
    await worker.client.aclose()
    worker.client = client(headers={"X-Campus-Service": TOKEN})
    prompt = ModelRequest(prompt="JSON", max_output_tokens=100)
    async with (
        client(headers=HEADERS) as a,
        client(headers=HEADERS) as b,
        worker.client,
        vault.client,
    ):

        async def bind(c, rid, preset, key):
            result = await c.put("/model-session", json=dict(key=key, preset=preset))
            assert result.status_code == 200 and key not in result.text
            nonce = c.cookies.get("campus_personal").split(".")[0]
            owner = vault.sign("owner:" + nonce)
            cred = vault.credential(owner, preset, result.json()["version"])
            cfg = {"model_access": cred.metadata(owner)}
            assert key not in str(cfg) and key not in repr(cred)
            run = db.runs[rid] = NS(
                run_id=rid,
                status="RUNNING",
                config_snapshot=cfg,
                max_output_tokens_per_call=100,
            )
            from app.infrastructure.providers.personal import PRESETS

            db.calls[rid] = (NS(provider=preset, model_name=PRESETS[preset][1]), run)
            vault.bindings[rid] = (owner, cred)

        assert (
            await a.put(
                "/model-session", json={}, headers={"origin": "http://example.invalid"}
            )
        ).status_code == 403
        assert (await a.post("/_internal/generate", json={})).status_code == 403
        await bind(a, "r1", "openai", "sample-one")
        await bind(b, "r2", "qwen", "sample-two")
        await bind(a, "r3", "deepseek", "sample-three")
        assert (await b.get("/runs/r1/model-access")).status_code == 403
        assert (await b.put("/runs/r1/model-access", json={})).status_code == 403
        await asyncio.gather(*(worker.generate_reserved(prompt, r) for r in db.calls))
        requests = dict(seen)
        assert requests["Bearer sample-one"]["max_completion_tokens"] == 100
        assert requests["Bearer sample-two"]["enable_thinking"] is False
        assert requests["Bearer sample-three"]["thinking"] == {"type": "disabled"}
        with pytest.raises(ModelUnavailable):
            await worker.generate_reserved(prompt, "r3")
        assert len(seen) == 3
        await bind(b, "r4", "openai", "rejected-test-secret")
        with pytest.raises(ModelUnavailable):
            await worker.generate_reserved(prompt, "r4")
        assert not await worker.available("r4")
        assert "rejected-test-secret" not in (await b.get("/model-session")).text
        for key in ["quota-test", "reflect-test"]:
            await bind(a, key, "openai", key)
            with pytest.raises(ModelUnavailable) as error:
                await worker.generate_reserved(prompt, key)
            assert key not in str(error.value)
        assert not await worker.available("quota-test")
        assert (
            await a.put("/model-session", headers={"x-campus-action": ""}, json={})
        ).status_code == 403
        await a.delete("/model-session")
        assert not await worker.available("r1") and not await worker.available("r3")
        assert await worker.available("r2")
        vault.bindings.clear()
        vault.sessions.clear()
        assert not await worker.available("r2")
        res = await b.put("/model-session", json=dict(preset="qwen", key="replacement"))
        assert (
            await b.put(
                "/runs/r2/model-access", json={"version": res.json()["version"]}
            )
        ).status_code == 200
        next(iter(vault.sessions.values())).used -= IDLE + 1
        assert not (await b.get("/model-session")).json()["configured"]
        assert await worker.available("r2")
        settings.byok_origin = "https://public.example"
        assert (await b.get("/model-session")).status_code == 403
        settings.byok_origin = "http://public.example"
        assert (await b.get("/model-session")).status_code == 403


def test_byok_trusted_private_proxy_and_readonly_gateway_isolation():
    from pydantic import ValidationError
    from starlette.requests import Request
    from starlette.responses import Response

    # Public or wildcard CIDRs must be rejected at configuration time.
    for bad in ("0.0.0.0/0", "::/0", "8.8.8.8/32", "1.1.1.1", "not-a-cidr"):
        with pytest.raises(ValidationError):
            Settings(
                _env_file=None,
                byok_enabled=True,
                byok_service_token=TOKEN,
                byok_trusted_proxy_ips=bad,
            )

    def make_req(
        client_host: str,
        *,
        method: str = "PUT",
        host_header: str = "127.0.0.1:55173",
        origin_header: str = "http://127.0.0.1:55173",
        gateway_header: str | None = None,
    ) -> Request:
        headers = [
            (b"host", host_header.encode()),
            (b"origin", origin_header.encode()),
            (b"x-campus-action", b"model"),
            (b"sec-fetch-site", b"same-origin"),
        ]
        if gateway_header is not None:
            headers.append((b"x-campus-gateway", gateway_header.encode()))
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": "/model-session",
            "raw_path": b"/model-session",
            "query_string": b"",
            "headers": headers,
            "client": (client_host, 54321),
            "server": ("api", 8000),
        }
        return Request(scope)

    # Without trusted proxy config, Docker bridge peer IP is strictly rejected.
    strict_settings = Settings(
        _env_file=None,
        byok_enabled=True,
        byok_origin="http://127.0.0.1:55173",
        byok_service_token=TOKEN,
    )
    strict_vault = Vault(strict_settings)
    with pytest.raises(Exception) as exc:
        strict_vault.owner(make_req("172.18.0.6"), Response())
    assert getattr(exc.value, "status_code", None) == 403

    # With exact Docker bridge subnet trusted, matching Host/Origin passes.
    proxy_settings = Settings(
        _env_file=None,
        byok_enabled=True,
        byok_origin="http://127.0.0.1:55173",
        byok_trusted_proxy_ips="172.18.0.0/16",
        byok_service_token=TOKEN,
    )
    proxy_vault = Vault(proxy_settings)
    resp = Response()
    owner = proxy_vault.owner(make_req("172.18.0.6"), resp)
    assert len(owner) == 64
    assert "campus_personal=" in resp.headers.get("set-cookie", "")

    # Untrusted subnet peer is still rejected.
    with pytest.raises(Exception) as exc:
        proxy_vault.owner(make_req("172.19.0.6"), Response())
    assert getattr(exc.value, "status_code", None) == 403

    # Mismatched Host header through proxy (e.g. public IP host) is rejected.
    with pytest.raises(Exception) as exc:
        proxy_vault.owner(
            make_req("172.18.0.6", host_header="203.0.113.10:8080"), Response()
        )
    assert getattr(exc.value, "status_code", None) == 403

    # Requests tagged by the public read-only gateway are always rejected even if Host matches.
    with pytest.raises(Exception) as exc:
        proxy_vault.owner(
            make_req("172.18.0.6", method="GET", gateway_header="readonly"), Response()
        )
    assert getattr(exc.value, "status_code", None) == 403


@pytest.mark.asyncio
async def test_routing_planning_decision_speech_and_budget():
    from copy import copy
    from unittest.mock import AsyncMock
    from app.application.decision_service import DecisionService
    from app.cognition.llm_strategy import LLMDecisionStrategy
    from app.cognition.memory import MemoryRetriever
    from app.infrastructure.postgres.rule_context import PostgresRuleContextReader
    from app.ports.model_gateway import ModelResponse
    from test_stage35_planning_and_wakeup import _sample_context
    from test_stage7_host_speech import timer

    server = AsyncMock()
    personal = AsyncMock()
    ledger = AsyncMock()
    ledger.reserve.side_effect = ["plan", "decision", "speech", "rejected", None]
    service = DecisionService(LLMDecisionStrategy(server), budget=ledger, max_retries=0)
    scoped = copy(service)
    scoped.provider_name = "qwen"
    scoped.model_name = "qwen-plus"
    scoped.preferred = LLMDecisionStrategy(personal)
    service.personal["qwen"] = scoped
    personal.available.return_value = True

    def ok(text):
        return ModelResponse(text=text, input_tokens=10, output_tokens=8)

    personal.generate_reserved.side_effect = [
        ok(
            '{"schedule_items":[{"after_seconds":40,"target_location_id":"library-carrel","description":"读书","priority":"high"}]}'
        ),
        ok('{"action":"MOVE","target":"library-carrel","summary":"出发"}'),
        ok('{"message":"欢迎"}'),
        ModelUnavailable(retryable=False),
    ]
    ctx = _sample_context(schedule=(), personal_preset="qwen")
    speech = timer(personal_preset="qwen")
    assert "personal_preset" not in ctx.model_dump()
    assert (await service.decide(ctx, job_id="job")).source == "model"
    assert (await service.decide(speech, job_id="job")).message == "欢迎"
    await service.decide(speech, job_id="job")
    assert (
        await service.decide(speech, job_id="job")
    ).speech_outcome == "reservation_denied"
    personal.available.return_value = False
    assert (await service.decide(ctx, job_id="job")).source == "rule"
    service.personal.clear()
    assert (await service.decide(ctx, job_id="job")).source == "rule"
    ids = ["plan", "decision", "speech", "rejected"]
    assert [call.args[1] for call in personal.generate_reserved.await_args_list] == ids
    assert [call.args[0] for call in ledger.settle.await_args_list] == ids
    assert all(
        call.kwargs["provider"] == "qwen" for call in ledger.reserve.await_args_list
    )
    assert ledger.settle.await_args.kwargs["request_status"] == "failed"
    server.generate.assert_not_awaited()
    vectors = MemoryRetriever(
        embedding_gateway=server, embedding_enabled=True, embedding_model="paid"
    )
    reader = PostgresRuleContextReader(None, memory_retriever=vectors)
    assert reader.retriever_for(False) is vectors
    safe = reader.retriever_for(True)
    assert safe.embedding_gateway is None and not safe.embedding_enabled
    await safe.retrieve(
        run_id="r",
        agent_id="a",
        sim_time_ms=0,
        query_text="x",
        candidates=[],
        model_allowed=True,
    )
    server.embed.assert_not_awaited()


@pytest.mark.asyncio
async def test_validation_errors_do_not_echo_submitted_secrets():
    from app.api.main import create_app
    from app.api.experiments import runs, experiments

    app = create_app(Settings(_env_file=None), start_consumers=False)
    app.dependency_overrides[runs] = lambda: None
    app.dependency_overrides[experiments] = lambda: None
    async with httpx.AsyncClient(
        base_url=ORIGIN, transport=httpx.ASGITransport(app=app)
    ) as client:
        for path in ["/runs", "/experiments"]:
            response = await client.post(path, json={"key": "unexpected-secret"})
            assert (
                response.status_code == 422 and "unexpected-secret" not in response.text
            )


@pytest.mark.asyncio
async def test_secure_create_commands_rebind_after_process_restart(monkeypatch):
    from app.api.main import create_app
    from app.api.experiments import runs
    from app.application.runs import CreationRunSummary, CreateRunResult
    from app.domain.commands import CommandReceipt
    from unittest.mock import AsyncMock

    origin = "https://test.invalid"
    settings = Settings(
        _env_file=None, byok_enabled=True, byok_origin=origin, byok_service_token=TOKEN
    )
    api = create_app(settings, start_consumers=False)
    db = FakeDB()
    api.state.resources = NS(sessions=lambda: db)
    api.state.vault = Vault(settings)

    async def create(run_id, experiment_id, access):
        db.runs[run_id] = NS(
            run_id=run_id, status="READY", config_snapshot={"model_access": access}
        )
        return CreateRunResult(
            created=True,
            run=CreationRunSummary(
                run_id=run_id,
                experiment_id=experiment_id,
                name="Example",
                status="DRAFT",
                sim_time_ms=0,
                last_seq=0,
                schema_version=3,
                simulation_mode="hybrid",
            ),
        )

    api.dependency_overrides[runs] = lambda: NS(create=create)
    submit = AsyncMock(return_value=CommandReceipt(command_id="id", status="accepted"))
    monkeypatch.setattr(
        "app.bootstrap.build_facade", lambda resources: NS(submit=submit)
    )

    def browser():
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api),
            base_url=origin,
            headers={"origin": origin, "x-campus-action": "model"},
        )

    async with browser() as a, browser() as b:
        result = await a.put(
            "/model-session", json={"preset": "openai", "key": "first-test-secret"}
        )
        assert all(
            k in result.headers["set-cookie"].lower()
            for k in ("httponly", "secure", "samesite=strict", "__host-")
        )
        intent = {
            "run_id": "test-run",
            "experiment_id": "test-exp",
            "personal": {"preset": "openai", "version": result.json()["version"]},
        }
        assert (await b.post("/runs", json=intent)).status_code == 403
        created = await a.post("/runs", json=intent)
        assert created.status_code == 201 and "owner" not in created.text
        assert "first-test-secret" not in str(db.runs)
        path = "/runs/test-run/commands"
        command = {
            "type": "StartRun",
            "request_id": "id",
            "schema_version": 1,
            "payload": {},
        }
        assert (await b.post(path, json=command)).status_code == 403
        assert (
            await a.post(
                path, json=command, headers={"origin": "https://wrong.invalid"}
            )
        ).status_code == 403
        await api.state.vault.client.aclose()
        api.state.vault = Vault(settings)
        assert (await a.post(path, json=command)).status_code == 409
        submit.assert_not_awaited()
        replacement = await a.put(
            "/model-session", json={"preset": "openai", "key": "second-test-secret"}
        )
        assert (await a.post("/runs", json=intent)).status_code == 409
        result = await a.put(
            "/runs/test-run/model-access",
            json={"version": replacement.json()["version"]},
        )
        assert result.json()["configured"]
        assert (await a.post(path, json=command)).status_code == 202
        submit.assert_awaited_once()
        await a.delete("/model-session")
        command["type"] = "ResumeRun"
        assert (await a.post(path, json=command)).status_code == 409
        submit.assert_awaited_once()
        await api.state.vault.client.aclose()


def _isolated_api(ready, stop):
    """Process boundary test. No real backend resources and no outbound HTTP transport."""
    import socket
    import uvicorn
    from app.api.model_session import Credential

    async def run():
        settings = Settings(_env_file=None, byok_enabled=True, byok_service_token=TOKEN)
        app = FastAPI()
        app.include_router(router)
        db = FakeDB()
        app.state.resources = NS(sessions=lambda: db)
        vault = app.state.vault = Vault(settings)
        await vault.client.aclose()
        cred = Credential("openai", "process-only-fake")
        run = db.runs["demo"] = NS(
            run_id="demo",
            config_snapshot={"model_access": cred.metadata("owner")},
            max_output_tokens_per_call=100,
        )
        vault.bindings["demo"] = ("owner", cred)
        db.calls["reserved"] = (NS(provider="openai", model_name="gpt-5.4-mini"), run)

        def mock(request):
            assert request.headers["authorization"] == "Bearer process-only-fake"
            assert b"process-only-fake" not in request.content
            return httpx.Response(
                200, json={"choices": [{"message": {"content": "verified"}}]}
            )

        vault.client = httpx.AsyncClient(transport=httpx.MockTransport(mock))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            server = uvicorn.Server(
                uvicorn.Config(app, log_level="error", access_log=False)
            )
            serving = asyncio.create_task(server.serve(sockets=[sock]))
            while not server.started and not serving.done():
                await asyncio.sleep(0.01)
            if serving.done():
                await serving
                return
            ready.send(sock.getsockname()[1])
            while not stop.is_set():
                await asyncio.sleep(0.02)
            server.should_exit = True
            await serving
        await vault.client.aclose()

    asyncio.run(run())


@pytest.mark.asyncio
async def test_worker_to_separate_api_process():
    import multiprocessing

    ctx = multiprocessing.get_context("spawn")
    read, write = ctx.Pipe(duplex=False)
    stop = ctx.Event()
    api = ctx.Process(target=_isolated_api, args=(write, stop), daemon=True)
    api.start()
    try:
        assert read.poll(20), "test API not ready"
        settings = Settings(
            _env_file=None,
            byok_enabled=True,
            byok_service_token=TOKEN,
            byok_internal_url=f"http://127.0.0.1:{read.recv()}",
        )
        worker = PersonalGateway(settings)
        async with worker.client:
            assert await worker.available("demo")
            request = ModelRequest(prompt="json", max_output_tokens=100)
            results = await asyncio.gather(
                *(worker.generate_reserved(request, "reserved") for _ in range(2)),
                return_exceptions=True,
            )
            assert sum(isinstance(r, ModelUnavailable) for r in results) == 1
            assert sum(getattr(r, "text", "") == "verified" for r in results) == 1
            assert "process-only-fake" not in repr(results)
    finally:
        stop.set()
        api.join(5)
        if api.is_alive():
            api.terminate()
            api.join()
        write.close()
        read.close()
    assert api.exitcode == 0
