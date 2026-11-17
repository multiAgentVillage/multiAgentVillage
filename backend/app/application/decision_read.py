"""Read-only decision summaries for C's workbench (contract sections 7-8).

Only reflects authoritative world data plus the task store; a proposal that
has not been applied yet is never presented as an executed move.
"""
from app.domain.decisions import DecisionStatusView, RuleStatusView
from app.ports.jobs import DecisionReadQueries


class DecisionResourceNotFound(LookupError):
    pass


class DecisionReadService:
    def __init__(self, queries: DecisionReadQueries) -> None:
        self.queries = queries

    async def agent_status(self, run_id: str, agent_id: str) -> DecisionStatusView:
        return await self.queries.agent_status(run_id, agent_id)

    async def run_status(self, run_id: str) -> RuleStatusView:
        return await self.queries.run_status(run_id)
