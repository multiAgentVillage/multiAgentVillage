"""Stage 3 unit tests for perception targeting and hybrid semantic memory retrieval."""
from datetime import datetime, timezone

import pytest

from app.cognition.memory import (
    CandidateMemory, MemoryRetriever, build_query_text, cosine_similarity,
    recency_decay, tokenize_terms, topic_overlap,
)
from app.cognition.perception import PerceptionService
from app.simulation.events import DomainEvent, EventType
from app.cognition.model_provider import FakeEmbeddingGateway
from app.cognition.model_gateway import EmbeddingRequest, EmbeddingResponse, EmbeddingUnavailable


def _event(kind: EventType, payload: dict) -> DomainEvent:
    return DomainEvent(
        event_id="evt-1",
        run_id="run-1",
        seq=1,
        type=kind,
        sim_time_ms=1000,
        occurred_at=datetime.now(timezone.utc),
        correlation_id="corr-1",
        causation_id="cause-1",
        payload=payload,
    )


def test_perception_visible_agents_covers_all_memory_events():
    service = PerceptionService()
    msg_evt = _event(EventType.MESSAGE_DELIVERED, {"from_agent_id": "a1", "to_agent_id": "a2", "message": "hi"})
    assert service.visible_agents(msg_evt) == ("a1", "a2")

    obs_evt = _event(EventType.AGENT_OBSERVED, {"agent_id": "a1", "observed_agent_ids": ["a2"]})
    assert service.visible_agents(obs_evt) == ("a1",)

    start_evt = _event(EventType.RUN_STARTED, {"run_epoch": 0})
    assert service.visible_agents(start_evt) == ()


def test_scoring_primitives_and_query_truncation():
    assert recency_decay(0) == 1.0
    assert 0.49 < recency_decay(600_000) < 0.51
    assert recency_decay(1_200_000) < recency_decay(600_000)

    q_terms = tokenize_terms("图书馆静谧研习隔间读书会")
    assert topic_overlap(["library"], "社团读书会改到图书馆静谧研习隔间", q_terms) > 0.5
    assert topic_overlap(["dorm"], "宿舍楼下停着自行车", q_terms) == 0.0

    assert cosine_similarity((1.0, 0.0), (1.0, 0.0)) == pytest.approx(1.0)
    assert cosine_similarity((1.0, 0.0), (0.0, 1.0)) == pytest.approx(0.0)
    assert cosine_similarity((1.0, 0.0), (1.0, 0.0, 0.0)) == 0.0

    long_query = build_query_text(
        location_name="图书馆靠窗书桌",
        arena_name="图书馆阅览大厅",
        trigger_summary="测试" * 400,
        goals=["参加读书会"],
    )
    assert len(long_query) == 500


async def test_retriever_zero_lexical_overlap_semantic_recall_and_batch_lazy_persist():
    saved: list[tuple[str, str, list]] = []

    async def save_cb(run_id, agent_id, batch):
        saved.append((run_id, agent_id, list(batch)))
        return len(batch)

    def embed_handler(req: EmbeddingRequest) -> EmbeddingResponse:
        vecs = []
        for text in req.texts:
            if "肚子饿" in text or "拿铁" in text or "打折" in text:
                vecs.append((0.98, 0.10, 0.0))
            else:
                vecs.append((0.0, 0.0, 1.0))
        return EmbeddingResponse(vectors=tuple(vecs), model=req.model)

    gateway = FakeEmbeddingGateway(handler=embed_handler)
    retriever = MemoryRetriever(
        embedding_gateway=gateway,
        embedding_enabled=True,
        embedding_model="embed-v1",
        batch_max_texts=16,
        save_embeddings=save_cb,
        top_k=2,
    )

    # Zero literal keyword overlap between query ("肚子饿了想找吃的") and mem-food ("校园咖啡角拿铁半价打折")
    candidates = [
        CandidateMemory("mem-old-same-imp", "evt-1", 1000, 1, "教学楼黑板擦放好了", 5, ("classroom",)),
        CandidateMemory("mem-food", "evt-2", 1000, 2, "校园咖啡角拿铁半价打折", 5, ("cafe",)),
        CandidateMemory("mem-cached", "evt-3", 1000, 3, "操场跑道刚翻新", 5, ("sports",), embedding=(0.0, 0.0, 1.0), embedding_model="embed-v1"),
    ]
    results = await retriever.retrieve(
        run_id="run-1",
        agent_id="lin-xia",
        sim_time_ms=10000,
        query_text="肚子饿了想找吃的",
        candidates=candidates,
        model_allowed=True,
    )

    assert results[0].memory_id == "mem-food"
    # Only the 2 missing memories + 1 query text were embedded (mem-cached was skipped!)
    assert len(gateway.requests) == 1
    assert len(gateway.requests[0].texts) == 3
    assert len(saved) == 1 and len(saved[0][2]) == 2


