"""GoF Strategy context: pick the allowed strategy and degrade to rule on failure."""
import logging

from app.domain.decisions import ActionProposal, DecisionContext
from app.domain.strategies import DecisionStrategy

logger = logging.getLogger(__name__)


class DecisionService:
    def __init__(self, preferred: DecisionStrategy, fallback: DecisionStrategy) -> None:
        self.preferred = preferred
        self.fallback = fallback

    async def decide(self, context: DecisionContext) -> ActionProposal:
        # W2 rule loop never calls a model for ordinary schedules or movement.
        if not context.model_allowed:
            return await self.fallback.decide(context)
        try:
            return await self.preferred.decide(context)
        except Exception:
            logger.warning(
                "preferred strategy failed run=%s agent=%s; degrading to rule source",
                context.run_id, context.agent_id, exc_info=True,
            )
            return await self.fallback.decide(context)
