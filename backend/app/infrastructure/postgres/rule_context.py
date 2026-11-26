"""One coherent, actor-scoped rule context behind the shared run lock."""
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.rule_context import CurrentMoveAction, W2RuleContext
from app.infrastructure.postgres.models import AgentState, EventRecord, LocationState, Memory, Run
from app.infrastructure.postgres.repositories import RunNotFound


class RuleActorNotFound(LookupError):
    pass


class PostgresRuleContextReader:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def load(self, run_id: str, agent_id: str) -> W2RuleContext:
        async with self.sessions() as session, session.begin():
            run = (await session.scalars(select(Run).where(
                Run.run_id == run_id,
            ).with_for_update(read=True))).one_or_none()
            if run is None:
                raise RunNotFound(run_id)
            actor = await session.get(AgentState, (run_id, agent_id))
            if actor is None:
                raise RuleActorNotFound(agent_id)
            profiles = {profile["agent_id"]: profile for profile in run.config_snapshot.get("agents", [])}
            profile = profiles.get(agent_id)
            if profile is None:
                raise RuleActorNotFound(f"{agent_id} has no run-local configuration")
            locations = (await session.scalars(select(LocationState).where(
                LocationState.run_id == run_id,
            ).order_by(LocationState.location_id))).all()
            config_locations = {
                location["location_id"]: location for location in run.config_snapshot.get("locations", [])
            }
            # No world log, other actors' states, pending suggestions, or future
            # memories enter this context. Top-K semantic retrieval belongs to W3.
            memories = (await session.scalars(select(Memory.content).join(EventRecord, (
                (EventRecord.run_id == Memory.run_id) & (EventRecord.event_id == Memory.source_event_id)
            )).where(
                Memory.run_id == run_id, Memory.agent_id == agent_id,
                Memory.sim_time_ms <= run.sim_time_ms, EventRecord.seq <= run.last_seq,
            ).order_by(EventRecord.seq.desc(), Memory.memory_id).limit(100))).all()
            action = None
            if actor.action_id is not None and actor.action_type == "MOVE":
                action = CurrentMoveAction(
                    action_id=actor.action_id,
                    from_location_id=actor.action_payload["from_location_id"],
                    to_location_id=actor.action_payload["to_location_id"],
                    segments=actor.action_payload["segments"],
                    started_at_ms=actor.action_started_at_ms,
                    ends_at_ms=actor.action_ends_at_ms,
                    replaces_action_id=actor.action_payload.get("replaces_action_id"),
                )
            known_locations = []
            for location in locations:
                config = config_locations.get(location.location_id, {})
                position = location.state.get("position") or config.get("position") or {
                    "x": config.get("x", 0), "y": config.get("y", 0),
                }
                known_locations.append({"location_id": location.location_id,
                                        "name": location.name, "position": position})
            return W2RuleContext(
                run_id=run_id, agent_id=agent_id, run_epoch=run.run_epoch,
                agent_plan_version=actor.plan_version, visible_facts=tuple(memories),
                model_allowed=False, sim_time_ms=run.sim_time_ms, context_event_seq=run.last_seq,
                location_id=actor.location_id, current_action=action,
                schedule=tuple(sorted(profile.get("schedule", []), key=lambda item: (
                    item["at_sim_time_ms"], item["schedule_id"],
                ))),
                completed_schedule_ids=tuple(actor.plan.get("completed_schedule_ids", [])),
                superseded_schedule_ids=tuple(actor.plan.get("superseded_schedule_ids", [])),
                active_schedule_id=actor.action_payload.get("schedule_id") if action else None,
                known_locations=known_locations,
                resource_revisions=tuple((row.location_id, row.resource_version) for row in locations),
            )


def build_rule_context_reader(sessions: async_sessionmaker[AsyncSession]) -> PostgresRuleContextReader:
    return PostgresRuleContextReader(sessions)
