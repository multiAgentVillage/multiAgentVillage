"""Domain-pure extensible event projector and memento codec for zero-LLM replay.

Strictly adheres to domain purity: zero FastAPI, SQLAlchemy, Redis, LLM, or
infrastructure imports. Future stages (Stage 6-10) can register handlers for
new event types without rewriting the replay engine.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any

from app.domain.world_objects import WorldObject, dump_objects, load_objects
from app.domain.world_objects.events import OBJECT_EVENTS, apply_object_event
from app.domain.events import DomainEvent, EventType
from app.domain.maps import (
    GridMapManifest,
    MapNotFoundError,
    assign_initial_agent_positions,
    load_map_manifest,
)
from app.domain.memento import (
    MEMENTO_SCHEMA_VERSION,
    WorldMemento,
    decode_memento_state,
    encode_memento_state,
)
from app.domain.movement import action_position
from app.domain.run_states import RunStatus
from app.domain.world import (
    ActivityRuntime,
    AgentRuntime,
    LocationRuntime,
    MAX_LOCATION_NOTES,
)

CONVERSATION_REPLY_GRACE_MS = 25000


def serialize_world_entities(
    *,
    run_id: str,
    status: RunStatus,
    sim_time_ms: int,
    run_epoch: int,
    last_seq: int,
    recovery_reason: str | None,
    has_started: bool,
    agents: Mapping[str, AgentRuntime],
    locations: Mapping[str, LocationRuntime],
    activities: Mapping[str, ActivityRuntime],
    world_objects: dict[str, WorldObject] | None = None,
) -> WorldMemento:
    """Encode authoritative runtime entities into a deterministic WorldMemento."""
    state: dict[str, Any] = {
        "run_id": run_id,
        "status": status.value,
        "sim_time_ms": sim_time_ms,
        "run_epoch": run_epoch,
        "last_seq": last_seq,
        "recovery_reason": recovery_reason,
        "has_started": has_started,
        "agents": [
            {
                "agent_id": agent.agent_id,
                "location_id": agent.location_id,
                "activity_id": agent.activity_id,
                "plan_version": agent.plan_version,
                "plan": deepcopy(agent.plan),
                "position": dict(agent.position),
                "action_id": agent.action_id,
                "action_type": agent.action_type,
                "action_payload": deepcopy(agent.action_payload),
                "action_started_at_ms": agent.action_started_at_ms,
                "action_ends_at_ms": agent.action_ends_at_ms,
                "state": deepcopy(agent.state),
            }
            for agent in (agents[aid] for aid in sorted(agents))
        ],
        "locations": [
            {
                "location_id": loc.location_id,
                "is_open": loc.is_open,
                "resource_version": loc.resource_version,
                "position": dict(loc.position),
                "state": deepcopy(loc.state),
            }
            for loc in (locations[lid] for lid in sorted(locations))
        ],
        "activities": [
            {
                "activity_id": act.activity_id,
                "location_id": act.location_id,
                "name": act.name,
                "starts_at_ms": act.starts_at_ms,
                "ends_at_ms": act.ends_at_ms,
                "status": act.status,
                "resource_version": act.resource_version,
                "participants": list(act.participants),
                "state": deepcopy(act.state),
            }
            for act in (activities[acid] for acid in sorted(activities))
        ],
    }
    if world_objects:
        state["world_objects"] = dump_objects(world_objects)
    encoded, digest = encode_memento_state(state)
    return WorldMemento(
        run_id=run_id,
        seq=last_seq,
        sim_time_ms=sim_time_ms,
        schema_version=MEMENTO_SCHEMA_VERSION,
        state_hash=digest,
        _opaque_state_json=encoded,
    )


def deserialize_world_entities(memento: WorldMemento) -> dict[str, Any]:
    """Decode a WorldMemento into reconstructed runtime entity collections."""
    raw = decode_memento_state(memento)
    agents: dict[str, AgentRuntime] = {}
    for entry in raw.get("agents", ()):
        if not isinstance(entry, dict) or not isinstance(entry.get("agent_id"), str):
            continue
        aid = entry["agent_id"]
        agents[aid] = AgentRuntime(
            agent_id=aid,
            location_id=entry.get("location_id"),
            activity_id=entry.get("activity_id"),
            plan_version=int(entry.get("plan_version", 0)),
            plan=deepcopy(entry.get("plan") or {}),
            position=dict(entry.get("position") or {}),
            action_id=entry.get("action_id"),
            action_type=entry.get("action_type"),
            action_payload=deepcopy(entry.get("action_payload") or {}),
            action_started_at_ms=entry.get("action_started_at_ms"),
            action_ends_at_ms=entry.get("action_ends_at_ms"),
            state=deepcopy(entry.get("state") or {}),
        )

    locations: dict[str, LocationRuntime] = {}
    for entry in raw.get("locations", ()):
        if not isinstance(entry, dict) or not isinstance(entry.get("location_id"), str):
            continue
        lid = entry["location_id"]
        locations[lid] = LocationRuntime(
            location_id=lid,
            is_open=bool(entry.get("is_open", True)),
            resource_version=int(entry.get("resource_version", 0)),
            position=dict(entry.get("position") or {}),
            state=deepcopy(entry.get("state") or {}),
        )

    activities: dict[str, ActivityRuntime] = {}
    for entry in raw.get("activities", ()):
        if not isinstance(entry, dict) or not isinstance(entry.get("activity_id"), str):
            continue
        acid = entry["activity_id"]
        activities[acid] = ActivityRuntime(
            activity_id=acid,
            location_id=str(entry.get("location_id", "")),
            name=str(entry.get("name", acid)),
            starts_at_ms=int(entry.get("starts_at_ms", 0)),
            ends_at_ms=int(entry.get("ends_at_ms", 0)),
            status=str(entry.get("status", "scheduled")),
            resource_version=int(entry.get("resource_version", 0)),
            participants=list(entry.get("participants") or []),
            state=deepcopy(entry.get("state") or {}),
        )

    return {
        "run_id": str(raw.get("run_id", memento.run_id)),
        "status": RunStatus(raw.get("status", RunStatus.DRAFT.value)),
        "sim_time_ms": int(raw.get("sim_time_ms", memento.sim_time_ms)),
        "run_epoch": int(raw.get("run_epoch", 0)),
        "last_seq": int(raw.get("last_seq", memento.seq)),
        "recovery_reason": raw.get("recovery_reason"),
        "has_started": bool(raw.get("has_started", False)),
        "agents": agents,
        "locations": locations,
        "activities": activities,
        "world_objects": load_objects(raw.get("world_objects")),
    }


@dataclass
class ReplayWorldState:
    """Read-only projection container rebuilt from config_snapshot/snapshots + events."""

    run_id: str
    status: RunStatus
    sim_time_ms: int
    run_epoch: int
    last_seq: int
    config_snapshot: dict[str, Any] = field(default_factory=dict)
    recovery_reason: str | None = None
    has_started: bool = False
    agents: dict[str, AgentRuntime] = field(default_factory=dict)
    locations: dict[str, LocationRuntime] = field(default_factory=dict)
    activities: dict[str, ActivityRuntime] = field(default_factory=dict)
    world_objects: dict[str, WorldObject] = field(default_factory=dict)
    _manifest_cache: GridMapManifest | None = field(default=None, init=False, repr=False)
    _manifest_loaded: bool = field(default=False, init=False, repr=False)

    @property
    def schema_version(self) -> int:
        raw = self.config_snapshot.get("schema_version")
        return raw if isinstance(raw, int) else 1

    def grid_manifest(self) -> GridMapManifest | None:
        if self._manifest_loaded:
            return self._manifest_cache
        self._manifest_loaded = True
        if self.schema_version != 3:
            return None
        map_id = self.config_snapshot.get("map_id")
        if not isinstance(map_id, str) or not map_id:
            return None
        try:
            self._manifest_cache = load_map_manifest(map_id)
        except MapNotFoundError:
            self._manifest_cache = None
        return self._manifest_cache

    def enrich_position(self, pos: Mapping[str, Any] | None) -> dict[str, Any]:
        if not isinstance(pos, Mapping) or "x" not in pos or "y" not in pos:
            return {}
        x, y = pos["x"], pos["y"]
        manifest = self.grid_manifest()
        if manifest is None:
            return {"x": x, "y": y}
        if "tile_x" in pos and "tile_y" in pos and "arena_id" in pos:
            return {
                "x": x,
                "y": y,
                "tile_x": pos["tile_x"],
                "tile_y": pos["tile_y"],
                "arena_id": pos["arena_id"],
            }
        return manifest.enrich_position(x, y)

    @classmethod
    def from_config_snapshot(
        cls,
        run_id: str,
        config_snapshot: Mapping[str, Any],
    ) -> ReplayWorldState:
        config = deepcopy(dict(config_snapshot))
        version = config.get("schema_version")
        schema_version = version if isinstance(version, int) else 1
        # Historical W1 demo runs start in RUNNING without a RunStarted event.
        initial_status = RunStatus.RUNNING if schema_version == 1 else RunStatus.DRAFT

        manifest: GridMapManifest | None = None
        spots = {}
        if schema_version == 3 and isinstance(config.get("map_id"), str):
            try:
                manifest = load_map_manifest(config["map_id"])
                spots = manifest.spot_map()
            except MapNotFoundError:
                manifest = None

        locations: dict[str, LocationRuntime] = {}
        agent_positions: dict[str, dict[str, Any]] = {}
        for loc in config.get("locations", ()):
            if not isinstance(loc, dict) or not isinstance(loc.get("location_id"), str):
                continue
            lid = loc["location_id"]
            if schema_version == 3 and lid in spots:
                spot = spots[lid]
                pos_dict = {"x": spot.position.x, "y": spot.position.y}
                tile_dict = {"x": spot.tile.x, "y": spot.tile.y}
                locations[lid] = LocationRuntime(
                    location_id=lid,
                    is_open=True,
                    resource_version=0,
                    position=pos_dict,
                    state={
                        "position": pos_dict,
                        "tile": tile_dict,
                        "sector_id": spot.sector_id,
                        "arena_id": spot.arena_id,
                        "object_name": spot.object_name,
                        "notes": [],
                    },
                )
                agent_positions[lid] = {
                    "x": spot.position.x,
                    "y": spot.position.y,
                    "tile_x": spot.tile.x,
                    "tile_y": spot.tile.y,
                    "arena_id": spot.arena_id,
                }
            else:
                raw_pos = loc.get("position")
                pos_dict = (
                    {"x": raw_pos["x"], "y": raw_pos["y"]}
                    if isinstance(raw_pos, dict) and "x" in raw_pos and "y" in raw_pos
                    else {}
                )
                locations[lid] = LocationRuntime(
                    location_id=lid,
                    is_open=True,
                    resource_version=0,
                    position=dict(pos_dict),
                    state={"position": dict(pos_dict), "notes": []} if schema_version == 3 else {"position": dict(pos_dict)},
                )
                agent_positions[lid] = dict(pos_dict)

        activities: dict[str, ActivityRuntime] = {}
        for act in config.get("activities", ()):
            if not isinstance(act, dict) or not isinstance(act.get("activity_id"), str):
                continue
            acid = act["activity_id"]
            activities[acid] = ActivityRuntime(
                activity_id=acid,
                location_id=str(act.get("location_id", "")),
                name=str(act.get("name", acid)),
                starts_at_ms=int(act.get("starts_at_ms", 0)),
                ends_at_ms=int(act.get("ends_at_ms", 0)),
                status="scheduled",
                resource_version=0,
                participants=[],
                state={},
            )

        initial_agent_positions = (
            assign_initial_agent_positions(manifest, config.get("agents", ()))
            if manifest is not None
            else {}
        )
        agents: dict[str, AgentRuntime] = {}
        for agent in config.get("agents", ()):
            if not isinstance(agent, dict) or not isinstance(agent.get("agent_id"), str):
                continue
            aid = agent["agent_id"]
            init_loc = agent.get("initial_location_id") or agent.get("location_id")
            pos = (
                deepcopy(initial_agent_positions[aid])
                if aid in initial_agent_positions
                else (deepcopy(agent_positions.get(init_loc, {})) if isinstance(init_loc, str) else {})
            )
            agents[aid] = AgentRuntime(
                agent_id=aid,
                location_id=init_loc if isinstance(init_loc, str) else None,
                plan_version=0,
                plan={
                    "completed_schedule_ids": [],
                    "superseded_schedule_ids": [],
                    "next_evaluation_at_sim_time_ms": None,
                    "last_proposal_command_id": None,
                    "last_decision": None,
                },
                position=pos,
            )

        state = cls(
            run_id=run_id,
            status=initial_status,
            sim_time_ms=0,
            run_epoch=0,
            last_seq=0,
            config_snapshot=config,
            recovery_reason=None,
            has_started=schema_version == 1,
            agents=agents,
            locations=locations,
            activities=activities,
        )
        if manifest is not None:
            state._manifest_cache = manifest
            state._manifest_loaded = True
        return state

    @classmethod
    def from_memento(
        cls,
        memento: WorldMemento,
        config_snapshot: Mapping[str, Any],
    ) -> ReplayWorldState:
        decoded = deserialize_world_entities(memento)
        return cls(
            run_id=decoded["run_id"],
            status=decoded["status"],
            sim_time_ms=decoded["sim_time_ms"],
            run_epoch=decoded["run_epoch"],
            last_seq=decoded["last_seq"],
            config_snapshot=deepcopy(dict(config_snapshot)),
            recovery_reason=decoded["recovery_reason"],
            has_started=decoded["has_started"],
            agents=decoded["agents"],
            locations=decoded["locations"],
            activities=decoded["activities"],
            world_objects=decoded["world_objects"],
        )

    def to_memento(self) -> WorldMemento:
        return serialize_world_entities(
            run_id=self.run_id,
            status=self.status,
            sim_time_ms=self.sim_time_ms,
            run_epoch=self.run_epoch,
            last_seq=self.last_seq,
            recovery_reason=self.recovery_reason,
            has_started=self.has_started,
            agents=self.agents,
            locations=self.locations,
            activities=self.activities,
            world_objects=self.world_objects,
        )

    def position_at(self, agent_id: str, sim_time_ms: int) -> dict[str, Any]:
        agent = self.agents.get(agent_id)
        if agent is None:
            return {}
        if agent.action_id is not None and agent.action_type == "MOVE":
            current = agent.current_action()
            if current is not None:
                return self.enrich_position(action_position(current, sim_time_ms))
        if agent.position:
            return dict(agent.position)
        if agent.location_id and agent.location_id in self.locations:
            return self.enrich_position(self.locations[agent.location_id].position)
        return {}

    def apply_event(
        self,
        event: DomainEvent,
        projector: ReplayProjectorRegistry | None = None,
    ) -> None:
        (projector or DEFAULT_REPLAY_PROJECTOR).apply(self, event)
        facts = event.payload.get("activity_state")
        if facts and event.payload.get("activity_id") in self.activities:
            self.activities[event.payload["activity_id"]].state = dict(facts)


ReplayEventHandler = Callable[[ReplayWorldState, DomainEvent], None]


def _clear_agent_action(agent: AgentRuntime) -> None:
    agent.action_id = None
    agent.action_type = None
    agent.action_payload = {}
    agent.action_started_at_ms = None
    agent.action_ends_at_ms = None


def _release_pair_conversation(
    state: ReplayWorldState,
    agent_a: AgentRuntime | None,
    agent_b: AgentRuntime | None,
    *,
    conv_id: str | None = None,
) -> None:
    for actor in (agent_a, agent_b):
        if actor is None:
            continue
        active = actor.state.get("active_conversation")
        if conv_id is None or (isinstance(active, dict) and active.get("conversation_id") == conv_id):
            actor.state["active_conversation"] = None
            actor.state["chatting_with"] = None


def _append_replay_location_note(
    state: ReplayWorldState,
    location_id: str | None,
    author_agent_id: str,
    note_text: str | None,
    event: DomainEvent,
    *,
    note_id: str | None = None,
) -> None:
    if not isinstance(location_id, str) or location_id not in state.locations:
        return
    if not isinstance(note_text, str) or not note_text.strip():
        return
    loc = state.locations[location_id]
    notes = list(loc.state.get("notes") or [])
    resolved_note_id = (
        note_id.strip()
        if isinstance(note_id, str) and note_id.strip()
        else f"replay-note-{event.event_id}"
    )
    if any(isinstance(item, dict) and item.get("note_id") == resolved_note_id for item in notes):
        return
    notes.append({
        "note_id": resolved_note_id,
        "author_agent_id": author_agent_id,
        "text": note_text,
        "sim_time_ms": event.sim_time_ms,
    })
    loc.state = {**loc.state, "notes": notes[-MAX_LOCATION_NOTES:]}
    loc.resource_version += 1


def _handle_config_validated(state: ReplayWorldState, event: DomainEvent) -> None:
    raw = event.payload.get("status", RunStatus.READY.value)
    if isinstance(raw, str):
        state.status = RunStatus(raw)


def _handle_run_started(state: ReplayWorldState, event: DomainEvent) -> None:
    raw = event.payload.get("status", RunStatus.RUNNING.value)
    if isinstance(raw, str):
        state.status = RunStatus(raw)
    if isinstance(event.payload.get("run_epoch"), int):
        state.run_epoch = int(event.payload["run_epoch"])
    state.has_started = True
    state.recovery_reason = None


def _handle_run_paused(state: ReplayWorldState, event: DomainEvent) -> None:
    raw = event.payload.get("status", RunStatus.PAUSED.value)
    if isinstance(raw, str):
        state.status = RunStatus(raw)
    if isinstance(event.payload.get("run_epoch"), int):
        state.run_epoch = int(event.payload["run_epoch"])
    if event.payload.get("reason") == "restart_recovery":
        state.recovery_reason = "restart_recovery"


def _handle_run_resumed(state: ReplayWorldState, event: DomainEvent) -> None:
    raw = event.payload.get("status", RunStatus.RUNNING.value)
    if isinstance(raw, str):
        state.status = RunStatus(raw)
    if isinstance(event.payload.get("run_epoch"), int):
        state.run_epoch = int(event.payload["run_epoch"])
    state.has_started = True
    state.recovery_reason = None


def _handle_run_stopped(state: ReplayWorldState, event: DomainEvent) -> None:
    raw = event.payload.get("status", RunStatus.FINISHED.value)
    if isinstance(raw, str):
        state.status = RunStatus(raw)
    if isinstance(event.payload.get("run_epoch"), int):
        state.run_epoch = int(event.payload["run_epoch"])
    for agent in state.agents.values():
        _release_pair_conversation(state, agent, None)


def _handle_decision_recorded(state: ReplayWorldState, event: DomainEvent) -> None:
    payload = event.payload
    agent_id = payload.get("agent_id")
    if not isinstance(agent_id, str) or agent_id not in state.agents:
        return
    agent = state.agents[agent_id]
    decision: dict[str, Any] = {
        "source": payload.get("source", "rule"),
        "action": payload.get("action", "WAIT"),
        "target": payload.get("target"),
        "summary": payload.get("summary", ""),
        "memory_refs": list(payload.get("memory_refs") or ()),
    }
    for opt in ("emoji", "activity_description", "message"):
        if opt in payload:
            decision[opt] = payload[opt]
    agent.plan["last_decision"] = decision
    if "next_evaluation_at_sim_time_ms" in payload:
        agent.plan["next_evaluation_at_sim_time_ms"] = payload["next_evaluation_at_sim_time_ms"]
    # CampusWorld keeps the action and plan version on a same-target MOVE.
    continuing_move = (
        decision["action"] == "MOVE" and agent.action_type == "MOVE"
        and decision["source"] != "human"
        and decision["target"] == agent.action_payload.get("to_location_id")
    )
    if "host_reminders" in payload:
        agent.plan["host_reminders"] = list(payload["host_reminders"])
    if "plan_version" in payload:
        agent.plan_version = payload["plan_version"]
        agent.plan["wake_reasons"] = list(payload.get("wake_reasons", ()))
    elif not continuing_move:
        agent.plan_version += 1
    if delta := payload.get("schedule_delta"):
        initial = next((a["schedule"] for a in state.config_snapshot["agents"] if a["agent_id"] == agent_id), [])
        items = {i["schedule_id"]: i for i in agent.plan.get("dynamic_schedule", initial)}
        for sid in delta["remove"]:
            items.pop(sid, None)
        for item in delta["upsert"]:
            items[item["schedule_id"]] = dict(item)
        agent.plan["dynamic_schedule"] = sorted(items.values(), key=lambda i: (i["at_sim_time_ms"], i["schedule_id"]))
        for key in ("completed", "superseded"):
            target = agent.plan.setdefault(key + "_schedule_ids", [])
            target.extend(sid for sid in delta[key] if sid not in target)

    # Authoritative location_note capture (covers instant WAIT with duration_ms=None, timed WAIT, and JOIN_ACTIVITY).
    note_text = payload.get("location_note")
    if isinstance(note_text, str) and note_text.strip():
        note_loc = payload.get("location_note_location_id")
        resolved_loc = note_loc if isinstance(note_loc, str) and note_loc else agent.location_id
        raw_note_id = payload.get("location_note_id")
        _append_replay_location_note(
            state,
            resolved_loc,
            agent_id,
            note_text,
            event,
            note_id=raw_note_id if isinstance(raw_note_id, str) else None,
        )

    if "schedule_delta" in payload:
        return

    # Rule immediate WAIT at target location settles its due schedule item only once due.
    schedule_id = payload.get("schedule_id")
    if (
        payload.get("source") == "rule"
        and payload.get("action") == "WAIT"
        and isinstance(schedule_id, str)
    ):
        raw_schedules = (
            agent.plan["dynamic_schedule"]
            if isinstance(agent.plan.get("dynamic_schedule"), list)
            else next(
                (
                    item.get("schedule", [])
                    for item in state.config_snapshot.get("agents", [])
                    if isinstance(item, dict) and item.get("agent_id") == agent_id
                ),
                [],
            )
        )
        matched = next(
            (item for item in raw_schedules if isinstance(item, dict) and item.get("schedule_id") == schedule_id),
            None,
        )
        if (
            matched is not None
            and isinstance(matched.get("at_sim_time_ms"), int)
            and matched["at_sim_time_ms"] <= event.sim_time_ms
            and matched.get("target_location_id") == agent.location_id
        ):
            completed = agent.plan.setdefault("completed_schedule_ids", [])
            if schedule_id not in completed:
                completed.append(schedule_id)


def _handle_action_started(state: ReplayWorldState, event: DomainEvent) -> None:
    payload = event.payload.to_dict()
    agent_id = payload.get("agent_id")
    if not isinstance(agent_id, str) or agent_id not in state.agents:
        return
    agent = state.agents[agent_id]
    action_type = str(payload.get("type") or "MOVE")
    action_id = payload.get("action_id")
    started_at = payload.get("started_at_ms")
    ends_at = payload.get("ends_at_ms")

    agent.action_id = str(action_id) if action_id is not None else None
    agent.action_type = action_type
    agent.action_started_at_ms = int(started_at) if isinstance(started_at, int) else event.sim_time_ms
    agent.action_ends_at_ms = int(ends_at) if isinstance(ends_at, int) else None

    if action_type == "MOVE":
        action_payload: dict[str, Any] = {
            "from_location_id": payload.get("from_location_id"),
            "to_location_id": payload.get("to_location_id"),
            "segments": deepcopy(payload.get("segments") or []),
            "schedule_id": payload.get("schedule_id"),
        }
        if payload.get("replaces_action_id") is not None:
            action_payload["replaces_action_id"] = payload["replaces_action_id"]
        if payload.get("emoji") is not None:
            action_payload["emoji"] = payload["emoji"]
        agent.action_payload = action_payload
        return

    if action_type == "TALK":
        target_id = payload.get("target_agent_id")
        conv_id = payload.get("conversation_id")
        turn = int(payload.get("turn", 1)) if isinstance(payload.get("turn"), int) else 1
        ended = bool(payload.get("end_conversation", False))
        effective_end = agent.action_ends_at_ms if agent.action_ends_at_ms is not None else event.sim_time_ms + 4000
        locked_until = payload.get("locked_until_ms", effective_end if ended else effective_end + CONVERSATION_REPLY_GRACE_MS)
        agent.action_payload = {
            "target_agent_id": target_id,
            "conversation_id": conv_id,
            "turn": turn,
            "end_conversation": ended,
            "description": payload.get("description"),
            "emoji": payload.get("emoji"),
            "location_id": payload.get("location_id", agent.location_id),
            "arena_id": payload.get("arena_id"),
        }
        if isinstance(target_id, str):
            target_agent = state.agents.get(target_id)
            agent.state["chatting_with"] = target_id
            agent.state["active_conversation"] = {
                "conversation_id": conv_id,
                "partner_agent_id": target_id,
                "turn": turn,
                "last_speaker_id": agent_id,
                "ended": ended,
                "locked_until_ms": locked_until,
            }
            if target_agent is not None:
                target_agent.state["chatting_with"] = agent_id
                target_agent.state["active_conversation"] = {
                    "conversation_id": conv_id,
                    "partner_agent_id": agent_id,
                    "turn": turn,
                    "last_speaker_id": agent_id,
                    "ended": ended,
                    "locked_until_ms": locked_until,
                }
        return

    if action_type == "JOIN_ACTIVITY":
        activity_id = payload.get("activity_id")
        if isinstance(activity_id, str):
            agent.activity_id = activity_id
            activity = state.activities.get(activity_id)
            if activity is not None:
                activity.add_participant(agent_id)
        location_id = payload.get("location_id", agent.location_id)
        note_text = payload.get("location_note")
        raw_note_id = payload.get("location_note_id")
        agent.action_payload = {
            "activity_id": activity_id,
            **({"activity_role": payload["activity_role"]} if payload.get("activity_role") else {}),
            "location_id": location_id,
            "arena_id": payload.get("arena_id"),
            "description": payload.get("description"),
            "emoji": payload.get("emoji"),
            "location_note": note_text,
        }
        _append_replay_location_note(
            state,
            location_id,
            agent_id,
            note_text,
            event,
            note_id=raw_note_id if isinstance(raw_note_id, str) else None,
        )
        return

    # Timed WAIT or any future stationary action
    location_id = payload.get("location_id", agent.location_id)
    note_text = payload.get("location_note")
    raw_note_id = payload.get("location_note_id")
    agent.action_payload = {
        **{k: payload[k] for k in ("activity_kind", "routine_step") if k in payload},
        "description": payload.get("description"),
        "emoji": payload.get("emoji"),
        "location_id": location_id,
        "arena_id": payload.get("arena_id"),
        "location_note": note_text,
    }
    _append_replay_location_note(
        state,
        location_id,
        agent_id,
        note_text,
        event,
        note_id=raw_note_id if isinstance(raw_note_id, str) else None,
    )


def _handle_agent_arrived(state: ReplayWorldState, event: DomainEvent) -> None:
    payload = event.payload
    agent_id = payload.get("agent_id")
    if not isinstance(agent_id, str) or agent_id not in state.agents:
        return
    agent = state.agents[agent_id]
    location_id = payload.get("location_id")
    if isinstance(location_id, str) or ("location_id" in payload and location_id is None):
        agent.location_id = location_id

    if agent.action_id is not None and agent.action_type == "MOVE":
        current = agent.current_action()
        if current is not None:
            agent.position = state.enrich_position(action_position(current, event.sim_time_ms))
    if (not agent.position or "x" not in agent.position) and isinstance(location_id, str):
        loc = state.locations.get(location_id)
        if loc is not None and loc.position:
            agent.position = state.enrich_position(loc.position)

    schedule_id = payload.get("schedule_id")
    if isinstance(schedule_id, str):
        completed = agent.plan.setdefault("completed_schedule_ids", [])
        if schedule_id not in completed:
            completed.append(schedule_id)
        dynamic = agent.plan.get("dynamic_schedule")
        if isinstance(dynamic, list):
            agent.plan["dynamic_schedule"] = [
                item for item in dynamic
                if not (isinstance(item, dict) and item.get("schedule_id") == schedule_id)
            ]

    if payload.get("experience"):
        agent.plan.update(next_evaluation_at_sim_time_ms=None, wake_reasons=[])
    _clear_agent_action(agent)


def _handle_action_completed(state: ReplayWorldState, event: DomainEvent) -> None:
    payload = event.payload
    agent_id = payload.get("agent_id")
    if not isinstance(agent_id, str) or agent_id not in state.agents:
        return
    agent = state.agents[agent_id]
    action_type = payload.get("type")
    experience = payload.get("experience") or {}
    if experience:
        agent.plan.update(next_evaluation_at_sim_time_ms=None, wake_reasons=[])
    if experience.get("activity_kind") == "sleep":
        agent.plan["sleep_through_seq"] = event.seq - 1
        agent.plan["missed_until_ms"] = event.sim_time_ms
    if experience.get("routine_step"):
        agent.plan["last_routine_step"] = experience["routine_step"]
    if action_type == "JOIN_ACTIVITY":
        agent.activity_id = None
    if action_type == "TALK" and payload.get("conversation_ended"):
        conv_id = payload.get("conversation_id")
        partner_id = payload.get("partner_agent_id")
        partner = state.agents.get(partner_id) if isinstance(partner_id, str) else None
        _release_pair_conversation(
            state,
            agent,
            partner,
            conv_id=conv_id if isinstance(conv_id, str) else None,
        )
    event_action_id = payload.get("action_id")
    if event_action_id is None or agent.action_id == event_action_id:
        _clear_agent_action(agent)


def _handle_action_interrupted(state: ReplayWorldState, event: DomainEvent) -> None:
    payload = event.payload
    agent_id = payload.get("agent_id")
    if not isinstance(agent_id, str) or agent_id not in state.agents:
        return
    agent = state.agents[agent_id]
    reason = payload.get("reason")
    if "plan_version" in payload:
        agent.plan_version = payload["plan_version"]
    if reason == "host_left" or (reason == "conversation_started" and agent.action_type == "JOIN_ACTIVITY"
                                and state.config_snapshot.get("campus_clock")):
        agent.plan.update(next_evaluation_at_sim_time_ms=None, wake_reasons=[])
    if reason in ("conversation_partner_left", "conversation_timeout", "conversation_failed"):
        conv_id = payload.get("conversation_id")
        partner_id = payload.get("partner_agent_id")
        partner = state.agents.get(partner_id) if isinstance(partner_id, str) else None
        _release_pair_conversation(
            state,
            agent,
            partner,
            conv_id=conv_id if isinstance(conv_id, str) else None,
        )
        return

    raw_pos = payload.get("position")
    if isinstance(raw_pos, Mapping) and "x" in raw_pos and "y" in raw_pos:
        agent.position = state.enrich_position(raw_pos)

    if reason == "run_stopped" and agent.action_type == "MOVE":
        ends_at = agent.action_ends_at_ms
        started_at = agent.action_started_at_ms
        if isinstance(ends_at, int) and event.sim_time_ms >= ends_at:
            to_loc = agent.action_payload.get("to_location_id")
            if isinstance(to_loc, str) or to_loc is None:
                agent.location_id = to_loc
        elif (isinstance(started_at, int) and event.sim_time_ms > started_at) or agent.action_payload.get("replaces_action_id"):
            agent.location_id = None

    if agent.action_type == "JOIN_ACTIVITY":
        agent.activity_id = None
    event_action_id = payload.get("action_id")
    if event_action_id is None or agent.action_id == event_action_id:
        _clear_agent_action(agent)


def _handle_location_closed(state: ReplayWorldState, event: DomainEvent) -> None:
    location_id = event.payload.get("location_id")
    if isinstance(location_id, str) and location_id in state.locations:
        loc = state.locations[location_id]
        loc.is_open = False
        loc.resource_version += 1


def _handle_activity_time_changed(state: ReplayWorldState, event: DomainEvent) -> None:
    activity_id = event.payload.get("activity_id")
    if isinstance(activity_id, str) and activity_id in state.activities:
        act = state.activities[activity_id]
        if isinstance(event.payload.get("starts_at_ms"), int):
            act.starts_at_ms = int(event.payload["starts_at_ms"])
        if isinstance(event.payload.get("ends_at_ms"), int):
            act.ends_at_ms = int(event.payload["ends_at_ms"])
        act.resource_version += 1


def _handle_object(state: ReplayWorldState, event: DomainEvent) -> None:
    apply_object_event(state.world_objects, event.type, event.payload.to_dict())


def _handle_noop(_state: ReplayWorldState, _event: DomainEvent) -> None:
    return None


class ReplayProjectorRegistry:
    """Extensible per-event-type reducer registry for zero-LLM state projection."""

    def __init__(self, handlers: Mapping[str, ReplayEventHandler] | None = None) -> None:
        self._handlers: dict[str, ReplayEventHandler] = dict(handlers or {})

    def register(self, event_type: EventType | str, handler: ReplayEventHandler) -> None:
        key = event_type.value if isinstance(event_type, EventType) else str(event_type)
        self._handlers[key] = handler

    def clone(self) -> ReplayProjectorRegistry:
        return ReplayProjectorRegistry(self._handlers)

    def has_handler(self, event_type: EventType | str) -> bool:
        key = event_type.value if isinstance(event_type, EventType) else str(event_type)
        return key in self._handlers

    def apply(self, state: ReplayWorldState, event: DomainEvent) -> None:
        state.last_seq = max(state.last_seq, event.seq)
        state.sim_time_ms = max(state.sim_time_ms, event.sim_time_ms)
        key = event.type.value if isinstance(event.type, EventType) else str(event.type)
        handler = self._handlers.get(key)
        if handler is not None:
            handler(state, event)


def build_default_replay_projector() -> ReplayProjectorRegistry:
    registry = ReplayProjectorRegistry()
    registry.register(EventType.CONFIG_VALIDATED, _handle_config_validated)
    registry.register(EventType.RUN_STARTED, _handle_run_started)
    registry.register(EventType.RUN_PAUSED, _handle_run_paused)
    registry.register(EventType.RUN_RESUMED, _handle_run_resumed)
    registry.register(EventType.RUN_STOPPED, _handle_run_stopped)
    registry.register(EventType.DECISION_RECORDED, _handle_decision_recorded)
    registry.register(EventType.ACTION_STARTED, _handle_action_started)
    registry.register(EventType.AGENT_ARRIVED, _handle_agent_arrived)
    registry.register(EventType.ACTION_COMPLETED, _handle_action_completed)
    registry.register(EventType.ACTION_INTERRUPTED, _handle_action_interrupted)
    registry.register(EventType.LOCATION_CLOSED, _handle_location_closed)
    registry.register(EventType.ACTIVITY_TIME_CHANGED, _handle_activity_time_changed)
    for kind in OBJECT_EVENTS:
        registry.register(kind, _handle_object)
    registry.register(EventType.NOTICE_PUBLISHED, _handle_noop)
    registry.register(EventType.MESSAGE_DELIVERED, _handle_noop)
    registry.register(EventType.AGENT_OBSERVED, _handle_noop)
    registry.register(EventType.ACTION_REJECTED, _handle_noop)
    registry.register(EventType.DECISION_REQUESTED, _handle_noop)
    return registry


DEFAULT_REPLAY_PROJECTOR = build_default_replay_projector()