async def test_retriever_skips_embedding_when_disabled_or_rule_mode_and_degrades_on_timeout():
    failing_gateway = FakeEmbeddingGateway(error=EmbeddingUnavailable("timeout", error_code="embedding_timeout"))

    candidates = [
        CandidateMemory("mem-irrelevant", "evt-1", 5000, 1, "操场天气不错", 5, ("weather",)),
        CandidateMemory("mem-reading", "evt-2", 5000, 2, "社团读书会改到图书馆静谧研习隔间", 5, ("reading",)),
    ]

    # 1. Rule mode (model_allowed=False) => zero embedding calls
    r_rule = MemoryRetriever(
        embedding_gateway=failing_gateway,
        embedding_enabled=True,
        embedding_model="embed-v1",
    )
    res_rule = await r_rule.retrieve(
        run_id="run-1", agent_id="a1", sim_time_ms=6000,
        query_text="去图书馆参加读书会", candidates=candidates, model_allowed=False,
    )
    assert len(failing_gateway.requests) == 0
    assert res_rule[0].memory_id == "mem-reading"

    # 2. Embedding failure in hybrid mode => silent fallback to topic_overlap without raising
    res_degraded = await r_rule.retrieve(
        run_id="run-1", agent_id="a1", sim_time_ms=6000,
        query_text="去图书馆参加读书会", candidates=candidates, model_allowed=True,
    )
    assert len(failing_gateway.requests) == 1
    assert res_degraded[0].memory_id == "mem-reading"


async def test_retriever_always_includes_trigger_event_new_memory_and_reembeds_on_model_switch():
    embedded_batches: list[int] = []

    def handler(req: EmbeddingRequest) -> EmbeddingResponse:
        embedded_batches.append(len(req.texts))
        return EmbeddingResponse(vectors=tuple((1.0, 0.0) for _ in req.texts), model=req.model)

    gateway = FakeEmbeddingGateway(handler=handler)
    retriever = MemoryRetriever(
        embedding_gateway=gateway,
        embedding_enabled=True,
        embedding_model="embed-v2",
        batch_max_texts=4,
        top_k=3,
    )
    # 5 high-importance older memories (with stale embed-v1 model) + 1 low-importance brand-new trigger memory
    candidates = [
        CandidateMemory(f"mem-hi-{i}", f"evt-{i}", 9000, i, f"重要线索{i}", 10, ("clue",), (1.0, 0.0), "embed-v1")
        for i in range(5)
    ] + [
        CandidateMemory("mem-new", "evt-trigger", 1000, 6, "刚收到的简短便签", 1, ("observation",))
    ]
    res = await retriever.retrieve(
        run_id="run-1",
        agent_id="a1",
        sim_time_ms=10000,
        query_text="重要线索",
        candidates=candidates,
        trigger_event_id="evt-trigger",
        model_allowed=True,
    )
    assert len(res) == 3
    assert any(m.memory_id == "mem-new" and m.is_new for m in res)
    # Stale embed-v1 entries were eligible for re-embedding, capped at batch_max_texts=4 (+1 query = 5)
    assert embedded_batches == [5]


async def test_retriever_reuses_provided_query_vector_without_embedding_query():
    embedded_texts: list[list[str]] = []

    def handler(req: EmbeddingRequest) -> EmbeddingResponse:
        embedded_texts.append(list(req.texts))
        return EmbeddingResponse(vectors=tuple((0.0, 1.0) for _ in req.texts), model=req.model)

    gateway = FakeEmbeddingGateway(handler=handler)
    retriever = MemoryRetriever(
        embedding_gateway=gateway,
        embedding_enabled=True,
        embedding_model="embed-v1",
        batch_max_texts=16,
        top_k=2,
    )
    query_vec = (1.0, 0.0)
    candidates = [
        CandidateMemory("mem-missing", "evt-1", 1000, 1, "新建的篮球场已开放", 5, ("sports",)),
        CandidateMemory("mem-cached", "evt-2", 1000, 2, "图书馆闭馆时间调整", 5, ("library",), embedding=(1.0, 0.0), embedding_model="embed-v1"),
    ]
    res = await retriever.retrieve(
        run_id="run-1",
        agent_id="a1",
        sim_time_ms=2000,
        query_text="这条查询不应被再次嵌入",
        candidates=candidates,
        model_allowed=True,
        query_vec=query_vec,
    )
    # Only the one missing candidate was embedded; the query text was NOT re-embedded.
    assert embedded_texts == [["新建的篮球场已开放"]]
    assert len(res) == 2
