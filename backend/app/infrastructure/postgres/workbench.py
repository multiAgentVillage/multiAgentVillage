"""Bounded PostgreSQL read queries; never use editable profiles for run history."""
from datetime import datetime, timezone
import logging
from typing import Literal

from redis.asyncio import Redis
from redis.exceptions import ResponseError
from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.world_objects import load_objects, object_views, settings_for
from app.domain.activities import activity_view, current_identity
from app.domain.campus_clock import clock_for, routine_view
from app.application.decision_service import DecisionStatus, RuleStatus
from app.application.workbench import (
    AgentDetail, AgentScheduleView, AgentView, DecisionMetricsView, DecisionSummaries, committed_status,
    EventPage, LocationNoteView, LocationView, MemoryView, ModelCallMetricsView,
    RunBudgetView, RunList, RunMetricsView, RunSummary, RunView, StreamGroupMetricsView,
)
from app.domain.campus_world import normalize_schedule_item
from app.domain.commands import CommandReceipt
from app.domain.movement import action_position
from app.infrastructure.postgres.decision_reads import invalid_output_filter, rejected_count
from app.domain.run_states import RunStatus
from app.infrastructure.postgres.player_view import player_view
from app.infrastructure.postgres.models import (
    Activity, AgentState, CommandRecord, DecisionJob, EventRecord, LocationState, Memory,
    ModelCall, OutboxRecord, Run,
)
from app.infrastructure.postgres.repositories import RunNotFound, event_from_record, receipt_from_record

logger = logging.getLogger(__name__)


class ResourceNotFound(LookupError):
    pass


def summary(run: Run) -> RunSummary:
    config = run.config_snapshot if isinstance(run.config_snapshot, dict) else {}
    raw_version = config.get("schema_version")
    schema_version = raw_version if isinstance(raw_version, int) and raw_version > 0 else 1
    simulation_mode = config.get("simulation_mode", "rule")
    if simulation_mode not in ("rule", "hybrid"):
        simulation_mode = "rule"
    agents = config.get("agents")
    agent_count = len(agents) if isinstance(agents, list) else 0
    map_id = config.get("map_id") if schema_version == 3 and isinstance(config.get("map_id"), str) else None
    return RunSummary(
        run_id=run.run_id,
        experiment_id=run.experiment_id,
        name=str(config.get("name", run.run_id)),
        status=run.status,
        sim_time_ms=run.sim_time_ms,
        last_seq=run.last_seq,
        schema_version=schema_version,
        map_id=map_id,
        simulation_mode=simulation_mode,
        agent_count=agent_count,
        model_requests_used=run.model_requests_used,
        max_model_requests=run.max_model_requests,
        created_at=run.created_at,
        updated_at=run.updated_at,
    )


def _xy(raw: dict | None) -> dict | None:
    if not isinstance(raw, dict) or "x" not in raw or "y" not in raw:
        return None
    return {"x": raw["x"], "y": raw["y"]}


def location_position(location: LocationState | None, locations: dict[str, dict]) -> dict | None:
    if location is None:
        return None
    return _xy(location.state.get("position") or locations.get(location.location_id, {}).get("position"))


def _active_chatting_with(row: AgentState, sim_time_ms: int) -> str | None:
    active_conv = row.state.get("active_conversation") if isinstance(row.state, dict) else None
    if isinstance(active_conv, dict):
        if row.action_type == "TALK" and row.action_payload.get("conversation_id") == active_conv.get("conversation_id"):
            return active_conv.get("partner_agent_id")
        if sim_time_ms < active_conv.get("locked_until_ms", 0):
            return active_conv.get("partner_agent_id")
        return None
    return row.state.get("chatting_with") if isinstance(row.state, dict) else None


