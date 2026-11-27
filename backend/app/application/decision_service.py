"""Compute rule intentions from the actor's consistent context, outside locks."""
from typing import Literal

from app.domain.contract_types import ContractModel
from app.domain.decisions import ActionProposal, DecisionContext
from app.domain.strategies import DecisionStrategy, RuleDecisionStrategy


class DecisionStatus(ContractModel):
    status: Literal["idle", "pending", "running", "failed"] = "idle"
    source: Literal["rule", "model"] = "rule"
    summary: str | None = None
    error_code: str | None = None


class RuleStatus(ContractModel):
    mode: Literal["rule", "hybrid"] = "rule"
    status: Literal["ok", "degraded"] = "ok"
    failed_jobs: int = 0
    message: str | None = None


class DecisionService:
    def __init__(self, preferred: DecisionStrategy | None = None, fallback: DecisionStrategy | None = None) -> None:
        self.rule = fallback or preferred or RuleDecisionStrategy()

    async def decide(self, context: DecisionContext) -> ActionProposal:
        return await self.rule.decide(context)
