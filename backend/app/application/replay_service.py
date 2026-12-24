"""Zero-LLM read-only ReplayService built on WorldMemento + extensible ReplayProjector."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Protocol

from app.domain.world_objects import object_views, settings_for
from app.domain.campus_clock import clock_for, routine_view
from app.domain.activities import activity_view, current_identity
from app.application.workbench import (
    AgentDetail,
    AgentScheduleView,
    AgentView,
    EventPage,
    LocationNoteView,
    LocationView,
    MemoryView,
    ReplayMetaView,
    ReplayStateView,
    RunBudgetView,
    RunView,
    SnapshotCursorView,
    committed_status,
)
from app.domain.campus_world import CampusWorld, normalize_schedule_item
from app.domain.events import DomainEvent
from app.domain.memento import ReadOnlyView, ReplayReadView, WorldMemento
from app.domain.replay_projector import (
    DEFAULT_REPLAY_PROJECTOR,
    ReplayProjectorRegistry,
    ReplayWorldState,
)
from app.domain.run_states import RunStatus
from app.domain.world import AgentRuntime, LocationRuntime, World
from app.ports.repositories import EventStore, SnapshotStore


class ReplayRunHeaderLike(Protocol):
    @property
    def run_id(self) -> str: ...
    @property
    def experiment_id(self) -> str: ...
    @property
    def name(self) -> str: ...
    @property
    def status(self) -> str: ...
    @property
    def sim_time_ms(self) -> int: ...
    @property
    def last_seq(self) -> int: ...
    @property
    def run_epoch(self) -> int: ...
    @property
    def config_snapshot(self) -> dict[str, Any]: ...
    @property
    def max_model_requests(self) -> int: ...
    @property
    def model_requests_used(self) -> int: ...
    @property
    def model_requests_reserved(self) -> int: ...
    @property
    def recovery_reason(self) -> str | None: ...
    @property
    def created_at(self) -> datetime | None: ...
    @property
    def updated_at(self) -> datetime | None: ...


class ReplayDataSource(Protocol):
    async def load_run_header(self, run_id: str) -> ReplayRunHeaderLike: ...
    async def event_count(self, run_id: str, *, max_seq: int | None = None) -> int: ...
    async def resolve_seq_at_time(
        self, run_id: str, sim_time_ms: int, *, max_seq: int | None = None,
    ) -> int: ...
    async def events_between(
        self, run_id: str, from_seq: int, to_seq: int,
    ) -> tuple[DomainEvent, ...]: ...
    async def events_page(
        self, run_id: str, *, after_seq: int, limit: int, to_seq: int | None = None,
    ) -> EventPage: ...
    async def load_nearest_snapshot(self, run_id: str, seq: int) -> WorldMemento | None: ...
    async def list_snapshot_cursors(self, run_id: str) -> tuple[tuple[int, int], ...]: ...
    async def memories_until_seq(
        self, run_id: str, agent_id: str, at_seq: int, *, limit: int = 100,
    ) -> tuple[MemoryView, ...]: ...


class ReplayAgentNotFound(LookupError):
    """The requested agent does not exist in the replayed run."""


def _xy(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or "x" not in raw or "y" not in raw:
        return None
    return {"x": raw["x"], "y": raw["y"]}


def _active_chatting_with(agent: AgentRuntime, sim_time_ms: int) -> str | None:
    active_conv = agent.state.get("active_conversation") if isinstance(agent.state, dict) else None
    if isinstance(active_conv, dict):
        if (
            agent.action_type == "TALK"
            and agent.action_payload.get("conversation_id") == active_conv.get("conversation_id")
        ):
            partner = active_conv.get("partner_agent_id")
            return partner if isinstance(partner, str) else None
        if sim_time_ms < int(active_conv.get("locked_until_ms", 0)):
            partner = active_conv.get("partner_agent_id")
            return partner if isinstance(partner, str) else None
        return None
    chatting = agent.state.get("chatting_with") if isinstance(agent.state, dict) else None
    return chatting if isinstance(chatting, str) else None


def _pending_schedule_views(
    agent: AgentRuntime,
    profile: dict[str, Any],
    location_configs: dict[str, dict[str, Any]],
) -> tuple[AgentScheduleView, ...]:
    completed = set(agent.plan.get("completed_schedule_ids", []))
    completed.update(agent.plan.get("superseded_schedule_ids", []))
    raw_source = (
        agent.plan["dynamic_schedule"]
        if isinstance(agent.plan.get("dynamic_schedule"), list)
        else profile.get("schedule", [])
    )
    items: list[dict[str, Any]] = []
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


def _location_view(
    loc: LocationRuntime,
    loc_cfg: dict[str, Any],
) -> LocationView:
    state = loc.state if isinstance(loc.state, dict) else {}
    raw_notes = state.get("notes") or ()
    notes = tuple(LocationNoteView.model_validate(item) for item in raw_notes)
    pos = _xy(state.get("position")) or _xy(loc.position) or _xy(loc_cfg.get("position"))
    return LocationView(
        location_id=loc.location_id,
        name=str(loc_cfg.get("name", loc.location_id)),
        is_open=loc.is_open,
        position=pos,
        sector_id=state.get("sector_id"),
        arena_id=state.get("arena_id"),
        object_name=state.get("object_name"),
        notes=notes,
    )


def _agent_view(
    state: ReplayWorldState,
    agent: AgentRuntime,
    profile: dict[str, Any],
    location_configs: dict[str, dict[str, Any]],
    target_sim_time_ms: int,
    *,
    rule_enabled: bool,
) -> AgentView:
    loc = state.locations.get(agent.location_id) if agent.location_id else None
    loc_cfg = location_configs.get(agent.location_id, {}) if agent.location_id else {}
    raw_pos = state.position_at(agent.agent_id, target_sim_time_ms)
    position = _xy(raw_pos) or (_xy(loc.position) if loc else None) or _xy(loc_cfg.get("position"))
    arena_id = raw_pos.get("arena_id") if isinstance(raw_pos, dict) else None
    if arena_id is None and loc is not None and isinstance(loc.state, dict):
        arena_id = loc.state.get("arena_id")

    action = None
    current_goal = None
    emoji = None
    activity_description = None
    if rule_enabled:
        pending_schedules = _pending_schedule_views(agent, profile, location_configs)
        if pending_schedules:
            current_goal = pending_schedules[0].target_location_id
        if agent.action_id is not None and agent.action_type == "MOVE":
            action = {
                "action_id": agent.action_id,
                "type": agent.action_type,
                "from_location_id": agent.action_payload["from_location_id"],
                "to_location_id": agent.action_payload["to_location_id"],
                "segments": agent.action_payload["segments"],
                "started_at_ms": agent.action_started_at_ms,
                "ends_at_ms": agent.action_ends_at_ms,
                "replaces_action_id": agent.action_payload.get("replaces_action_id"),
            }
            current_goal = action["to_location_id"]
            emoji = agent.action_payload.get("emoji")
        elif agent.action_id is not None and agent.action_type in ("TALK", "WAIT", "JOIN_ACTIVITY"):
            emoji = agent.action_payload.get("emoji")
            if agent.action_type != "TALK":
                activity_description = agent.action_payload.get("description")
            if arena_id is None:
                arena_id = agent.action_payload.get("arena_id")

    tier = profile.get("tier", "core")
    if tier not in ("core", "background", "player"):
        tier = "core"
    return AgentView(
        **routine_view(agent),
        **current_identity(agent, target_sim_time_ms),
        decision_status=committed_status(agent.plan, campus=bool(state.config_snapshot.get("campus_clock"))),
        agent_id=agent.agent_id,
        name=str(profile.get("name", agent.agent_id)),
        location_id=agent.location_id,
        location_name=str(loc_cfg.get("name", agent.location_id)) if agent.location_id else None,
        position=position,
        current_goal=current_goal,
        action=action,
        plan_version=agent.plan_version,
        last_decision=agent.plan.get("last_decision") if rule_enabled else None,
        sprite_key=str(profile.get("sprite_key", "default")),
        tier=tier,
        arena_id=arena_id,
        emoji=emoji,
        activity_description=activity_description,
        chatting_with=_active_chatting_with(agent, target_sim_time_ms) if rule_enabled else None,
    )


def project_state_to_run_view(
    header: ReplayRunHeaderLike,
    state: ReplayWorldState,
    *,
    target_sim_time_ms: int,
    sampled_at: datetime | None = None,
) -> RunView:
    config = header.config_snapshot
    raw_version = config.get("schema_version")
    schema_version = raw_version if isinstance(raw_version, int) and raw_version > 0 else 1
    rule_enabled = schema_version in (2, 3)
    sim_mode = config.get("simulation_mode", "rule")
    if sim_mode not in ("rule", "hybrid"):
        sim_mode = "rule"
    location_configs = {
        loc["location_id"]: loc
        for loc in config.get("locations", ())
        if isinstance(loc, dict) and isinstance(loc.get("location_id"), str)
    }
    profiles = {
        agent["agent_id"]: agent
        for agent in config.get("agents", ())
        if isinstance(agent, dict) and isinstance(agent.get("agent_id"), str)
    }
    budget = (
        RunBudgetView(
            used=header.model_requests_used,
            reserved=header.model_requests_reserved,
            max=header.max_model_requests,
        )
        if schema_version == 3
        else None
    )
    locations = tuple(
        _location_view(state.locations[lid], location_configs.get(lid, {}))
        for lid in sorted(state.locations)
    )
    agents = tuple(
        _agent_view(
            state,
            state.agents[aid],
            profiles.get(aid, {}),
            location_configs,
            target_sim_time_ms,
            rule_enabled=rule_enabled,
        )
        for aid in sorted(state.agents)
    )
    activities_cfg = [
        activity_view(config, act, state.agents.values(), target_sim_time_ms)
        for act in sorted(state.activities.values(), key=lambda item: (item.starts_at_ms, item.activity_id))
    ]
    return RunView(
        object_settings=settings_for(config) if config.get("world_objects") else None,
        world_objects=object_views(state.world_objects),
        replay_schedules={
            a["agent_id"]: [item.model_dump() for item in _pending_schedule_views(
                state.agents[a["agent_id"]], a, location_configs
            )] for a in config["agents"]
        } if clock_for(config) else None,
        campus_clock=clock_for(config),
        campus_time=clock.format(target_sim_time_ms) if (clock := clock_for(config)) else None,
        run_id=header.run_id,
        experiment_id=header.experiment_id,
        name=header.name,
        status=state.status,
        sim_time_ms=target_sim_time_ms,
        last_seq=state.last_seq,
        schema_version=schema_version,
        map_id=config.get("map_id") if schema_version == 3 else None,
        simulation_mode=sim_mode,
        agent_count=len(agents),
        model_requests_used=header.model_requests_used,
        max_model_requests=header.max_model_requests,
        created_at=header.created_at,
        updated_at=header.updated_at,
        run_epoch=state.run_epoch,
        sampled_at=sampled_at or datetime.now(timezone.utc),
        recovery_reason=state.recovery_reason,
        routes=config.get("routes", ()) if rule_enabled else (),
        activities=activities_cfg if rule_enabled else (),
        budget=budget,
        locations=locations,
        agents=agents,
    )


class ReplayService:
    """Pure read-only caretaker: reconstructs historical views with 0 world locks & 0 LLM calls."""

    def __init__(
        self,
        snapshots: SnapshotStore | None = None,
        events: EventStore | None = None,
        world_type: type[World] = CampusWorld,
        *,
        source: ReplayDataSource | None = None,
        projector: ReplayProjectorRegistry | None = None,
    ) -> None:
        self.snapshots = snapshots
        self.events = events
        self.world_type = world_type
        self.source = source
        self.projector = projector or DEFAULT_REPLAY_PROJECTOR

    @classmethod
    def from_source(
        cls,
        source: ReplayDataSource,
        *,
        projector: ReplayProjectorRegistry | None = None,
    ) -> ReplayService:
        return cls(snapshots=None, events=None, world_type=CampusWorld, source=source, projector=projector)

    async def _reconstruct(
        self,
        run_id: str,
        *,
        seq: int | None = None,
        sim_time_ms: int | None = None,
    ) -> tuple[ReplayRunHeaderLike, ReplayWorldState, int, int | None]:
        if self.source is None:
            raise RuntimeError("ReplayService requires a ReplayDataSource")
        header = await self.source.load_run_header(run_id)
        max_seq = header.last_seq
        if seq is not None:
            target_seq = max(0, min(seq, max_seq))
            if sim_time_ms is not None:
                target_seq = min(target_seq, await self.source.resolve_seq_at_time(
                    run_id, max(0, sim_time_ms), max_seq=max_seq,
                ))
        elif sim_time_ms is not None:
            target_seq = await self.source.resolve_seq_at_time(
                run_id, max(0, sim_time_ms), max_seq=max_seq,
            )
        else:
            target_seq = max_seq

        snapshot = await self.source.load_nearest_snapshot(run_id, target_seq)
        snapshot_seq_used: int | None = None
        if snapshot is not None:
            state = ReplayWorldState.from_memento(snapshot, header.config_snapshot)
            base_seq = snapshot.seq
            snapshot_seq_used = snapshot.seq
        else:
            state = ReplayWorldState.from_config_snapshot(run_id, header.config_snapshot)
            base_seq = 0

        if target_seq > base_seq:
            events = await self.source.events_between(run_id, base_seq, target_seq)
            for event in events:
                state.apply_event(event, self.projector)

        if sim_time_ms is not None:
            target_time_ms = max(0, min(sim_time_ms, max(header.sim_time_ms, state.sim_time_ms)))
        elif seq is None:
            target_time_ms = max(header.sim_time_ms, state.sim_time_ms)
        else:
            target_time_ms = state.sim_time_ms

        state.sim_time_ms = target_time_ms
        return header, state, target_time_ms, snapshot_seq_used

    async def state_at(self, run_id: str, seq: int) -> ReadOnlyView:
        if self.source is not None:
            _header, state, _target_time_ms, _snap_seq = await self._reconstruct(run_id, seq=seq)
            return ReplayReadView(state.to_memento())
        if self.snapshots is None or self.events is None:
            raise RuntimeError("ReplayService requires either source or (snapshots, events)")
        snapshot = await self.snapshots.load_nearest(run_id, seq)
        if snapshot is None:
            raise LookupError(f"No snapshot available for run {run_id} at seq <= {seq}")
        world = self.world_type.from_memento(snapshot, read_only=True)
        for event in await self.events.between(run_id, snapshot.seq, seq):
            world.apply_event(event)
        return ReplayReadView(world.create_memento())

    async def bootstrap(self, run_id: str) -> ReplayMetaView:
        if self.source is None:
            raise RuntimeError("ReplayService requires a ReplayDataSource")
        header = await self.source.load_run_header(run_id)
        cursors_raw = await self.source.list_snapshot_cursors(run_id)
        count = await self.source.event_count(run_id, max_seq=header.last_seq)
        initial_world = ReplayWorldState.from_config_snapshot(run_id, header.config_snapshot)
        initial_view = project_state_to_run_view(header, initial_world, target_sim_time_ms=0)
        raw_version = header.config_snapshot.get("schema_version")
        schema_version = raw_version if isinstance(raw_version, int) and raw_version > 0 else 1
        sim_mode = header.config_snapshot.get("simulation_mode", "rule")
        if sim_mode not in ("rule", "hybrid"):
            sim_mode = "rule"
        return ReplayMetaView(
            run_id=header.run_id,
            experiment_id=header.experiment_id,
            name=header.name,
            status=RunStatus(header.status),
            schema_version=schema_version,
            map_id=header.config_snapshot.get("map_id") if schema_version == 3 else None,
            simulation_mode=sim_mode,
            duration_ms=header.sim_time_ms,
            total_seq=header.last_seq,
            event_count=count,
            is_live_running=header.status == RunStatus.RUNNING.value,
            snapshot_cursors=tuple(
                SnapshotCursorView(seq=seq, sim_time_ms=sim_ms)
                for seq, sim_ms in cursors_raw
                if seq <= header.last_seq
            ),
            initial_state=initial_view,
        )

    async def view_at(
        self,
        run_id: str,
        *,
        seq: int | None = None,
        sim_time_ms: int | None = None,
    ) -> ReplayStateView:
        header, state, target_time_ms, snapshot_seq_used = await self._reconstruct(
            run_id, seq=seq, sim_time_ms=sim_time_ms,
        )
        run_view = project_state_to_run_view(header, state, target_sim_time_ms=target_time_ms)
        return ReplayStateView(
            run_id=header.run_id,
            seq=state.last_seq,
            sim_time_ms=target_time_ms,
            snapshot_seq_used=snapshot_seq_used,
            state=run_view,
        )

    async def events_page(
        self,
        run_id: str,
        *,
        after_seq: int = 0,
        limit: int = 1000,
        to_seq: int | None = None,
    ) -> EventPage:
        if self.source is None:
            raise RuntimeError("ReplayService requires a ReplayDataSource")
        return await self.source.events_page(run_id, after_seq=after_seq, limit=limit, to_seq=to_seq)

    async def agent_at(
        self,
        run_id: str,
        agent_id: str,
        *,
        at_seq: int,
        sim_time_ms: int | None = None,
    ) -> AgentDetail:
        if self.source is None:
            raise RuntimeError("ReplayService requires a ReplayDataSource")
        header, state, target_time_ms, _ = await self._reconstruct(
            run_id, seq=at_seq, sim_time_ms=sim_time_ms,
        )
        agent = state.agents.get(agent_id)
        if agent is None:
            raise ReplayAgentNotFound(agent_id)
        config = header.config_snapshot
        schema_version = config.get("schema_version")
        rule_enabled = schema_version in (2, 3)
        location_configs = {
            loc["location_id"]: loc
            for loc in config.get("locations", ())
            if isinstance(loc, dict) and isinstance(loc.get("location_id"), str)
        }
        profile = next(
            (
                item
                for item in config.get("agents", ())
                if isinstance(item, dict) and item.get("agent_id") == agent_id
            ),
            {},
        )
        actor = _agent_view(
            state,
            agent,
            profile,
            location_configs,
            target_time_ms,
            rule_enabled=rule_enabled,
        )
        memories = await self.source.memories_until_seq(run_id, agent_id, state.last_seq)
        schedule_views = _pending_schedule_views(agent, profile, location_configs) if rule_enabled else ()
        return AgentDetail(
            **actor.model_dump(),
            memories=tuple(m for m in memories if m.sim_time_ms <= target_time_ms),
            schedule=schedule_views,
        )
