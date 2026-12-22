"""Transactional editable experiments, with immutable creation intent metadata."""
from copy import deepcopy
import hashlib
import json
from uuid import uuid4

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.application.experiments import (
    CreateExperimentResult, ExperimentList, ExperimentService, ExperimentSummary, ExperimentView,
)
from app.domain.configuration import (
    ConfigurationError, normalize_config, preserve_schedule_ids, preserve_v3_schedule_ids,
)
from app.infrastructure.postgres.models import AgentProfile, Experiment
from app.infrastructure.postgres.repositories import RequestConflict


class ExperimentNotFound(LookupError):
    pass


def validate_identifier(value: str, field: str) -> None:
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        raise ConfigurationError(f"{field}必须为1至128字符的非空字符串", detail=[{
            "loc": ["body", field], "msg": f"{field}必须为1至128字符的非空字符串", "type": "value_error",
        }])


def creation_intent_hash(experiment_id: str, name: str, config: dict) -> str:
    intention = deepcopy(config)
    intention["name"] = name
    encoded = json.dumps({"experiment_id": experiment_id, "name": name, "config": intention},
                         ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def view(record: Experiment) -> ExperimentView:
    return ExperimentView(experiment_id=record.experiment_id, name=record.name,
                          config=record.config, updated_at=record.updated_at)


def _profile_values(experiment_id: str, agent: dict) -> dict:
    extra_config = {"initial_location_id": agent["initial_location_id"]}
    for key in ("tier", "sprite_key", "initial_memories", "relationships"):
        if key in agent:
            extra_config[key] = agent[key]
    return {"agent_id": agent["agent_id"], "experiment_id": experiment_id, "name": agent["name"],
            "biography": agent["biography"], "interests": agent["interests"], "goals": agent["goals"],
            "schedule": agent["schedule"], "config": extra_config}


class PostgresExperimentStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]):
        self.sessions = sessions

    async def list(self) -> ExperimentList:
        async with self.sessions() as session:
            records = (await session.scalars(select(Experiment).order_by(
                Experiment.updated_at.desc(), Experiment.experiment_id,
            ).limit(100))).all()
            return ExperimentList(items=tuple(ExperimentSummary(
                experiment_id=record.experiment_id, name=record.name, updated_at=record.updated_at,
            ) for record in records))

    async def get(self, experiment_id: str) -> ExperimentView:
        async with self.sessions() as session:
            record = await session.get(Experiment, experiment_id)
            if record is None:
                raise ExperimentNotFound(experiment_id)
            return view(record)

    async def create(self, experiment_id: str, name: str, config: dict) -> CreateExperimentResult:
        validate_identifier(experiment_id, "experiment_id")
        normalized = normalize_config(name, config)
        intent_hash = creation_intent_hash(experiment_id, name, config)
        # Generated IDs never depend on the caller's temporary template identifiers.
        id_map: dict[str, str] = {}
        for agent in normalized["agents"]:
            old_id = agent["agent_id"]
            new_id = f"agent-{uuid4().hex}"
            id_map[old_id] = new_id
            agent["agent_id"] = new_id
            for index, item in enumerate(agent["schedule"]):
                item["schedule_id"] = f"{new_id}-schedule-{index + 1}"
        if normalized["schema_version"] == 3:
            for activity in normalized["activities"]:
                if activity.get("host_agent_id"):
                    activity["host_agent_id"] = id_map[activity["host_agent_id"]]
            for agent in normalized["agents"]:
                relationships = agent.get("relationships")
                if relationships:
                    agent["relationships"] = {
                        id_map.get(key, key): value for key, value in relationships.items()
                    }
        async with self.sessions() as session, session.begin():
            created_id = (await session.execute(insert(Experiment).values(
                experiment_id=experiment_id, name=name, config=normalized, creation_intent_hash=intent_hash,
            ).on_conflict_do_nothing(index_elements=[Experiment.experiment_id])
                .returning(Experiment.experiment_id))).scalar_one_or_none()
            record = (await session.scalars(select(Experiment).where(
                Experiment.experiment_id == experiment_id,
            ).with_for_update())).one()
            if record.creation_intent_hash != intent_hash:
                raise RequestConflict("实验标识已用于不同的创建意图")
            if created_id is not None:
                session.add_all([AgentProfile(**_profile_values(experiment_id, agent))
                                 for agent in normalized["agents"]])
                await session.flush()
            return CreateExperimentResult(created=created_id is not None, experiment=view(record))

    async def replace(self, experiment_id: str, name: str, config: dict) -> ExperimentView:
        normalized = normalize_config(name, config)
        async with self.sessions() as session, session.begin():
            record = (await session.scalars(select(Experiment).where(
                Experiment.experiment_id == experiment_id,
            ).with_for_update())).one_or_none()
            if record is None:
                raise ExperimentNotFound(experiment_id)
            stored_version = record.config.get("schema_version")
            if stored_version not in (2, 3):
                raise ConfigurationError("旧版实验仅供查看，请从campus-w2或campus-v3模板新建", ("schema_version",))
            if stored_version != normalized["schema_version"]:
                raise ConfigurationError("编辑实验不能切换schema_version", ("schema_version",))
            if stored_version == 2:
                original_ids = {agent["agent_id"] for agent in record.config["agents"]}
                if {agent["agent_id"] for agent in normalized["agents"]} != original_ids:
                    raise ConfigurationError("编辑实验必须保留原有8名角色ID", ("agents",))
                normalized = normalize_config(name, preserve_schedule_ids(config, record.config))
                if normalized["locations"] != record.config["locations"] or normalized["routes"] != record.config["routes"]:
                    raise ConfigurationError("W2地图和路线不可编辑", ("locations",))
                record.name, record.config = name, normalized
                for agent in normalized["agents"]:
                    profile = await session.get(AgentProfile, agent["agent_id"])
                    if profile is None or profile.experiment_id != experiment_id:
                        raise ValueError("实验角色档案缺失或归属不一致")
                    for field, value in _profile_values(experiment_id, agent).items():
                        setattr(profile, field, value)
            else:
                normalized = normalize_config(name, preserve_v3_schedule_ids(config, record.config))
                original_ids = {agent["agent_id"] for agent in record.config["agents"]}
                submitted_ids = {agent["agent_id"] for agent in normalized["agents"]}
                removed_ids = original_ids - submitted_ids
                if removed_ids:
                    await session.execute(delete(AgentProfile).where(
                        AgentProfile.experiment_id == experiment_id,
                        AgentProfile.agent_id.in_(removed_ids),
                    ))
                record.name, record.config = name, normalized
                for agent in normalized["agents"]:
                    profile = await session.get(AgentProfile, agent["agent_id"])
                    if profile is None:
                        session.add(AgentProfile(**_profile_values(experiment_id, agent)))
                    else:
                        if profile.experiment_id != experiment_id:
                            raise ValueError("实验角色档案归属不一致")
                        for field, value in _profile_values(experiment_id, agent).items():
                            setattr(profile, field, value)
            # creation_intent_hash deliberately remains the original POST intention.
            await session.flush()
            await session.refresh(record)
            return view(record)


def build_experiment_service(sessions: async_sessionmaker[AsyncSession]) -> ExperimentService:
    return ExperimentService(PostgresExperimentStore(sessions))
