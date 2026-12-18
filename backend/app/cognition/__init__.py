"""cognition —— 认知决策：感知 → 记忆 → 决策任务 → 动作提案。

对外契约 ``CognitionPorts = decide(DecisionContext) -> ActionProposal``。
纯决策器，消费 simulation 的决策契约，不反向让 simulation 依赖本模块。
"""
from app.cognition.decision_service import (
    BudgetCoordinator,
    DecisionService,
    DecisionStatus,
    ImportanceWriter,
    RuleStatus,
)
from app.cognition.strategies import DecisionStrategy, RuleDecisionStrategy
from app.cognition.rule_jobs import JobClaim, RuleJobStore, RuleJobWorker
from app.cognition.llm_strategy import LLMDecisionStrategy
from app.cognition.memory import CandidateMemory, MemoryRetriever, MemoryService
from app.cognition.observers import CognitionObserver, EventObserver, RuleDecisionObserver
from app.cognition.perception import MEMORY_EVENTS, PerceptionService
from app.cognition.prompts import PROMPT_VERSION
from app.cognition.model_gateway import (
    EmbeddingGateway,
    EmbeddingRequest,
    EmbeddingResponse,
    EmbeddingUnavailable,
    InvalidModelOutput,
    ModelGateway,
    ModelRequest,
    ModelResponse,
    ModelTimeout,
    ModelUnavailable,
)
from app.cognition.observations_port import ObservationStore

__all__ = [
    "BudgetCoordinator", "DecisionService", "DecisionStatus", "ImportanceWriter", "RuleStatus",
    "DecisionStrategy", "RuleDecisionStrategy",
    "JobClaim", "RuleJobStore", "RuleJobWorker",
    "LLMDecisionStrategy",
    "CandidateMemory", "MemoryRetriever", "MemoryService",
    "CognitionObserver", "EventObserver", "RuleDecisionObserver",
    "MEMORY_EVENTS", "PerceptionService", "PROMPT_VERSION",
    "EmbeddingGateway", "EmbeddingRequest", "EmbeddingResponse", "EmbeddingUnavailable",
    "InvalidModelOutput", "ModelGateway", "ModelRequest", "ModelResponse",
    "ModelTimeout", "ModelUnavailable", "ObservationStore",
]
