"""Stage 3 unit tests for unified prompt parsing, personalized importance, adapters, settings, and fallback."""
import ast
import json
import logging
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from app.cognition.decision_service import DecisionService
from app.cognition.llm_strategy import LLMDecisionStrategy
from app.cognition.prompts import (
    DEFAULT_MODEL_WAIT_DURATION_MS, build_decision_prompts, parse_llm_decision,
)
from app.config import Settings
from app.simulation.decisions import (
    ActionType, ActiveConversationView, ConversationTurnView, DecisionContext,
    KnownActivityView, KnownLocation, MemoryRefView, NearbyAgentView, RuleScheduleItem,
)
from app.cognition.model_provider import (
    FakeModelGateway, OpenAICompatibleEmbeddingAdapter, OpenAICompatibleProviderAdapter,
)
from app.cognition.model_gateway import (
    EmbeddingRequest, EmbeddingUnavailable, InvalidModelOutput, ModelRequest,
    ModelResponse, ModelTimeout, ModelUnavailable,
)


def _sample_context(**overrides) -> DecisionContext:
    base = dict(
        run_id="run-1",
        agent_id="lin-xia",
        agent_name="林夏",
        biography="喜欢文学的计算机系学生",
        interests=("科幻阅读", "咖啡"),
        goals=("参加社团读书会",),
        relationships={"chen-yu": "社团搭档"},
        run_epoch=0,
        agent_plan_version=1,
        visible_facts=(),
        model_allowed=True,
        sim_time_ms=12000,
        context_event_seq=10,
        location_id="library-desk-2",
        location_name="图书馆中央书桌",
        arena_id="library-hall",
        arena_name="图书馆阅览大厅",
        tile=(31, 8),
        schedule=(RuleScheduleItem(schedule_id="lin-1", at_sim_time_ms=15000, target_location_id="activity-table"),),
        known_locations=(
            KnownLocation(location_id="library-desk-1", name="图书馆靠窗书桌", position={"x": 880, "y": 272}, is_open=True, arena_id="library-hall"),
            KnownLocation(location_id="library-desk-2", name="图书馆中央书桌", position={"x": 1008, "y": 272}, is_open=True, arena_id="library-hall"),
            KnownLocation(location_id="library-carrel", name="静谧研习隔间", position={"x": 1200, "y": 272}, is_open=True, arena_id="library-study-room"),
            KnownLocation(location_id="activity-table", name="活动室社团圆桌", position={"x": 1648, "y": 336}, is_open=True, arena_id="activity-room"),
            KnownLocation(location_id="closed-room", name="关闭教室", position={"x": 100, "y": 100}, is_open=False, arena_id="closed"),
        ),
        nearby_agents=(
            NearbyAgentView(agent_id="chen-yu", name="陈宇", status="idle", distance_tiles=4.0),
            NearbyAgentView(agent_id="passerby", name="路人甲", status="moving", distance_tiles=2.0),
        ),
        known_activities=(
            KnownActivityView(
                activity_id="reading-club", name="社团读书会",
                location_id="library-desk-2", location_name="图书馆中央书桌",
                arena_id="library-hall", starts_at_ms=0, ends_at_ms=180000,
            ),
        ),
        retrieved_memories=(
            MemoryRefView(memory_id="mem-1", sim_time_ms=0, content="我原本要去活动室参加读书会", importance=6, is_new=False),
            MemoryRefView(memory_id="mem-2", sim_time_ms=12000, content="陈宇对我说：读书会改到静谧研习隔间了", importance=7, is_new=True),
        ),
        simulation_mode="hybrid",
        agent_tier="core",
    )
    base.update(overrides)
    return DecisionContext(**base)


