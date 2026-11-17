"""Sim-time wake: read A's saved plan wake points and create wake tasks.

Every 250ms the worker checks RUNNING schema=2 runs whose plan due point has
arrived. Sources are the real DecisionRecorded events behind
last_proposal_command_id; no future schedule means no task, and pause or a
stale epoch blocks creation. Wake task keys are fixed so history never
rebuilds the same task.
"""
from datetime import datetime, timezone
import logging

from app.domain.strategies import wake_task_key
from app.ports.jobs import DecisionJobStore, WakeStore

logger = logging.getLogger(__name__)


class DecisionWakeService:
    def __init__(self, wake_store: WakeStore, job_store: DecisionJobStore) -> None:
        self.wake_store = wake_store
        self.job_store = job_store

    async def create_due(self, *, limit: int = 100) -> int:
        targets = await self.wake_store.query_due(limit=limit)
        created = 0
        for target in targets:
            key = wake_task_key(
                target.run_id, target.run_epoch, target.agent_id,
                target.agent_plan_version, target.due_sim_time_ms,
            )
            if await self.job_store.create_wake(target, key, now=datetime.now(timezone.utc)):
                created += 1
                logger.info(
                    "wake task created run=%s agent=%s due=%s source=%s",
                    target.run_id, target.agent_id, target.due_sim_time_ms, target.source_event_id,
                )
        return created
