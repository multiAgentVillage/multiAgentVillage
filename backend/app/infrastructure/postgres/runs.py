"""Copy one locked experiment into a new complete DRAFT run, in one transaction."""
from copy import deepcopy

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.application.runs import CreateRunResult, CreationRunSummary, RunCreationService, check_request_limit
from app.domain.configuration import validate_config
from app.domain.maps import assign_initial_agent_positions, load_map_manifest
from app.infrastructure.postgres.experiments import ExperimentNotFound, validate_identifier
from app.infrastructure.postgres.models import Activity, AgentState, Experiment, LocationState, Run
from app.infrastructure.postgres.repositories import RequestConflict


def creation_summary(record: Run) -> CreationRunSummary:
    config = record.config_snapshot if isinstance(record.config_snapshot, dict) else {}
    raw_version = config.get("schema_version")
    schema_version = raw_version if isinstance(raw_version, int) and raw_version > 0 else 1
    sim_mode = config.get("simulation_mode", "rule")
    if sim_mode not in ("rule", "hybrid"):
        sim_mode = "rule"
    agents = config.get("agents")
    return CreationRunSummary(
        run_id=record.run_id,
        experiment_id=record.experiment_id,
        name=str(config.get("name", record.run_id)),
        status=record.status,
        sim_time_ms=record.sim_time_ms,
        last_seq=record.last_seq,
        schema_version=schema_version,
        map_id=config.get("map_id") if schema_version == 3 and isinstance(config.get("map_id"), str) else None,
        simulation_mode=sim_mode,
        agent_count=len(agents) if isinstance(agents, list) else 0,
        model_requests_used=record.model_requests_used,
        max_model_requests=record.max_model_requests,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


class PostgresRunCreationStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]):
        self.sessions = sessions

    async def create(self, run_id: str, experiment_id: str, *, access: dict | None = None,
                     request_limit: int | None = None) -> CreateRunResult:
        validate_identifier(run_id, "run_id")
        validate_identifier(experiment_id, "experiment_id")
        async with self.sessions() as session, session.begin():
            # A completed creation retry remains valid after the source is edited.
            existing = (await session.scalars(select(Run).where(
                Run.run_id == run_id,
            ).with_for_update())).one_or_none()
            if existing is not None:
                check_request_limit(existing.config_snapshot, request_limit)
                if existing.experiment_id != experiment_id or existing.config_snapshot.get("model_access") != access:
                    raise RequestConflict("运行标识已用于其他实验")
                return CreateRunResult(created=False, run=creation_summary(existing))
            experiment = (await session.scalars(select(Experiment).where(
                Experiment.experiment_id == experiment_id,
            ).with_for_update(read=True))).one_or_none()
            if experiment is None:
                raise ExperimentNotFound(experiment_id)
            config = validate_config(deepcopy(experiment.config))
            # Apply the teacher's ceiling to the locked version being copied, not an earlier read.
            check_request_limit(config, request_limit)
            if access is not None:
                config = validate_config({**config, "model_access": access})
            run_values = dict(
                run_id=run_id, experiment_id=experiment_id, status="DRAFT", config_snapshot=config,
                sim_time_ms=0, last_seq=0, run_epoch=0,
            )
            if config["schema_version"] == 3:
                budget = config.get("budget") or {}
                run_values.update(
                    max_model_requests=budget.get("max_model_requests", 2000),
                    max_input_tokens_per_call=budget.get("max_input_tokens_per_call", 3000),
                    max_output_tokens_per_call=budget.get("max_output_tokens_per_call", 400),
                )
            created_id = (await session.execute(insert(Run).values(
                **run_values,
            ).on_conflict_do_nothing(index_elements=[Run.run_id]).returning(Run.run_id))).scalar_one_or_none()
            record = (await session.scalars(select(Run).where(Run.run_id == run_id).with_for_update())).one()
            if record.experiment_id != experiment_id or record.config_snapshot.get("model_access") != access:
                raise RequestConflict("运行标识已用于其他实验")
            if created_id is None:
                return CreateRunResult(created=False, run=creation_summary(record))

            if config["schema_version"] == 3:
                manifest = load_map_manifest(config["map_id"])
                spots = manifest.spot_map()
                location_rows = []
                agent_positions = {}
                for location in config["locations"]:
                    spot = spots[location["location_id"]]
                    pos_dict = {"x": spot.position.x, "y": spot.position.y}
                    tile_dict = {"x": spot.tile.x, "y": spot.tile.y}
                    location_rows.append(LocationState(
                        run_id=run_id,
                        location_id=location["location_id"],
                        name=location["name"],
                        capacity=location["capacity"],
                        state={
                            "position": pos_dict,
                            "tile": tile_dict,
                            "sector_id": spot.sector_id,
                            "arena_id": spot.arena_id,
                            "object_name": spot.object_name,
                            "notes": [],
                        },
                    ))
                    agent_positions[location["location_id"]] = {
                        "x": spot.position.x,
                        "y": spot.position.y,
                        "tile_x": spot.tile.x,
                        "tile_y": spot.tile.y,
                        "arena_id": spot.arena_id,
                    }
                session.add_all(location_rows)
                await session.flush()
                if config["activities"]:
                    session.add_all([Activity(
                        run_id=run_id, activity_id=activity["activity_id"], name=activity["name"],
                        location_id=activity["location_id"], starts_at_ms=activity["starts_at_ms"],
                        ends_at_ms=activity["ends_at_ms"],
                    ) for activity in config["activities"]])
                    await session.flush()
                initial_agent_positions = assign_initial_agent_positions(manifest, config["agents"])
                session.add_all([AgentState(
                    run_id=run_id, agent_id=agent["agent_id"], location_id=agent["initial_location_id"],
                    position=deepcopy(initial_agent_positions.get(
                        agent["agent_id"], agent_positions[agent["initial_location_id"]]
                    )),
                    plan={"completed_schedule_ids": [], "next_evaluation_at_sim_time_ms": None,
                          "last_proposal_command_id": None, "last_decision": None},
                ) for agent in config["agents"]])
                await session.flush()
                return CreateRunResult(created=True, run=creation_summary(record))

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