def _pending_schedule_views(
    row: AgentState,
    profile: dict,
    location_configs: dict[str, dict],
) -> tuple[AgentScheduleView, ...]:
    completed = set(row.plan.get("completed_schedule_ids", []))
    completed.update(row.plan.get("superseded_schedule_ids", []))
    raw_source = (
        row.plan["dynamic_schedule"]
        if isinstance(row.plan.get("dynamic_schedule"), list)
        else profile.get("schedule", [])
    )
    items: list[dict] = []
    for entry in raw_source:
        if not isinstance(entry, dict):
            continue
        sid = entry.get("schedule_id")
        if not isinstance(sid, str) or not sid or sid in completed:
            continue
        items.append(normalize_schedule_item(entry))
    items.sort(key=lambda item: (item["at_sim_time_ms"], item["schedule_id"]))
    return tuple(
        AgentScheduleView(
            schedule_id=item["schedule_id"],
            at_sim_time_ms=item["at_sim_time_ms"],
            target_location_id=item["target_location_id"],
            target_location_name=location_configs.get(item["target_location_id"], {}).get("name"),
            description=item["description"],
            priority=item["priority"],
            source=item["source"],
        )
        for item in items
    )


def agent_view(row: AgentState, profile: dict, location: LocationState | None,
               location_configs: dict[str, dict], sim_time_ms: int, *, rule_enabled: bool,
               campus: bool = False) -> AgentView:
    raw_pos = row.position or None
    position = _xy(raw_pos) or location_position(location, location_configs)
    arena_id = (raw_pos.get("arena_id") if isinstance(raw_pos, dict) else None) or (
        location.state.get("arena_id") if location and isinstance(location.state, dict) else None
    )
    action = None
    current_goal = None
    emoji = None
    activity_description = None
    if rule_enabled:
        pending_schedules = _pending_schedule_views(row, profile, location_configs)
        if pending_schedules:
            current_goal = pending_schedules[0].target_location_id
        if row.action_id is not None and row.action_type == "MOVE":
            action = {
                "action_id": row.action_id, "type": row.action_type,
                "from_location_id": row.action_payload["from_location_id"],
                "to_location_id": row.action_payload["to_location_id"],
                "segments": row.action_payload["segments"],
                "started_at_ms": row.action_started_at_ms, "ends_at_ms": row.action_ends_at_ms,
                "replaces_action_id": row.action_payload.get("replaces_action_id"),
            }
            current_goal = action["to_location_id"]
            position = _xy(action_position(action, sim_time_ms))
            emoji = row.action_payload.get("emoji")
        elif row.action_id is not None and row.action_type in ("TALK", "WAIT", "JOIN_ACTIVITY"):
            emoji = row.action_payload.get("emoji")
            activity_description = row.action_payload.get("description")
            if arena_id is None:
                arena_id = row.action_payload.get("arena_id")
    tier = profile.get("tier", "core")
    if tier not in ("core", "background", "player"):
        tier = "core"
    return AgentView(
        **routine_view(row),
        **current_identity(row, sim_time_ms),
        decision_status=committed_status(row.plan, campus=campus),
        agent_id=row.agent_id, name=profile.get("name", row.agent_id),
        location_id=row.location_id, location_name=location.name if location else None,
        position=position, current_goal=current_goal, action=action,
        plan_version=row.plan_version, last_decision=row.plan.get("last_decision") if rule_enabled else None,
        sprite_key=profile.get("sprite_key", "default"),
        tier=tier,
        arena_id=arena_id,
        emoji=emoji,
        activity_description=activity_description,
        chatting_with=_active_chatting_with(row, sim_time_ms) if rule_enabled else None,
    )


def _location_view(row: LocationState, location_configs: dict[str, dict]) -> LocationView:
    state = row.state if isinstance(row.state, dict) else {}
    raw_notes = state.get("notes") or ()
    notes = tuple(LocationNoteView.model_validate(item) for item in raw_notes)
    return LocationView(
        location_id=row.location_id,
        name=row.name,
        is_open=row.is_open,
        position=location_position(row, location_configs),
        sector_id=state.get("sector_id"),
        arena_id=state.get("arena_id"),
        object_name=state.get("object_name"),
        notes=notes,
    )


