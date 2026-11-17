"""Copy one locked experiment into a new complete DRAFT run, in one transaction."""
from copy import deepcopy

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.application.runs import CreateRunResult, CreationRunSummary, RunCreationService
from app.domain.configuration import validate_config
from app.infrastructure.postgres.experiments import ExperimentNotFound, validate_identifier
from app.infrastructure.postgres.models import Activity, AgentState, Experiment, LocationState, Run
from app.infrastructure.postgres.repositories import RequestConflict


def creation_summary(record: Run) -> CreationRunSummary:
    return CreationRunSummary(run_id=record.run_id, experiment_id=record.experiment_id,
                              name=record.config_snapshot.get("name", record.run_id), status=record.status,
                              sim_time_ms=record.sim_time_ms, last_seq=record.last_seq)


class PostgresRunCreationStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]):
        self.sessions = sessions

    async def create(self, run_id: str, experiment_id: str) -> CreateRunResult:
        validate_identifier(run_id, "run_id")
        validate_identifier(experiment_id, "experiment_id")
        async with self.sessions() as session, session.begin():
            # A completed creation retry remains valid after the source is edited.
            existing = (await session.scalars(select(Run).where(
                Run.run_id == run_id,
            ).with_for_update())).one_or_none()
            if existing is not None:
                if existing.experiment_id != experiment_id:
                    raise RequestConflict("运行标识已用于其他实验")
                return CreateRunResult(created=False, run=creation_summary(existing))
            experiment = (await session.scalars(select(Experiment).where(
                Experiment.experiment_id == experiment_id,
            ).with_for_update(read=True))).one_or_none()
            if experiment is None:
                raise ExperimentNotFound(experiment_id)
            config = validate_config(deepcopy(experiment.config))
            created_id = (await session.execute(insert(Run).values(
                run_id=run_id, experiment_id=experiment_id, status="DRAFT", config_snapshot=config,
                sim_time_ms=0, last_seq=0, run_epoch=0,
            ).on_conflict_do_nothing(index_elements=[Run.run_id]).returning(Run.run_id))).scalar_one_or_none()
            record = (await session.scalars(select(Run).where(Run.run_id == run_id).with_for_update())).one()
            if record.experiment_id != experiment_id:
                raise RequestConflict("运行标识已用于其他实验")
            if created_id is None:
                return CreateRunResult(created=False, run=creation_summary(record))
            positions = {location["location_id"]: location["position"] for location in config["locations"]}
            session.add_all([LocationState(
                run_id=run_id, location_id=location["location_id"], name=location["name"],
                capacity=location["capacity"], state={"position": location["position"]},
            ) for location in config["locations"]])
            await session.flush()
            session.add_all([Activity(
                run_id=run_id, activity_id=activity["activity_id"], name=activity["name"],
                location_id=activity["location_id"], starts_at_ms=activity["starts_at_ms"],
                ends_at_ms=activity["ends_at_ms"],
            ) for activity in config["activities"]])
            await session.flush()
            session.add_all([AgentState(
                run_id=run_id, agent_id=agent["agent_id"], location_id=agent["initial_location_id"],
                position=deepcopy(positions[agent["initial_location_id"]]),
                plan={"completed_schedule_ids": [], "next_evaluation_at_sim_time_ms": None,
                      "last_proposal_command_id": None, "last_decision": None},
            ) for agent in config["agents"]])
            await session.flush()
            return CreateRunResult(created=True, run=creation_summary(record))


def build_run_creation_service(sessions: async_sessionmaker[AsyncSession]) -> RunCreationService:
    return RunCreationService(PostgresRunCreationStore(sessions))
