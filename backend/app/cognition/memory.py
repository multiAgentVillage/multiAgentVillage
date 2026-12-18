"""Observation memory service and Top-K hybrid semantic retrieval with auto-fallback."""
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
import logging
import math
import re

from app.simulation.decisions import DecisionContext, MemoryRefView
from app.simulation.events import DomainEvent
from app.cognition.model_gateway import EmbeddingGateway, EmbeddingRequest, EmbeddingUnavailable
from app.cognition.observations_port import ObservationStore

logger = logging.getLogger(__name__)

MAX_QUERY_TEXT_CHARS = 500
DEFAULT_TOP_K = 12
DEFAULT_HALF_LIFE_MS = 600_000.0
_ASCII_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_-]*", re.IGNORECASE)
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")


@dataclass(frozen=True)
class CandidateMemory:
    memory_id: str
    source_event_id: str
    sim_time_ms: int
    seq: int
    content: str
    importance: int
    topics: tuple[str, ...] = ()
    embedding: tuple[float, ...] | None = None
    embedding_model: str | None = None


def tokenize_terms(text: str) -> set[str]:
    """Tokenize mixed Chinese/English/identifier text into comparable lexical terms."""
    if not text:
        return set()
    terms: set[str] = set()
    for match in _ASCII_TOKEN_RE.findall(text.lower()):
        if len(match) >= 2:
            terms.add(match)
    for run in _CJK_RUN_RE.findall(text):
        if len(run) == 1:
            terms.add(run)
        else:
            for idx in range(len(run) - 1):
                terms.add(run[idx : idx + 2])
    return terms


def recency_decay(age_ms: int, *, half_life_ms: float = DEFAULT_HALF_LIFE_MS) -> float:
    clamped_age = max(0, age_ms)
    return float(0.5 ** (clamped_age / half_life_ms))


def topic_overlap(topics: Sequence[str], content: str, query_terms: set[str]) -> float:
    if not query_terms:
        return 0.0
    memory_terms = tokenize_terms(content)
    for topic in topics:
        if topic:
            memory_terms.add(topic.lower())
            memory_terms.update(tokenize_terms(topic))
    if not memory_terms:
        return 0.0
    hits = len(query_terms & memory_terms)
    return min(1.0, hits / len(query_terms))


def cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    if not vec_a or len(vec_a) != len(vec_b):
        return 0.0
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for a, b in zip(vec_a, vec_b):
        dot += a * b
        norm_a += a * a
        norm_b += b * b
    if norm_a <= 0.0 or norm_b <= 0.0:
        return 0.0
    value = dot / (math.sqrt(norm_a) * math.sqrt(norm_b))
    if not math.isfinite(value):
        return 0.0
    return max(-1.0, min(1.0, value))


def build_query_text(
    *,
    location_name: str | None = None,
    arena_name: str | None = None,
    trigger_summary: str | None = None,
    conversation_snippet: str | None = None,
    nearby_agent_names: Sequence[str] = (),
    nearby_notes: Sequence[str] = (),
    goals: Sequence[str] = (),
    interests: Sequence[str] = (),
) -> str:
    """Assemble compact <=500-char retrieval query text from current context."""
    parts: list[str] = []
    place = " / ".join(item for item in (location_name, arena_name) if item)
    if place:
        parts.append(f"位置:{place}")
    if trigger_summary:
        parts.append(f"触发:{trigger_summary}")
    if conversation_snippet:
        parts.append(f"对话:{conversation_snippet}")
    if nearby_agent_names:
        parts.append(f"周围角色:{'、'.join(nearby_agent_names)}")
    if nearby_notes:
        parts.append(f"环境便签:{'；'.join(nearby_notes[:3])}")
    if goals:
        parts.append(f"目标:{'；'.join(goals[:3])}")
    if interests:
        parts.append(f"兴趣:{'、'.join(interests[:5])}")
    combined = " | ".join(parts)
    if len(combined) > MAX_QUERY_TEXT_CHARS:
        return combined[:MAX_QUERY_TEXT_CHARS]
    return combined


EmbeddingSaver = Callable[[str, str, Sequence[tuple[str, list[float], str]]], Awaitable[int]]