def test_settings_validates_lease_and_enabled_endpoints():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_timeout_seconds=30.0, llm_max_retries=1, decision_job_lease_seconds=60)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_enabled=True, llm_base_url="", llm_model="deepseek-chat")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, embedding_enabled=True, embedding_base_url="https://x", embedding_model="")

    ok = Settings(
        _env_file=None,
        llm_enabled=True,
        llm_base_url="https://api.deepseek.com/v1",
        llm_model="deepseek-chat",
        llm_timeout_seconds=20.0,
        llm_max_retries=1,
        decision_job_lease_seconds=60,
    )
    assert ok.llm_enabled and ok.decision_job_lease_seconds == 60


def test_prompt_builder_respects_token_budget_and_includes_key_sections():
    ctx = _sample_context(
        active_conversation=ActiveConversationView(
            conversation_id="conv-1", partner_agent_id="chen-yu", partner_name="陈宇",
            turn=1, max_turns=4, history=(ConversationTurnView(speaker="陈宇", message="读书会改到静谧研习隔间啦！"),),
        ),
    )
    sys_p, user_p = build_decision_prompts(ctx)
    assert "memory_importance_updates" in sys_p
    assert "[新记忆]" in user_p
    assert "conv-1" in user_p
    assert "移动中(不可直接TALK)" in user_p
    assert "closed-room" not in user_p


def test_parser_supports_all_four_actions_tolerant_metadata_and_importance_updates():
    ctx = _sample_context(
        active_conversation=ActiveConversationView(
            conversation_id="conv-abc", partner_agent_id="chen-yu", partner_name="陈宇",
            turn=3, max_turns=4,
        ),
    )

    # 1. TALK wrapped in markdown fence, missing conversation_id, overlong message, hallucinated ref, mixed importance updates
    raw_talk = """```json
    {
      "action": "TALK",
      "target": "chen-yu",
      "summary": "感谢提醒并准备前往",
      "message": "太感谢你提醒我了！我马上去静谧研习隔间找大家。" ,
      "end_conversation": false,
      "memory_refs": ["mem-2", "mem-hallucinated"],
      "emoji": "💬",
      "memory_importance_updates": [
        {"memory_id": "mem-2", "importance": 10},
        {"memory_id": "mem-1", "importance": 99},
        {"memory_id": "mem-ghost", "importance": 8},
        {"memory_id": "mem-1", "importance": true},
        {"memory_id": "mem-1", "importance": 4}
      ]
    }
    ```"""
    parsed_talk = parse_llm_decision(raw_talk, ctx)
    assert parsed_talk.proposal.action == ActionType.TALK
    assert parsed_talk.proposal.source == "model"
    assert parsed_talk.proposal.conversation_id == "conv-abc"
    assert parsed_talk.proposal.end_conversation is True  # turn 3 + 1 == max_turns 4
    assert parsed_talk.proposal.memory_refs == ("mem-2",)
    assert [(u.memory_id, u.importance) for u in parsed_talk.importance_updates] == [
        ("mem-2", 10), ("mem-1", 4),
    ]

    # 2. MOVE to open target
    parsed_move = parse_llm_decision(json.dumps({
        "action": "MOVE", "target": "library-carrel", "summary": "改道去静谧研习隔间", "emoji": "🚶",
    }), ctx)
    assert parsed_move.proposal.action == ActionType.MOVE
    assert parsed_move.proposal.target == "library-carrel"

    # 3. WAIT omitting duration_ms -> auto-filled 20000ms
    parsed_wait = parse_llm_decision(json.dumps({
        "action": "WAIT", "target": None, "activity_description": "翻阅手头笔记", "location_note": "读书会已改至静谧研习隔间",
    }), ctx)
    assert parsed_wait.proposal.action == ActionType.WAIT
    assert parsed_wait.proposal.duration_ms == DEFAULT_MODEL_WAIT_DURATION_MS
    assert parsed_wait.proposal.location_note == "读书会已改至静谧研习隔间"

    # 4. JOIN_ACTIVITY at current arena
    parsed_join = parse_llm_decision(json.dumps({
        "action": "JOIN_ACTIVITY", "target": "reading-club", "emoji": "📚", "duration_ms": 25000,
    }), ctx)
    assert parsed_join.proposal.action == ActionType.JOIN_ACTIVITY
    assert parsed_join.proposal.target == "reading-club"


