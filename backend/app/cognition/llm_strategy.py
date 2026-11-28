"""LLMDecisionStrategy: provider-neutral structured decision and importance rating."""
from collections.abc import Callable
from dataclasses import dataclass

from app.cognition.prompts import (
    ParsedLLMDecision, PROMPT_VERSION, build_decision_request, parse_llm_decision,
)
from app.domain.decisions import ActionProposal, DecisionContext, MemoryImportanceUpdate
from app.ports.model_gateway import ModelGateway, ModelRequest, ModelResponse


@dataclass(frozen=True)
class DecisionOutcome:
    proposal: ActionProposal
    importance_updates: tuple[MemoryImportanceUpdate, ...] = ()
    response: ModelResponse | None = None


class LLMDecisionStrategy:
    def __init__(
        self,
        gateway: ModelGateway,
        build_request: Callable[[DecisionContext], ModelRequest] = build_decision_request,
        parse_proposal: Callable[[ModelResponse, DecisionContext], ActionProposal] | None = None,
        parse_decision: Callable[[str, DecisionContext], ParsedLLMDecision] = parse_llm_decision,
        *,
        prompt_version: str = PROMPT_VERSION,
    ) -> None:
        self.gateway = gateway
        self.build_request = build_request
        self.parse_proposal = parse_proposal
        self.parse_decision = parse_decision
        self.prompt_version = prompt_version

    def parse_response(self, response: ModelResponse, context: DecisionContext) -> DecisionOutcome:
        if self.parse_proposal is not None:
            return DecisionOutcome(
                proposal=self.parse_proposal(response, context),
                importance_updates=(),
                response=response,
            )
        parsed = self.parse_decision(response.text, context)
        return DecisionOutcome(
            proposal=parsed.proposal,
            importance_updates=parsed.importance_updates,
            response=response,
        )

    async def decide_with_outcome(self, context: DecisionContext) -> DecisionOutcome:
        request = self.build_request(context)
        response = await self.gateway.generate(request)
        return self.parse_response(response, context)

    async def decide(self, context: DecisionContext) -> ActionProposal:
        outcome = await self.decide_with_outcome(context)
        return outcome.proposal