class MemoryRetriever:
    """Top-K 3D weighted retrieval with optional batch lazy embedding and seamless fallback."""

    def __init__(
        self,
        *,
        embedding_gateway: EmbeddingGateway | None = None,
        embedding_enabled: bool = False,
        embedding_model: str = "",
        batch_max_texts: int = 16,
        save_embeddings: EmbeddingSaver | None = None,
        top_k: int = DEFAULT_TOP_K,
    ) -> None:
        self.embedding_gateway = embedding_gateway
        self.embedding_enabled = embedding_enabled
        self.embedding_model = embedding_model
        self.batch_max_texts = batch_max_texts
        self.save_embeddings = save_embeddings
        self.top_k = top_k

    async def embed_query(self, query_text: str) -> tuple[float, ...] | None:
        """Embed a single retrieval query; returns None when embedding is unavailable."""
        active_model = self.embedding_model.strip()
        if not (
            self.embedding_enabled
            and self.embedding_gateway is not None
            and active_model
            and query_text.strip()
        ):
            return None
        try:
            response = await self.embedding_gateway.embed(
                EmbeddingRequest(texts=(query_text,), model=active_model)
            )
            if len(response.vectors) == 1:
                return response.vectors[0]
        except EmbeddingUnavailable as error:
            logger.warning("Embedding unavailable for query code=%s", error.error_code)
        except Exception:
            logger.warning("Unexpected embedding failure for query")
        return None

    async def retrieve(
        self,
        *,
        run_id: str,
        agent_id: str,
        sim_time_ms: int,
        query_text: str,
        candidates: Sequence[CandidateMemory],
        trigger_event_id: str | None = None,
        model_allowed: bool = False,
        query_vec: tuple[float, ...] | None = None,
    ) -> tuple[MemoryRefView, ...]:
        if not candidates:
            return ()

        resolved_query_vec: tuple[float, ...] | None = query_vec
        fresh_vectors: dict[str, tuple[float, ...]] = {}
        active_model = self.embedding_model.strip()

        if (
            self.embedding_enabled
            and model_allowed
            and self.embedding_gateway is not None
            and active_model
            and query_text.strip()
        ):
            missing = [
                item for item in candidates
                if item.embedding is None or item.embedding_model != active_model
            ]
            # Prioritize triggering-event memories first, then newest memories up to batch limit.
            missing.sort(
                key=lambda item: (
                    0 if (trigger_event_id and item.source_event_id == trigger_event_id) else 1,
                    -item.seq,
                    -item.sim_time_ms,
                    item.memory_id,
                )
            )
            to_embed = missing[: self.batch_max_texts]
            try:
                if resolved_query_vec is None:
                    # Embed the query and missing candidates in one batch (fast path).
                    texts = (query_text, *(item.content for item in to_embed))
                    response = await self.embedding_gateway.embed(
                        EmbeddingRequest(texts=texts, model=active_model)
                    )
                    if len(response.vectors) == len(texts):
                        resolved_query_vec = response.vectors[0]
                        missing_vectors = response.vectors[1:]
                    else:
                        missing_vectors = ()
                else:
                    # Query already embedded by the caller; embed only missing candidates.
                    if to_embed:
                        texts = tuple(item.content for item in to_embed)
                        response = await self.embedding_gateway.embed(
                            EmbeddingRequest(texts=texts, model=active_model)
                        )
                        missing_vectors = (
                            response.vectors if len(response.vectors) == len(texts) else ()
                        )
                    else:
                        missing_vectors = ()

                persisted_batch: list[tuple[str, list[float], str]] = []
                for item, vec in zip(to_embed, missing_vectors):
                    fresh_vectors[item.memory_id] = vec
                    persisted_batch.append((item.memory_id, list(vec), active_model))
                if persisted_batch and self.save_embeddings is not None:
                    try:
                        await self.save_embeddings(run_id, agent_id, persisted_batch)
                    except Exception:
                        logger.warning(
                            "Failed to persist memory embeddings run_id=%s agent_id=%s count=%s",
                            run_id, agent_id, len(persisted_batch),
                        )
            except EmbeddingUnavailable as error:
                logger.warning(
                    "Embedding unavailable, degrading to topic_overlap run_id=%s agent_id=%s code=%s",
                    run_id, agent_id, error.error_code,
                )
            except Exception:
                logger.warning(
                    "Unexpected embedding failure, degrading to topic_overlap run_id=%s agent_id=%s",
                    run_id, agent_id,
                )

        query_terms = tokenize_terms(query_text)
        scored: list[tuple[float, CandidateMemory]] = []
        for item in candidates:
            recency = recency_decay(sim_time_ms - item.sim_time_ms)
            importance_norm = min(10, max(0, item.importance)) / 10.0
            lexical = topic_overlap(item.topics, item.content, query_terms)
            mem_vec = fresh_vectors.get(item.memory_id)
            mem_model = active_model if mem_vec is not None else item.embedding_model
            if mem_vec is None:
                mem_vec = item.embedding
            if (
                resolved_query_vec is not None
                and mem_vec is not None
                and mem_model == active_model
                and len(mem_vec) == len(resolved_query_vec)
            ):
                semantic = max(0.0, cosine_similarity(resolved_query_vec, mem_vec))
                relevance = 0.8 * semantic + 0.2 * lexical
            else:
                relevance = lexical
            total = 0.40 * recency + 0.35 * importance_norm + 0.25 * relevance
            scored.append((total, item))

        scored.sort(key=lambda pair: (-pair[0], -pair[1].seq, pair[1].memory_id))
        selected = [item for _, item in scored[: self.top_k]]

        # Guarantee triggering-event new memories are always included for personalized importance rating.
        if trigger_event_id is not None:
            selected_ids = {item.memory_id for item in selected}
            missing_new = [
                item for _, item in scored
                if item.source_event_id == trigger_event_id and item.memory_id not in selected_ids
            ]
            if missing_new:
                keep_old = [item for item in selected if item.source_event_id != trigger_event_id]
                existing_new = [item for item in selected if item.source_event_id == trigger_event_id]
                all_new = existing_new + missing_new
                if len(all_new) >= self.top_k:
                    selected = all_new[: self.top_k]
                else:
                    selected = all_new + keep_old[: self.top_k - len(all_new)]

        return tuple(
            MemoryRefView(
                memory_id=item.memory_id,
                sim_time_ms=item.sim_time_ms,
                content=item.content,
                importance=item.importance,
                is_new=bool(trigger_event_id is not None and item.source_event_id == trigger_event_id),
            )
            for item in selected
        )


class MemoryService:
    def __init__(self, store: ObservationStore) -> None:
        self.store = store

    async def record(self, event: DomainEvent, agent_ids: tuple[str, ...]) -> bool:
        return await self.store.record(event, agent_ids)

    async def retrieve(self, context: DecisionContext) -> tuple[str, ...]:
        return tuple(item.memory_id for item in context.retrieved_memories)