@pytest.mark.parametrize("payload", [
    {"action": "FLY", "target": "library-carrel"},
    {"action": "MOVE", "target": "closed-room"},
    {"action": "MOVE", "target": "library-desk-2"},  # already stationary here
    {"action": "TALK", "target": "passerby", "message": "嗨"},  # moving peer
    {"action": "TALK", "target": "chen-yu", "message": "   "},  # blank message
    {"action": "WAIT", "target": "library-carrel"},  # WAIT must have null target
    {"action": "JOIN_ACTIVITY", "target": "nonexistent-act"},
])
def test_parser_strict_core_validation_rejects_illegal_actions(payload):
    ctx = _sample_context()
    with pytest.raises(InvalidModelOutput):
        parse_llm_decision(json.dumps(payload), ctx)


async def test_openai_compatible_provider_adapter_fallback_errors_and_no_secret_leak(caplog):
    secret = "sk-super-secret-do-not-log-12345"
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        body = json.loads(request.content.decode("utf-8"))
        assert request.headers["Authorization"] == f"Bearer {secret}"
        if calls == 1 and "response_format" in body:
            return httpx.Response(400, text="unsupported parameter: response_format")
        return httpx.Response(200, json={
            "model": "deepseek-chat",
            "system_fingerprint": "fp-1",
            "choices": [{"message": {"content": '{"action":"WAIT","target":null,"summary":"看书"}'}}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 45},
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = OpenAICompatibleProviderAdapter(
            base_url="https://api.deepseek.com/v1", api_key=secret, model="deepseek-chat", client=client,
        )
        resp = await adapter.generate(ModelRequest(prompt="hi", max_output_tokens=200))
        assert resp.input_tokens == 120 and resp.output_tokens == 45
        assert resp.model_name == "deepseek-chat"
        assert calls == 2  # retried without response_format

    # Error mapping + verify secret never appears in logs
    def fail_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow upstream")

    with caplog.at_level(logging.WARNING):
        async with httpx.AsyncClient(transport=httpx.MockTransport(fail_handler)) as client:
            adapter = OpenAICompatibleProviderAdapter(
                base_url="https://api.deepseek.com/v1", api_key=secret, model="deepseek-chat", client=client,
            )
            with pytest.raises(ModelTimeout):
                await adapter.generate(ModelRequest(prompt="hi", max_output_tokens=200))
    assert secret not in caplog.text


async def test_openai_compatible_embedding_adapter_orders_by_index_and_handles_errors():
    def ok_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "model": "text-embedding-3-small",
            "data": [
                {"index": 1, "embedding": [0.0, 1.0]},
                {"index": 0, "embedding": [1.0, 0.0]},
            ],
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as client:
        adapter = OpenAICompatibleEmbeddingAdapter(
            base_url="https://embed.example/v1", api_key="k", model="text-embedding-3-small", client=client,
        )
        resp = await adapter.embed(EmbeddingRequest(texts=("a", "b"), model="text-embedding-3-small"))
        assert resp.vectors == ((1.0, 0.0), (0.0, 1.0))

    def bad_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="unavailable")

    async with httpx.AsyncClient(transport=httpx.MockTransport(bad_handler)) as client:
        adapter = OpenAICompatibleEmbeddingAdapter(
            base_url="https://embed.example/v1", api_key="k", model="text-embedding-3-small", client=client,
        )
        with pytest.raises(EmbeddingUnavailable):
            await adapter.embed(EmbeddingRequest(texts=("a",), model="text-embedding-3-small"))


async def test_decision_service_retries_budget_exhaustion_and_importance_writeback():
    ctx = _sample_context()
    written_updates = []

    class FakeImportanceWriter:
        async def update_importances(self, run_id, agent_id, updates):
            written_updates.append((run_id, agent_id, list(updates)))
            return len(updates)

    class FakeBudget:
        def __init__(self, max_calls: int):
            self.max_calls = max_calls
            self.reserved = 0
            self.used = 0
            self.calls: list[dict] = []

        async def reserve(self, run_id, job_id, *, attempt, provider, model_name, prompt_version):
            if self.used + self.reserved >= self.max_calls:
                return None
            self.reserved += 1
            cid = f"call-{len(self.calls) + 1}"
            self.calls.append({"call_id": cid, "attempt": attempt, "status": "running", "error": None})
            return cid

        async def settle(self, call_id, run_id, *, request_status, latency_ms, input_tokens, output_tokens, error_code=None, **_):
            self.reserved -= 1
            self.used += 1
            entry = next(c for c in self.calls if c["call_id"] == call_id)
            entry["status"] = request_status
            entry["error"] = error_code
            return True

        async def mark_invalid_output(self, call_id, error_code="invalid_model_output"):
            entry = next(c for c in self.calls if c["call_id"] == call_id)
            entry["error"] = error_code

    # 1. Timeout on attempt 1, succeed on attempt 2 -> 2 separate reservations/settlements + importance writeback
    budget = FakeBudget(max_calls=2)
    gateway = FakeModelGateway([
        ModelTimeout("slow"),
        ModelResponse(
            text=json.dumps({
                "action": "MOVE", "target": "library-carrel", "summary": "改道去隔间",
                "memory_importance_updates": [{"memory_id": "mem-2", "importance": 9}],
            }),
            input_tokens=100, output_tokens=30,
        ),
    ])
    svc = DecisionService(
        preferred=LLMDecisionStrategy(gateway),
        budget=budget,
        importance_writer=FakeImportanceWriter(),
        max_retries=1,
        retry_backoff_seconds=0.0,
    )
    prop = await svc.decide(ctx, job_id="job-1")
    assert prop.source == "model" and prop.action == ActionType.MOVE and prop.target == "library-carrel"
    assert budget.used == 2 and budget.reserved == 0
    assert [c["status"] for c in budget.calls] == ["timed_out", "succeeded"]
    assert len(written_updates) == 1 and written_updates[0][2][0].importance == 9

    # 2. Budget now exhausted -> immediate fallback to RuleDecisionStrategy without calling gateway
    prop_fallback = await svc.decide(ctx, job_id="job-2")
    assert prop_fallback.source == "rule"
    assert len(gateway.requests) == 2

    # 3. Invalid JSON -> marks invalid_model_output and falls back to rules
    budget3 = FakeBudget(max_calls=5)
    bad_gw = FakeModelGateway([ModelResponse(text="not json at all", input_tokens=10, output_tokens=5)])
    svc3 = DecisionService(preferred=LLMDecisionStrategy(bad_gw), budget=budget3, retry_backoff_seconds=0.0)
    prop_bad = await svc3.decide(ctx, job_id="job-3")
    assert prop_bad.source == "rule"
    assert budget3.calls[0]["error"] == "invalid_model_output"


def test_domain_layer_purity_preserved():
    forbidden = {"fastapi", "sqlalchemy", "redis", "asyncpg", "httpx", "openai", "anthropic"}
    adapter_files = {"repositories.py", "runs_store.py", "scheduler_store.py", "api.py", "projection.py", "archive_store.py", "snapshots_store.py"}
    sim_dir = Path(__file__).resolve().parents[1] / "app" / "simulation"
    for py_file in sim_dir.glob("*.py"):
        if py_file.name in adapter_files:
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    assert root not in forbidden, f"{py_file.name} imports {alias.name}"
                    assert not alias.name.startswith("app.platform")
            elif isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split(".")[0]
                assert root not in forbidden, f"{py_file.name} imports from {node.module}"
                assert not node.module.startswith("app.platform")