class PostgresWorkbenchQueries:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        decisions: DecisionSummaries | None = None,
        *,
        redis: Redis | None = None,
        event_stream: str = "campus:events",
    ) -> None:
        self.sessions = sessions
        self.decisions = decisions
        self.redis = redis
        self.event_stream = event_stream

    async def _run(self, session: AsyncSession, run_id: str, *, consistent: bool = False) -> Run:
        if consistent:
            # World writers hold the exclusive lock on this row until commit.
            run = await session.scalar(select(Run).where(Run.run_id == run_id).with_for_update(read=True))
        else:
            run = await session.get(Run, run_id)
        if run is None:
            raise RunNotFound(run_id)
        return run

    async def list_runs(
        self,
        *,
        status: RunStatus | None = None,
        simulation_mode: Literal["rule", "hybrid"] | None = None,
        map_id: str | None = None,
        q: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> RunList:
        filters = []
        if status is not None:
            status_value = status.value if isinstance(status, RunStatus) else str(status)
            filters.append(Run.status == status_value)
        if simulation_mode is not None:
            mode_expr = func.coalesce(Run.config_snapshot["simulation_mode"].astext, "rule")
            filters.append(mode_expr == simulation_mode)
        if map_id is not None and map_id.strip():
            filters.append(Run.config_snapshot["map_id"].astext == map_id.strip())
        if q is not None and q.strip():
            pattern = f"%{q.strip()}%"
            filters.append(
                or_(
                    Run.run_id.ilike(pattern),
                    Run.config_snapshot["name"].astext.ilike(pattern),
                )
            )

        async with self.sessions() as session:
            total_stmt = select(func.count(Run.run_id))
            list_stmt = select(Run)
            if filters:
                total_stmt = total_stmt.where(*filters)
                list_stmt = list_stmt.where(*filters)
            total = int(await session.scalar(total_stmt) or 0)
            runs = (
                await session.scalars(
                    list_stmt.order_by(Run.created_at.desc(), Run.run_id.asc())
                    .offset(offset)
                    .limit(limit)
                )
            ).all()
            return RunList(items=tuple(summary(run) for run in runs), total=total)

    async def state(self, run_id: str) -> RunView:
        async with self.sessions() as session, session.begin():
            run = await self._run(session, run_id, consistent=True)
            sample_time = datetime.now(timezone.utc)
            activity_rows = (await session.scalars(select(Activity).where(Activity.run_id == run_id)
                              .order_by(Activity.starts_at_ms, Activity.activity_id))).all()
            locations = (await session.scalars(select(LocationState).where(
                LocationState.run_id == run_id,
            ).order_by(LocationState.location_id))).all()
            agents = (await session.scalars(select(AgentState).where(
                AgentState.run_id == run_id,
            ).order_by(AgentState.agent_id))).all()
            by_location_id = {location.location_id: location for location in locations}
            config = run.config_snapshot
            location_configs = {location["location_id"]: location for location in config.get("locations", [])}
            profiles = {agent["agent_id"]: agent for agent in config.get("agents", [])}
            schema_version = config.get("schema_version")
            rule_enabled = schema_version in (2, 3)
            simulation_mode = config.get("simulation_mode", "rule")
            if simulation_mode not in ("rule", "hybrid"):
                simulation_mode = "rule"
            budget = (
                RunBudgetView(
                    used=run.model_requests_used,
                    reserved=run.model_requests_reserved,
                    max=run.max_model_requests,
                )
                if schema_version == 3
                else None
            )
            options = settings_for(config)
            objects = load_objects(run.world_objects) if run.world_objects else {}
            view = RunView(
                player=player_view(config, agents, objects, run.sim_time_ms),
                object_settings=options if options.enabled else None,
                # Keep any pre-settings developer snapshots inspectable read-only.
                world_objects=object_views(objects) if objects else (),
                campus_clock=clock_for(config),
                campus_time=clock.format(run.sim_time_ms) if (clock := clock_for(config)) else None,
                **summary(run).model_dump(),
                run_epoch=run.run_epoch, sampled_at=sample_time, recovery_reason=run.recovery_reason,
                routes=config.get("routes", []) if rule_enabled else (),
                activities=([activity_view(config, act, agents, run.sim_time_ms) for act in activity_rows]
                            or config.get("activities", [])) if rule_enabled else (),
                budget=budget,
                locations=tuple(_location_view(row, location_configs) for row in locations),
                agents=tuple(agent_view(
                    row, profiles.get(row.agent_id, {}), by_location_id.get(row.location_id),
                    location_configs, run.sim_time_ms, rule_enabled=rule_enabled, campus=bool(config.get("campus_clock")),
                ) for row in agents),
            )
        # Task status may arrive slightly later. It does not change the world sample.
        if rule_enabled and self.decisions is not None:
            rule_status, agent_statuses = await self.decisions.run_summaries(run_id)
            views = tuple(agent.model_copy(update={"decision_status": agent_statuses.get(
                agent.agent_id, agent.decision_status)}) for agent in view.agents)
            view = view.model_copy(update={"agents": views, "rule_status": rule_status})
        return view

    async def events(self, run_id: str, after_seq: int, limit: int, *, activity_id: str | None = None,
                     public_speech: bool = False, to_seq: int | None = None) -> EventPage:
        async with self.sessions() as session:
            await self._run(session, run_id)
            filters = []
            if to_seq is not None:
                filters.append(EventRecord.seq <= to_seq)
            if public_speech:
                filters.append(EventRecord.payload.has_key("public_speech"))
            if activity_id:
                filters.append(or_(EventRecord.payload["activity_id"].astext == activity_id,
                                   EventRecord.payload["experience"]["activity_id"].astext == activity_id))
            records = (await session.scalars(select(EventRecord).where(
                EventRecord.run_id == run_id, EventRecord.seq > after_seq, *filters,
            ).order_by(EventRecord.seq).limit(limit + 1))).all()
            items = tuple(event_from_record(row) for row in records[:limit])
            return EventPage(items=items, next_seq=items[-1].seq if items else after_seq, has_more=len(records) > limit)

    async def receipt(self, run_id: str, command_id: str) -> CommandReceipt:
        async with self.sessions() as session:
            await self._run(session, run_id)
            record = await session.get(CommandRecord, command_id)
            if record is None or record.run_id != run_id:
                raise ResourceNotFound("command")
            return await receipt_from_record(session, record)

    async def agent(self, run_id: str, agent_id: str) -> AgentDetail:
        async with self.sessions() as session, session.begin():
            run = await self._run(session, run_id, consistent=True)
            state = await session.get(AgentState, (run_id, agent_id))
            if state is None:
                raise ResourceNotFound("agent")
            location = await session.get(LocationState, (run_id, state.location_id)) if state.location_id else None
            config = run.config_snapshot
            profile = next((a for a in config.get("agents", []) if a["agent_id"] == agent_id), {})
            location_configs = {item["location_id"]: item for item in config.get("locations", [])}
            rule_enabled = config.get("schema_version") in (2, 3)
            actor = agent_view(state, profile, location, location_configs, run.sim_time_ms,
                               rule_enabled=rule_enabled, campus=bool(config.get("campus_clock")))
            memories = (await session.scalars(select(Memory).where(
                Memory.run_id == run_id, Memory.agent_id == agent_id,
            ).join(EventRecord, EventRecord.event_id == Memory.source_event_id).order_by(
                EventRecord.seq.desc(), Memory.memory_id,
            ).limit(100))).all()
            schedule_views = _pending_schedule_views(state, profile, location_configs) if rule_enabled else ()
            view = AgentDetail(
                **actor.model_dump(),
                memories=tuple(MemoryView(
                    memory_id=row.memory_id, source_event_id=row.source_event_id,
                    content=row.content, sim_time_ms=row.sim_time_ms,
                    importance=row.importance,
                ) for row in memories),
                schedule=schedule_views,
            )
        if rule_enabled and self.decisions is not None:
            status = await self.decisions.agent_status(run_id, agent_id)
            view = view.model_copy(update={"decision_status": status})
        return view

    async def _read_stream_metrics(self) -> tuple[tuple[StreamGroupMetricsView, ...], bool]:
        if self.redis is None:
            return (), False
        try:
            raw_groups = await self.redis.xinfo_groups(self.event_stream)
        except ResponseError as exc:
            message = str(exc).lower()
            if "no such key" in message or "nogroup" in message:
                return (), True
            logger.warning("Redis XINFO GROUPS failed stream=%s error=%s", self.event_stream, exc)
            return (), False
        except Exception as exc:
            logger.warning("Redis stream metrics unavailable stream=%s error=%s", self.event_stream, exc)
            return (), False

        views: list[StreamGroupMetricsView] = []
        for entry in raw_groups:
            if not isinstance(entry, dict):
                continue
            raw_name = entry.get("name")
            if isinstance(raw_name, bytes):
                name = raw_name.decode("utf-8", errors="replace")
            elif isinstance(raw_name, str):
                name = raw_name
            else:
                continue
            raw_lag = entry.get("lag")
            lag = max(0, int(raw_lag)) if isinstance(raw_lag, int) and not isinstance(raw_lag, bool) else None
            views.append(StreamGroupMetricsView(
                name=name,
                consumers=max(0, int(entry.get("consumers") or 0)),
                pending=max(0, int(entry.get("pending") or 0)),
                lag=lag,
            ))
        views.sort(key=lambda item: item.name)
        return tuple(views), True

    async def metrics(self, run_id: str) -> RunMetricsView:
        sample_time = datetime.now(timezone.utc)
        async with self.sessions() as session:
            run = await self._run(session, run_id, consistent=False)
            config = run.config_snapshot or {}
            simulation_mode = config.get("simulation_mode", "rule")
            if simulation_mode not in ("rule", "hybrid"):
                simulation_mode = "rule"
            config_agents = config.get("agents") or ()
            core_count = sum(
                1 for item in config_agents
                if isinstance(item, dict) and item.get("tier", "core") == "core"
            )
            bg_count = sum(
                1 for item in config_agents
                if isinstance(item, dict) and item.get("tier") == "background"
            )

            agent_rows = (await session.execute(
                select(AgentState.action_type, AgentState.action_payload, AgentState.state)
                .where(AgentState.run_id == run_id)
            )).all()
            moving_agents = sum(1 for row in agent_rows if row.action_type == "MOVE")
            active_conv_ids: set[str] = set()
            for row in agent_rows:
                active_conv = row.state.get("active_conversation") if isinstance(row.state, dict) else None
                if not isinstance(active_conv, dict):
                    continue
                conv_id = active_conv.get("conversation_id")
                if not isinstance(conv_id, str) or not conv_id:
                    continue
                in_talk = (
                    row.action_type == "TALK"
                    and isinstance(row.action_payload, dict)
                    and row.action_payload.get("conversation_id") == conv_id
                )
                within_lease = run.sim_time_ms < int(active_conv.get("locked_until_ms", 0))
                if in_talk or within_lease:
                    active_conv_ids.add(conv_id)

            call_counts_rows = (await session.execute(
                select(ModelCall.request_status, func.count(ModelCall.call_id))
                .where(ModelCall.run_id == run_id)
                .group_by(ModelCall.request_status)
            )).all()
            call_counts = {str(status): int(count) for status, count in call_counts_rows}

            call_stats = (await session.execute(
                select(
                    func.count(ModelCall.call_id).filter(invalid_output_filter()),
                    func.avg(ModelCall.latency_ms),
                    func.percentile_cont(0.95).within_group(ModelCall.latency_ms),
                    func.coalesce(func.sum(ModelCall.input_tokens), 0),
                    func.coalesce(func.sum(ModelCall.output_tokens), 0),
                )
                .where(ModelCall.run_id == run_id)
            )).one()
            invalid_output_count = int(call_stats[0] or 0)
            avg_latency = round(float(call_stats[1]), 1) if call_stats[1] is not None else None
            p95_latency = round(float(call_stats[2]), 1) if call_stats[2] is not None else None
            total_in_tokens = max(0, int(call_stats[3] or 0))
            total_out_tokens = max(0, int(call_stats[4] or 0))

            job_status_rows = (await session.execute(
                select(DecisionJob.status, func.count(DecisionJob.job_id))
                .where(DecisionJob.run_id == run_id)
                .group_by(DecisionJob.status)
            )).all()
            job_counts = {str(status): int(count) for status, count in job_status_rows}

            proposal_source = DecisionJob.result["proposal"]["source"].astext
            model_allowed_text = DecisionJob.input_context["context"]["model_allowed"].astext
            decision_breakdown = (await session.execute(
                select(
                    func.coalesce(func.sum(case((proposal_source == "model", 1), else_=0)), 0),
                    func.coalesce(func.sum(case((proposal_source == "rule", 1), else_=0)), 0),
                    func.coalesce(
                        func.sum(case(((proposal_source == "rule") & (model_allowed_text == "true"), 1), else_=0)),
                        0,
                    ),
                )
                .where(DecisionJob.run_id == run_id, DecisionJob.status == "completed")
            )).one()

            rejected_proposals = int(await session.scalar(rejected_count(run_id)) or 0)

            outbox_unpublished = int(await session.scalar(
                select(func.count(OutboxRecord.outbox_id)).where(
                    OutboxRecord.run_id == run_id,
                    OutboxRecord.published_at.is_(None),
                )
            ) or 0)

            budget = RunBudgetView(
                used=run.model_requests_used,
                reserved=run.model_requests_reserved,
                max=run.max_model_requests,
            )
            run_status = run.status
            sim_time_ms = run.sim_time_ms
            last_seq = run.last_seq
            agent_count = len(agent_rows)

        streams, redis_available = await self._read_stream_metrics()
        return RunMetricsView(
            run_id=run_id,
            status=run_status,
            sim_time_ms=sim_time_ms,
            last_seq=last_seq,
            sampled_at=sample_time,
            simulation_mode=simulation_mode,
            agent_count=agent_count,
            core_agent_count=core_count,
            background_agent_count=bg_count,
            moving_agents=moving_agents,
            active_conversations=len(active_conv_ids),
            budget=budget,
            model_calls=ModelCallMetricsView(
                total=sum(call_counts.values()),
                succeeded=call_counts.get("succeeded", 0),
                failed=call_counts.get("failed", 0),
                timed_out=call_counts.get("timed_out", 0),
                cancelled=call_counts.get("cancelled", 0),
                running=call_counts.get("running", 0),
                invalid_output=invalid_output_count,
                avg_latency_ms=avg_latency,
                p95_latency_ms=p95_latency,
                total_input_tokens=total_in_tokens,
                total_output_tokens=total_out_tokens,
            ),
            decisions=DecisionMetricsView(
                model_decisions=int(decision_breakdown[0] or 0),
                rule_decisions=int(decision_breakdown[1] or 0),
                rule_fallbacks=int(decision_breakdown[2] or 0),
                pending_jobs=job_counts.get("pending", 0),
                running_jobs=job_counts.get("running", 0),
                completed_jobs=job_counts.get("completed", 0),
                failed_jobs=job_counts.get("failed", 0),
                cancelled_jobs=job_counts.get("cancelled", 0),
                rejected_proposals=rejected_proposals,
            ),
            outbox_unpublished=outbox_unpublished,
            streams=streams,
            redis_available=redis_available,
        )
