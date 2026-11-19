"""Bounded PostgreSQL read queries; never use editable profiles for run history."""
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.application.workbench import (
    AgentDetail, DecisionReads, DecisionStatus, EventPage, LocationView, MemoryView, RuleStatus, RunSummary, RunView,
)
from app.application.workbench_projection import project_agent
from app.domain.commands import CommandReceipt, CommandStatus
from app.infrastructure.postgres.models import AgentState, CommandRecord, EventRecord, LocationState, Memory, Run
from app.infrastructure.postgres.repositories import RunNotFound, event_from_record


class ResourceNotFound(LookupError):
    pass


def summary(run: Run) -> RunSummary:
    return RunSummary(
        run_id=run.run_id, name=run.config_snapshot.get("name", run.run_id),
        status=run.status, sim_time_ms=run.sim_time_ms, last_seq=run.last_seq, experiment_id=run.experiment_id,
    )


def command_receipt(record: CommandRecord, event_ids: tuple[str, ...]) -> CommandReceipt:
    return CommandReceipt(
        command_id=record.command_id,
        status=CommandStatus.ACCEPTED if record.status == "pending" else CommandStatus(record.status),
        result_event_ids=event_ids,
        reason=record.rejection_reason,
    )


class PostgresWorkbenchQueries:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], decisions: DecisionReads | None = None) -> None:
        self.sessions = sessions
        self.decisions = decisions

    async def _run(self, session: AsyncSession, run_id: str) -> Run:
        run = await session.get(Run, run_id)
        if run is None:
            raise RunNotFound(run_id)
        return run

    async def list_runs(self) -> tuple[RunSummary, ...]:
        async with self.sessions() as session:
            runs = (await session.scalars(select(Run).order_by(Run.created_at.desc(), Run.run_id).limit(100))).all()
            return tuple(summary(run) for run in runs)

    async def state(self, run_id: str) -> RunView:
        # World writers lock this run before changing any of its child rows.
        # Hold a shared run lock until all parts of the read view are loaded.
        async with self.sessions() as session, session.begin():
            run = (await session.scalars(select(Run).where(
                Run.run_id == run_id,
            ).with_for_update(read=True))).one_or_none()
            if run is None:
                raise RunNotFound(run_id)
            locations = (await session.scalars(select(LocationState).where(
                LocationState.run_id == run_id,
            ).order_by(LocationState.location_id))).all()
            agents = (await session.scalars(select(AgentState).where(
                AgentState.run_id == run_id,
            ).order_by(AgentState.agent_id))).all()
            location_names = {location.location_id: location.name for location in locations}
            view = RunView(
                **summary(run).model_dump(),
                run_epoch=run.run_epoch, recovery_reason=run.recovery_reason,
                routes=run.config_snapshot.get("routes", ()) if run.config_snapshot.get("schema_version") == 2 else (),
                locations=tuple(LocationView(
                    location_id=row.location_id, name=row.name, is_open=row.is_open,
                    position=(row.state or {}).get("position") or next((l.get("position") for l in run.config_snapshot.get("locations", []) if l["location_id"] == row.location_id), None),
                ) for row in locations),
                agents=tuple(project_agent(row, run.config_snapshot, run.sim_time_ms, location_names) for row in agents),
            )
            w2 = run.config_snapshot.get("schema_version") == 2
        # Optional B summaries may be later than the world view. Do not keep the
        # world lock while calling another service or let task data change it.
        if not w2:
            return view
        if self.decisions is None:
            return view.model_copy(update={"rule_status": RuleStatus(status="degraded", message="规则任务读取服务尚未装配")})
        rule_status = RuleStatus.model_validate(await self.decisions.run_status(run_id))
        agents = tuple(agent.model_copy(update={"decision_status": DecisionStatus.model_validate(
            await self.decisions.agent_status(run_id, agent.agent_id),
        )}) for agent in view.agents)
        return view.model_copy(update={"rule_status": rule_status, "agents": agents})

    async def events(self, run_id: str, after_seq: int, limit: int) -> EventPage:
        async with self.sessions() as session:
            await self._run(session, run_id)
            records = (await session.scalars(select(EventRecord).where(
                EventRecord.run_id == run_id, EventRecord.seq > after_seq,
            ).order_by(EventRecord.seq).limit(limit + 1))).all()
            items = tuple(event_from_record(row) for row in records[:limit])
            return EventPage(items=items, next_seq=items[-1].seq if items else after_seq, has_more=len(records) > limit)

    async def receipt(self, run_id: str, command_id: str) -> CommandReceipt:
        async with self.sessions() as session:
            await self._run(session, run_id)
            record = await session.get(CommandRecord, command_id)
            if record is None or record.run_id != run_id:
                raise ResourceNotFound("command")
            event_ids = tuple((await session.scalars(select(EventRecord.event_id).where(
                EventRecord.run_id == run_id, EventRecord.causation_id == command_id,
            ).order_by(EventRecord.seq))).all())
            return command_receipt(record, event_ids)

    async def agent(self, run_id: str, agent_id: str) -> AgentDetail:
        async with self.sessions() as session, session.begin():
            run = (await session.scalars(select(Run).where(Run.run_id == run_id).with_for_update(read=True))).one_or_none()
            if run is None:
                raise RunNotFound(run_id)
            state = await session.get(AgentState, (run_id, agent_id))
            if state is None:
                raise ResourceNotFound("agent")
            location = await session.get(LocationState, (run_id, state.location_id)) if state.location_id else None
            memories = (await session.scalars(select(Memory).where(
                Memory.run_id == run_id, Memory.agent_id == agent_id,
            ).join(EventRecord, EventRecord.event_id == Memory.source_event_id).order_by(
                EventRecord.seq.desc(), Memory.memory_id,
            ).limit(100))).all()
            view = AgentDetail(
                **project_agent(state, run.config_snapshot, run.sim_time_ms,
                                {location.location_id: location.name} if location else {}).model_dump(),
                memories=tuple(MemoryView(
                    memory_id=row.memory_id, source_event_id=row.source_event_id,
                    content=row.content, sim_time_ms=row.sim_time_ms,
                ) for row in memories),
            )
            w2 = run.config_snapshot.get("schema_version") == 2
        if w2 and self.decisions is not None:
            return view.model_copy(update={"decision_status": DecisionStatus.model_validate(
                await self.decisions.agent_status(run_id, agent_id),
            )})
        return view


def build_workbench_queries(resources, decisions: DecisionReads | None = None) -> PostgresWorkbenchQueries:
    """B may use this factory from bootstrap without modifying read ownership."""
    return PostgresWorkbenchQueries(resources.sessions, decisions)
