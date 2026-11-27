"""Scheduler discovery and input submission; this adapter never mutates worlds."""
from sqlalchemy import exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.application.scheduler import DueAction, RunClockState
from app.domain.events import EventType
from app.domain.run_states import RunStatus
from app.infrastructure.postgres.models import AgentState, CommandRecord, EventRecord, Run
from app.infrastructure.postgres.repositories import RunNotFound


class PostgresSchedulerSource:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    @staticmethod
    def _clock(run: Run) -> RunClockState:
        return RunClockState(run.run_id, RunStatus(run.status), run.run_epoch)

    async def unfinished_run_ids(self) -> tuple[str, ...]:
        async with self.sessions() as session:
            return tuple((await session.scalars(select(Run.run_id).where(
                Run.status.not_in((RunStatus.FINISHED.value, RunStatus.FAILED.value)),
            ).order_by(Run.run_id))).all())

    async def discover(self) -> tuple[RunClockState, ...]:
        async with self.sessions() as session:
            pending = exists(select(CommandRecord.command_id).where(
                CommandRecord.run_id == Run.run_id, CommandRecord.status == "pending",
            ))
            runs = (await session.scalars(select(Run).where(or_(
                Run.status == RunStatus.RUNNING.value, pending,
            )).order_by(Run.run_id))).all()
            return tuple(self._clock(run) for run in runs)

    async def load(self, run_id: str) -> RunClockState:
        async with self.sessions() as session:
            run = await session.get(Run, run_id)
            if run is None:
                raise RunNotFound(run_id)
            return self._clock(run)

    async def due_actions(self, run_id: str) -> tuple[DueAction, ...]:
        async with self.sessions() as session, session.begin():
            run = (await session.scalars(select(Run).where(
                Run.run_id == run_id,
            ).with_for_update(read=True))).one_or_none()
            if run is None:
                raise RunNotFound(run_id)
            if run.status != RunStatus.RUNNING.value:
                return ()
            agents = (await session.scalars(select(AgentState).where(
                AgentState.run_id == run_id,
                AgentState.action_id.is_not(None),
                AgentState.action_type.in_(("MOVE", "TALK", "WAIT", "JOIN_ACTIVITY")),
                AgentState.action_ends_at_ms.is_not(None),
                AgentState.action_ends_at_ms <= run.sim_time_ms,
            ).order_by(AgentState.agent_id))).all()
            actions = []
            for agent in agents:
                source = (await session.scalars(select(EventRecord).where(
                    EventRecord.run_id == run_id, EventRecord.type == EventType.ACTION_STARTED.value,
                    EventRecord.payload["action_id"].astext == agent.action_id,
                ).order_by(EventRecord.seq.desc()).limit(1))).one_or_none()
                if source is None:
                    raise RuntimeError(f"Action {agent.action_id} has no committed ActionStarted source")
                actions.append(DueAction(
                    run_id=run_id, run_epoch=run.run_epoch, action_id=agent.action_id,
                    agent_id=agent.agent_id, agent_plan_version=agent.plan_version,
                    due_sim_time_ms=agent.action_ends_at_ms,
                    correlation_id=source.correlation_id, source_event_id=source.event_id,
                ))
            return tuple(actions)

    async def enqueue_completion(self, action: DueAction) -> None:
        # A race with pause/stop may happen after discovery. Input insertion uses
        # the same run lock; World revalidates every persisted completion later.
        from app.infrastructure.postgres.repositories import PostgresTransactionalCommandWriter

        async with self.sessions() as session, session.begin():
            run = (await session.scalars(select(Run).where(
                Run.run_id == action.run_id,
            ).with_for_update())).one_or_none()
            if run is None:
                raise RunNotFound(action.run_id)
            if run.status != RunStatus.RUNNING.value or run.run_epoch != action.run_epoch:
                return
            agent = await session.get(AgentState, (action.run_id, action.agent_id))
            if agent is None or agent.action_id != action.action_id:
                return
            await PostgresTransactionalCommandWriter(session).append(
                action.command(), correlation_id=action.correlation_id,
                causation_id=action.source_event_id,
            )
