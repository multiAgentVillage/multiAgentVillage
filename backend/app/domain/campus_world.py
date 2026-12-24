"""GoF Command receiver: the sole owner of authoritative runtime changes."""
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from math import hypot
from uuid import NAMESPACE_URL, uuid4, uuid5

from app.domain.player import PLAYER_GRACE_MS, player_id
from app.domain.world_objects import WorldObject, settings_for
from app.domain.world_objects.events import Change, apply_object_event
from app.domain.world_objects.service import Actor, ObjectService
from app.domain.commands import (
    ChangeActivityTimeCommand, CloseLocationCommand, CommandKind,
    CompleteActionCommand, PauseRunCommand, PROPOSAL_VALIDITY_MS, ProposeActionCommand,
    PlaceObjectCommand, RemoveObjectCommand,
    PublishNoticeCommand, ResumeRunCommand, StartRunCommand, StopRunCommand,
    ValidateConfigCommand, WorldCommand,
)
from app.domain.decisions import ActionType, ScheduleUpdate
from app.domain.errors import CommandRejected
from app.domain.events import DomainEvent, EventDraft, EventType
from app.domain.routine import routine
from app.domain.campus_clock import clock_for, sleeping
from app.domain.maps import GridMapManifest, MapNotFoundError, load_map_manifest
from app.domain.memento import WorldMemento
from app.domain.movement import (
    action_position, grid_route, redirect_grid_route, redirect_route, shortest_route,
)
from app.domain.replay_projector import (
    DEFAULT_REPLAY_PROJECTOR,
    ReplayWorldState,
    deserialize_world_entities,
    serialize_world_entities,
)
from app.domain.run_states import CampusRunState, Disposition, RunStatus, state_for_status
from app.domain import activities as public
from app.domain.world import (
    ActivityRuntime, AgentRuntime, ExecutionContext, LocationRuntime, ValidationResult,
)

CONVERSATION_REPLY_GRACE_MS = 25000
MAX_TIMED_ACTION_DURATION_MS = 300000
DEFAULT_ACTIVITY_JOIN_DURATION_MS = 15000
MAX_LOCATION_NOTE_CHARS = 120
MAX_ACTIVITY_DESCRIPTION_CHARS = 120
MAX_EMOJI_CHARS = 16
MAX_CONVERSATION_HISTORY = 20
MAX_SEEN_NOTE_IDS = 100
PERCEPTION_SCAN_INTERVAL_MS = 1000

MAX_DYNAMIC_SCHEDULE_ITEMS = 8
MAX_SCHEDULE_DESCRIPTION_CHARS = 80
MIN_SCHEDULE_LEAD_MS = 15000
MAX_SCHEDULE_HORIZON_MS = 600000
_VALID_SCHEDULE_PRIORITIES = ("high", "normal", "low")
_VALID_SCHEDULE_SOURCES = ("initial", "plan", "adjusted")
_PRIORITY_RANK = {"high": 0, "normal": 1, "low": 2}


def next_evaluation(candidates: dict[str, int]) -> tuple[int | None, list[str]]:
    due = min(candidates.values(), default=None)
    return due, sorted(name for name, value in candidates.items() if value == due)


def normalize_schedule_item(raw: dict) -> dict:
    """Return a detached, normalized dynamic schedule entry dictionary."""
    priority = raw.get("priority")
    if priority not in _VALID_SCHEDULE_PRIORITIES:
        priority = "normal"
    source = raw.get("source")
    if source not in _VALID_SCHEDULE_SOURCES:
        source = "initial"
    raw_desc = raw.get("description")
    description = raw_desc.strip()[:MAX_SCHEDULE_DESCRIPTION_CHARS] if isinstance(raw_desc, str) else ""
    return {
        "schedule_id": str(raw["schedule_id"]),
        "at_sim_time_ms": int(raw["at_sim_time_ms"]),
        "target_location_id": str(raw["target_location_id"]),
        "description": description,
        "priority": priority,
        "source": source,
    }


def _clamp_future_sim_time(at_sim_time_ms: int, sim_time_ms: int) -> int:
    min_time = sim_time_ms + MIN_SCHEDULE_LEAD_MS
    max_time = sim_time_ms + MAX_SCHEDULE_HORIZON_MS
    return max(min_time, min(max_time, int(at_sim_time_ms)))


def apply_schedule_updates_to_items(
    items: Sequence[dict],
    updates: Sequence[ScheduleUpdate | dict],
    *,
    sim_time_ms: int,
    open_location_ids: set[str],
    campus: bool = False,
) -> list[dict]:
    """Pure authoritative schedule transition helper (no side effects on inputs)."""
    by_id: dict[str, dict] = {}
    for entry in items:
        if not isinstance(entry, dict):
            continue
        sid = entry.get("schedule_id")
        target = entry.get("target_location_id")
        at_ms = entry.get("at_sim_time_ms")
        if not (isinstance(sid, str) and sid and isinstance(target, str) and target):
            continue
        if not isinstance(at_ms, int) or isinstance(at_ms, bool) or at_ms < 0:
            continue
        by_id[sid] = normalize_schedule_item(entry)

    original_ids = set(by_id)
    for raw_upd in updates:
        if isinstance(raw_upd, ScheduleUpdate):
            op = raw_upd.op
            sid = raw_upd.schedule_id
            at_ms = raw_upd.at_sim_time_ms
            target = raw_upd.target_location_id
            description = raw_upd.description
            priority = raw_upd.priority
            source = raw_upd.source
        elif isinstance(raw_upd, dict):
            op = raw_upd.get("op")
            sid = raw_upd.get("schedule_id")
            at_ms = raw_upd.get("at_sim_time_ms")
            target = raw_upd.get("target_location_id")
            description = raw_upd.get("description")
            priority = raw_upd.get("priority")
            source = raw_upd.get("source", "adjusted")
        else:
            continue

        if campus and at_ms is not None and (type(at_ms) is not int or at_ms < 0):
            continue
        if op == "add":
            if campus and (not isinstance(sid, str) or not sid.strip() or len(sid) > 128 or sid.strip() in by_id):
                continue
            if not isinstance(target, str) or target not in open_location_ids:
                continue
            if not isinstance(at_ms, int) or isinstance(at_ms, bool):
                continue
            new_sid = (
                sid.strip()
                if isinstance(sid, str) and sid.strip() and len(sid.strip()) <= 128 and sid.strip() not in by_id
                else f"dyn-{uuid4().hex[:10]}"
            )
            desc = description.strip()[:MAX_SCHEDULE_DESCRIPTION_CHARS] if isinstance(description, str) else ""
            prio = priority if priority in _VALID_SCHEDULE_PRIORITIES else "normal"
            src = source if source in ("plan", "adjusted") else "adjusted"
            by_id[new_sid] = {
                "schedule_id": new_sid,
                "at_sim_time_ms": at_ms if campus else _clamp_future_sim_time(at_ms, sim_time_ms),
                "target_location_id": target,
                "description": desc,
                "priority": prio,
                "source": src,
            }
        elif op == "update":
            if not isinstance(sid, str) or sid not in by_id:
                continue
            if target is not None and (not isinstance(target, str) or target not in open_location_ids):
                continue
            updated = dict(by_id[sid])
            changed = False
            if target is not None:
                updated["target_location_id"] = target
                changed = True
            if at_ms is not None and isinstance(at_ms, int) and not isinstance(at_ms, bool):
                updated["at_sim_time_ms"] = at_ms if campus else _clamp_future_sim_time(at_ms, sim_time_ms)
                changed = True
            if isinstance(description, str):
                updated["description"] = description.strip()[:MAX_SCHEDULE_DESCRIPTION_CHARS]
                changed = True
            if priority in _VALID_SCHEDULE_PRIORITIES:
                updated["priority"] = priority
                changed = True
            if changed:
                updated["source"] = "adjusted"
                by_id[sid] = updated
        elif op == "cancel":
            if isinstance(sid, str):
                by_id.pop(sid, None)

    result = list(by_id.values())
    limit = 64 if campus else MAX_DYNAMIC_SCHEDULE_ITEMS
    if len(result) > limit:
        result.sort(key=lambda item: (campus and item["schedule_id"] not in original_ids, _PRIORITY_RANK.get(item["priority"], 1), item["at_sim_time_ms"], item["schedule_id"]))
        result = result[:limit]
    result.sort(key=lambda item: (item["at_sim_time_ms"], item["schedule_id"]))
    return result


@dataclass(frozen=True)
class NoticeRunState:
    """Compatibility adapter for callers using the original notice-only State."""

    status: RunStatus

    def classify(self, kind: CommandKind) -> Disposition:
        return (Disposition.EXECUTE if kind == CommandKind.PUBLISH_NOTICE
                and self.status == RunStatus.RUNNING else Disposition.REJECT)

    def transition(self, kind: CommandKind) -> RunStatus:
        if kind != CommandKind.PUBLISH_NOTICE:
            raise ValueError("invalid_run_state")
        return self.status

    def can_advance(self) -> bool:
        return self.status == RunStatus.RUNNING


@dataclass
class CampusWorld:
    run_id: str
    status: RunStatus
    sim_time_ms: int
    run_epoch: int
    last_seq: int
    agent_ids: tuple[str, ...]
    config_snapshot: dict = field(default_factory=dict)
    agents: dict[str, AgentRuntime] = field(default_factory=dict)
    locations: dict[str, LocationRuntime] = field(default_factory=dict)
    recovery_reason: str | None = None
    has_started: bool = False
    activities: dict[str, ActivityRuntime] = field(default_factory=dict)
    world_objects: dict[str, WorldObject] = field(default_factory=dict)
    objects_dirty: bool = field(default=False, init=False, repr=False)
    result_reason: str | None = field(default=None, init=False)
    execution_context: ExecutionContext | None = field(default=None, init=False, repr=False)
    _clock_drafts: list[EventDraft] = field(default_factory=list, init=False, repr=False)
    dirty_agent_ids: set[str] = field(default_factory=set, init=False, repr=False)
    dirty_location_ids: set[str] = field(default_factory=set, init=False, repr=False)
    dirty_activity_ids: set[str] = field(default_factory=set, init=False, repr=False)
    _read_only: bool = field(default=False, init=False, repr=False)

    def mark_agent_dirty(self, agent_id: str) -> None:
        self.dirty_agent_ids.add(agent_id)

    def mark_location_dirty(self, location_id: str) -> None:
        self.dirty_location_ids.add(location_id)

    def mark_activity_dirty(self, activity_id: str) -> None:
        self.dirty_activity_ids.add(activity_id)

    def clear_dirty(self) -> None:
        self.dirty_agent_ids.clear()
        self.dirty_location_ids.clear()
        self.dirty_activity_ids.clear()
        self.objects_dirty = False

    def __post_init__(self) -> None:
        if not self.activities and self.config_snapshot.get("activities"):
            for item in self.config_snapshot["activities"]:
                activity_id = item.get("activity_id")
                if not activity_id:
                    continue
                self.activities[activity_id] = ActivityRuntime(
                    activity_id=activity_id,
                    location_id=item["location_id"],
                    name=item["name"],
                    starts_at_ms=item["starts_at_ms"],
                    ends_at_ms=item["ends_at_ms"],
                )

    @property
    def state(self) -> CampusRunState:
        return state_for_status(self.status)

    def set_execution_context(self, context: ExecutionContext) -> None:
        self.execution_context = context
        self.result_reason = None

    def _draft(self, kind: EventType, payload: dict, command_id: str | None = None) -> EventDraft:
        context = self.execution_context
        cause = command_id or (context.command_id if context else f"recovery:{self.run_id}")
        return EventDraft(
            run_id=self.run_id, type=kind, sim_time_ms=self.sim_time_ms,
            occurred_at=datetime.now(timezone.utc),
            correlation_id=context.correlation_id if context else cause,
            causation_id=cause, payload=payload,
        )

    def _schema_version(self) -> int | None:
        version = self.config_snapshot.get("schema_version")
        return version if isinstance(version, int) else None

    def _grid_manifest(self) -> GridMapManifest | None:
        if self._schema_version() != 3:
            return None
        map_id = self.config_snapshot.get("map_id")
        if not isinstance(map_id, str):
            return None
        try:
            manifest = load_map_manifest(map_id)
            if clock := clock_for(self.config_snapshot):
                return manifest.model_copy(update={"ms_per_tile": clock.ms_per_tile})
            return manifest
        except MapNotFoundError:
            return None

    def _perception_config(self) -> dict:
        raw = self.config_snapshot.get("perception") or {}
        return {
            "vision_radius_tiles": raw.get("vision_radius_tiles", 6),
            "attention_bandwidth": raw.get("attention_bandwidth", 6),
            "encounter_cooldown_ms": raw.get("encounter_cooldown_ms", 60000),
        }

    def _dialogue_config(self) -> dict:
        raw = self.config_snapshot.get("dialogue") or {}
        return {
            "max_turns": raw.get("max_turns", 4),
            "turn_duration_ms": raw.get("turn_duration_ms", 4000),
            "max_message_chars": raw.get("max_message_chars", 160),
        }

    def _position_for_world(self, pos: dict) -> dict:
        manifest = self._grid_manifest()
        if manifest is None:
            return {"x": pos["x"], "y": pos["y"]}
        return manifest.enrich_position(pos["x"], pos["y"])

    def _agent_arena_and_tile(self, agent: AgentRuntime) -> tuple[str | None, tuple[int, int] | None]:
        pos = agent.position or {}
        arena_id = pos.get("arena_id")
        tile: tuple[int, int] | None = None
        if "tile_x" in pos and "tile_y" in pos:
            tile = (int(pos["tile_x"]), int(pos["tile_y"]))
        location = self.locations.get(agent.location_id) if agent.location_id else None
        if arena_id is None and location is not None:
            arena_id = location.arena_id
        if tile is None and location is not None:
            tile = location.tile
        manifest = self._grid_manifest()
        if manifest is not None and tile is None and "x" in pos and "y" in pos:
            tile = manifest.pixel_to_tile(pos["x"], pos["y"])
        if manifest is not None and arena_id is None and tile is not None:
            arena_id = manifest.arena_at(*tile)
        return arena_id, tile

    def _active_conversation(self, agent: AgentRuntime) -> dict | None:
        conv = agent.state.get("active_conversation")
        if not isinstance(conv, dict):
            return None
        conv_id = conv.get("conversation_id")
        partner_id = conv.get("partner_agent_id")
        if agent.action_type == "TALK" and agent.action_payload.get("conversation_id") == conv_id:
            return conv
        partner = self.agents.get(partner_id) if partner_id else None
        if partner is not None and partner.action_type == "TALK" and partner.action_payload.get("conversation_id") == conv_id:
            return conv
        if self.sim_time_ms < conv.get("locked_until_ms", 0):
            return conv
        return None

    def _is_partner_speaking_to(self, agent: AgentRuntime) -> bool:
        return any(
            other.action_type == "TALK" and other.action_payload.get("target_agent_id") == agent.agent_id
            for other in self.agents.values()
        )

    def _conversation_history_lookup(self, conversation_id: str) -> dict | None:
        for actor in self.agents.values():
            history = actor.state.get("conversations")
            if isinstance(history, dict) and conversation_id in history:
                return history[conversation_id]
        return None

    @staticmethod
    def _record_conversation_meta(agent: AgentRuntime, conversation_id: str, meta: dict) -> None:
        history = dict(agent.state.get("conversations", {}))
        history.pop(conversation_id, None)
        history[conversation_id] = dict(meta)
        while len(history) > MAX_CONVERSATION_HISTORY:
            oldest = next(iter(history))
            history.pop(oldest)
        agent.state["conversations"] = history

    def _release_conversation_lock(
        self,
        agent_a: AgentRuntime,
        agent_b: AgentRuntime | None,
        *,
        mark_ended_conv_id: str | None = None,
    ) -> None:
        for actor in (agent_a, agent_b):
            if actor is None:
                continue
            changed = False
            active = actor.state.get("active_conversation")
            if mark_ended_conv_id is None or (
                isinstance(active, dict) and active.get("conversation_id") == mark_ended_conv_id
            ):
                if actor.state.get("active_conversation") is not None or actor.state.get("chatting_with") is not None:
                    changed = True
                actor.state["active_conversation"] = None
                actor.state["chatting_with"] = None
            if mark_ended_conv_id is not None:
                history = actor.state.get("conversations")
                if isinstance(history, dict) and mark_ended_conv_id in history:
                    updated = dict(history[mark_ended_conv_id])
                    updated["ended"] = True
                    self._record_conversation_meta(actor, mark_ended_conv_id, updated)
                    changed = True
            if changed:
                self.mark_agent_dirty(actor.agent_id)
        # Refresh pairwise encounter cooldowns in hybrid v3 so newly separated partners
        # don't immediately re-trigger AgentObserved spam after saying goodbye.
        if agent_a is not None and agent_b is not None and (
            self._is_hybrid_v3() or player_id(self.config_snapshot) in (agent_a.agent_id, agent_b.agent_id)
        ):
            cooldown_ms = int(self._perception_config().get("encounter_cooldown_ms", 0))
            if cooldown_ms > 0:
                until = self.sim_time_ms + cooldown_ms
                for src, dst in ((agent_a, agent_b), (agent_b, agent_a)):
                    cooldowns = dict(src.state.get("encounter_cooldowns") or {})
                    cooldowns[dst.agent_id] = max(int(cooldowns.get(dst.agent_id, 0)), until)
                    src.state["encounter_cooldowns"] = cooldowns
                    self.mark_agent_dirty(src.agent_id)

    def _expire_stale_conversations(self) -> list[EventDraft]:
        drafts: list[EventDraft] = []
        for agent in sorted(self.agents.values(), key=lambda item: item.agent_id):
            active = agent.state.get("active_conversation")
            if isinstance(active, dict) and self._active_conversation(agent) is None:
                conv_id = active.get("conversation_id")
                partner_id = active.get("partner_agent_id")
                was_ended = bool(active.get("ended", False))
                partner = self.agents.get(partner_id) if partner_id else None
                self._release_conversation_lock(agent, partner, mark_ended_conv_id=conv_id)
                if not was_ended and isinstance(conv_id, str):
                    drafts.append(self._draft(EventType.ACTION_INTERRUPTED, {
                        "agent_id": agent.agent_id,
                        "action_id": conv_id,
                        "reason": "conversation_timeout",
                        "position": dict(agent.position),
                        "conversation_id": conv_id,
                        "partner_agent_id": partner_id,
                        "run_epoch": self.run_epoch,
                    }))
        return drafts

    def _activity_config(self, aid):
        return public.config_for(self.config_snapshot, aid)

    def _hosting(self, agent, aid=None):
        if not agent.activity_id or (aid and aid != agent.activity_id):
            return None
        cfg = self._activity_config(agent.activity_id)
        if cfg.get("host_agent_id") == agent.agent_id and public.participating(
            self.config_snapshot, cfg, agent, self.sim_time_ms
        ):
            return self.activities[agent.activity_id]
        return None

    def _speech(self, activity, agent, kind, slot, message, perceived=None):
        state = activity.state
        state["consumed"] = slot
        self.mark_activity_dirty(activity.activity_id)
        data = dict(activity_id=activity.activity_id, opportunity_index=slot)
        if message:
            cfg = self._activity_config(activity.activity_id)
            if perceived is None:
                perceived = [a.agent_id for a in self.agents.values()
                             if public.participating(self.config_snapshot, cfg, a, self.sim_time_ms)]
            state["speech_count"] = state.get("speech_count", 0) + 1
            data["public_speech"] = dict(
                **data, speaker_agent_id=agent.agent_id, speech_index=state["speech_count"],
                kind=kind, message=message, recipient_agent_ids=sorted({agent.agent_id, *perceived}),
            )
        return {**data, "activity_state": dict(state)}

    def _open_activity(self, activity, agent, message):
        state = activity.state
        manifest = self._grid_manifest()
        arena = manifest.spot(activity.location_id).arena_id
        perceived = []
        for other in self.agents.values():
            if sleeping(other) or other is agent:
                continue
            pos = other.position
            if "x" in pos and "y" in pos and manifest.arena_at(*manifest.pixel_to_tile(pos["x"], pos["y"])) == arena:
                perceived.append(other.agent_id)
        state["transition_version"] = state.get("transition_version", 0) + 1
        if "first_started_at_ms" not in state:
            state["first_started_at_ms"] = self.sim_time_ms
            kind, slot = "opening", 1
        else:
            kind = "recovery"
            clock = clock_for(self.config_snapshot)
            state["last_recovered_at_ms"] = self.sim_time_ms
            for n, t in public.opportunities(activity, clock).items():
                if t <= self.sim_time_ms:
                    state["consumed"] = max(n, state["consumed"])
            slot = public.recovery_slot(activity, clock, self.sim_time_ms) if message else None
        self.mark_activity_dirty(activity.activity_id)
        extra = self._speech(activity, agent, kind, slot, message, perceived) if slot else {}
        return {**extra, "activity_transition": kind, "activity_state": dict(state),
                "perceived_agent_ids": sorted(perceived)}

    def _host_exit(self, activity, events, command_id):
        if self.sim_time_ms >= activity.ends_at_ms:
            return events
        state = activity.state
        state.update(last_interrupted_at_ms=self.sim_time_ms,
                     transition_version=state.get("transition_version", 0) + 1)
        self.mark_activity_dirty(activity.activity_id)
        host = self._activity_config(activity.activity_id)["host_agent_id"]
        result = []
        for event in events:
            if (event.payload.get("agent_id") == host
                    and event.type in (EventType.ACTION_INTERRUPTED, EventType.ACTION_COMPLETED)
                    and event.payload.get("experience", {}).get("activity_id") == activity.activity_id):
                event = EventDraft.model_validate({**event.model_dump(), "payload": {
                    **event.payload, "activity_id": activity.activity_id, "activity_transition": "interrupted",
                    "activity_state": dict(state)}})
            result.append(event)
        for actor in sorted(self.agents.values(), key=lambda a: a.agent_id):
            if actor.activity_id != activity.activity_id or actor.action_ends_at_ms <= self.sim_time_ms:
                continue
            interrupted = self._interrupt_stationary_action(actor, "host_left", command_id)
            actor.plan_version += 1
            actor.plan.update(next_evaluation_at_sim_time_ms=None, wake_reasons=[])
            self.mark_agent_dirty(actor.agent_id)
            result.append(EventDraft.model_validate({**interrupted.model_dump(), "payload": {
                **interrupted.payload, "run_epoch": self.run_epoch, "activity_id": activity.activity_id,
                "plan_version": actor.plan_version}}))
        return tuple(result)

    def _resolve_activity(self, target: str | None) -> ActivityRuntime | None:
        if not target:
            return None
        direct = self.activities.get(target)
        if direct is not None:
            return direct
        candidates = [
            item for item in self.activities.values()
            if not self._activity_config(item.activity_id).get("activity_type")
            and item.location_id == target and item.status not in ("cancelled", "finished")
        ]
        if not candidates:
            return None
        return min(candidates, key=lambda item: (item.starts_at_ms, item.activity_id))

    def _snapshot_valid(self) -> bool:
        try:
            version = self.config_snapshot.get("schema_version")
            if version in (2, 3):
                from app.domain.configuration import validate_config
                validate_config(self.config_snapshot)
                return True
            # Historical snapshots retain their original map and notice-only behavior.
            if version != 1:
                return False
            locations = self.config_snapshot["locations"]
            agents = self.config_snapshot["agents"]
            location_ids = {item["location_id"] for item in locations}
            return (len(location_ids) == len(locations) == 5 and len(agents) == 8
                    and len({item["agent_id"] for item in agents}) == 8
                    and all(item["location_id"] in location_ids for item in agents))
        except (KeyError, TypeError, ValueError):
            return False

    def _agent_profile(self, agent_id: str) -> dict:
        return next(
            (item for item in self.config_snapshot.get("agents", []) if item["agent_id"] == agent_id),
            {},
        )

    def _uses_dynamic_schedule(self, agent_id: str) -> bool:
        if not self._is_hybrid_v3():
            return False
        return self._agent_profile(agent_id).get("tier", "core") != "background"

    def _base_schedule_items(self, agent_id: str) -> list[dict]:
        agent = self.agents[agent_id]
        completed = set(agent.plan.get("completed_schedule_ids", []))
        completed.update(agent.plan.get("superseded_schedule_ids", []))
        if self._uses_dynamic_schedule(agent_id) and isinstance(agent.plan.get("dynamic_schedule"), list):
            source_items = agent.plan["dynamic_schedule"]
        else:
            source_items = self._agent_profile(agent_id).get("schedule", [])
        return sorted(
            (
                normalize_schedule_item(item)
                for item in source_items
                if isinstance(item, dict) and item.get("schedule_id") not in completed
            ),
            key=lambda item: (item["at_sim_time_ms"], item["schedule_id"]),
        )

    def _schedule(self, agent_id: str, *, schedule_updates: Sequence[ScheduleUpdate] = ()) -> list[dict]:
        agent = self.agents[agent_id]
        items = self._base_schedule_items(agent_id)
        if schedule_updates and self._uses_dynamic_schedule(agent_id):
            open_ids = {loc_id for loc_id, loc in self.locations.items() if loc.is_open}
            items = apply_schedule_updates_to_items(
                items,
                schedule_updates,
                sim_time_ms=self.sim_time_ms,
                open_location_ids=open_ids, campus=bool(self.config_snapshot.get("campus_clock")),
            )
        active_sid = agent.action_payload.get("schedule_id") if agent.action_id else None
        if active_sid is not None:
            items = [item for item in items if item["schedule_id"] != active_sid]
        return sorted(items, key=lambda item: (item["at_sim_time_ms"], item["schedule_id"]))

    def _apply_dynamic_schedule_updates(
        self, agent: AgentRuntime, schedule_updates: Sequence[ScheduleUpdate]
    ) -> None:
        if not self._uses_dynamic_schedule(agent.agent_id):
            return
        if not schedule_updates and "dynamic_schedule" not in agent.plan:
            agent.plan["dynamic_schedule"] = self._base_schedule_items(agent.agent_id)
            return
        base = self._base_schedule_items(agent.agent_id)
        open_ids = {loc_id for loc_id, loc in self.locations.items() if loc.is_open}
        agent.plan["dynamic_schedule"] = apply_schedule_updates_to_items(
            base,
            schedule_updates,
            sim_time_ms=self.sim_time_ms,
            open_location_ids=open_ids, campus=bool(self.config_snapshot.get("campus_clock")),
        )

    @staticmethod
    def _remove_from_dynamic_schedule(agent: AgentRuntime, schedule_id: str | None) -> None:
        if schedule_id is None:
            return
        current = agent.plan.get("dynamic_schedule")
        if isinstance(current, list):
            agent.plan["dynamic_schedule"] = [
                item for item in current
                if not (isinstance(item, dict) and item.get("schedule_id") == schedule_id)
            ]

    def _proposal_error(self, command: ProposeActionCommand) -> str | None:
        if self.status in (RunStatus.FINISHED, RunStatus.FAILED):
            return "run_terminal"
        if self.status != RunStatus.RUNNING:
            return "invalid_run_state"
        if command.run_epoch != self.run_epoch:
            return "stale_epoch"
        proposal = command.proposal
        agent = self.agents.get(proposal.agent_id)
        if agent is None:
            return "invalid_target"
        human = proposal.source == "human"
        if human != (agent.agent_id == player_id(self.config_snapshot)):
            return "invalid_actor"
        if human:
            if command.schedule_id or proposal.schedule_updates or proposal.routine_step or proposal.continue_current:
                return "invalid_action"
            if self._active_conversation(agent) and proposal.action != ActionType.TALK:
                return "actor_busy"
            if proposal.action == ActionType.MOVE and proposal.target_tile is None:
                return "invalid_target"
        if proposal.target_tile is not None and (
            not human or proposal.action != ActionType.MOVE or proposal.target is not None
        ):
            return "invalid_action"
        if proposal.new_object is not None and (
            not human or proposal.action != ActionType.PLACE or proposal.target is not None
            or proposal.object_version is not None or proposal.hide
        ):
            return "invalid_action"
        if command.agent_plan_version != agent.plan_version:
            return "stale_plan"
        if command.expires_at_sim_time_ms < self.sim_time_ms:
            return "proposal_expired"
        version = self._schema_version()
        if version not in (2, 3):
            return "invalid_action"

        # Validate v3 optional field bounds
        if proposal.emoji is not None and len(proposal.emoji) > MAX_EMOJI_CHARS:
            return "invalid_action"
        if proposal.activity_description is not None and len(proposal.activity_description) > MAX_ACTIVITY_DESCRIPTION_CHARS:
            return "invalid_action"

        if proposal.action in (ActionType.PICK_UP, ActionType.PLACE):
            if version != 3 or command.schedule_id or proposal.continue_current or proposal.routine_step:
                return "invalid_action"
            if proposal.duration_ms or proposal.until_sim_time_ms or proposal.activity_kind or proposal.location_note:
                return "invalid_action"
            if command.observed_action_id:
                return "actor_busy"
            if proposal.message or proposal.conversation_id or proposal.end_conversation:
                return "invalid_action"
            return self._object_error(command)
        if proposal.object_version is not None or proposal.hide:
            return "invalid_action"

        clock = clock_for(self.config_snapshot)
        if proposal.deferred_join is not None and (
            not clock or proposal.action != ActionType.WAIT or proposal.source != "model"
            or proposal.target or proposal.continue_current or proposal.release_turn
            or proposal.activity_kind != "other" or proposal.location_note or proposal.message
        ):
            return "invalid_action"
        if clock:
            if proposal.observed_at_ms is not None and proposal.observed_at_ms > self.sim_time_ms:
                return "stale_plan"
            if proposal.message is not None and proposal.action != ActionType.TALK:
                if (proposal.action != ActionType.JOIN_ACTIVITY or not proposal.message.strip()
                        or len(proposal.message) > 160 or proposal.source != "model"):
                    return "invalid_message"
            if proposal.release_turn is not None:
                conv = self._active_conversation(agent)
                other = self.agents.get(proposal.release_partner)
                pair = self._active_conversation(other) if other else None
                if (proposal.source != "rule" or proposal.action != ActionType.WAIT or proposal.duration_ms
                        or proposal.until_sim_time_ms or proposal.target or proposal.continue_current or agent.action_id
                        or not conv or not pair or conv.get("ended") or pair.get("ended")
                        or conv.get("last_speaker_id") != other.agent_id
                        or conv.get("partner_agent_id") != other.agent_id or pair.get("partner_agent_id") != agent.agent_id
                        or any(c["conversation_id"] != proposal.conversation_id or c["turn"] != proposal.release_turn
                               for c in (conv, pair))):
                    return "stale_plan"
                return None
            if command.observed_action_id and command.observed_action_id != agent.action_id:
                return "stale_plan"
            if sleeping(agent) or (agent.action_id and agent.action_ends_at_ms <= self.sim_time_ms):
                return "actor_busy"
            if proposal.activity_kind and proposal.action != ActionType.WAIT:
                return "invalid_action"
            if proposal.until_sim_time_ms is not None:
                if proposal.until_sim_time_ms <= self.sim_time_ms:
                    return "proposal_expired"
                if (proposal.duration_ms or proposal.action not in (ActionType.WAIT, ActionType.JOIN_ACTIVITY)
                        or not 0 < proposal.until_sim_time_ms - self.sim_time_ms <= clock.duration(1440)):
                    return "invalid_action"
            if proposal.activity_kind == "sleep" and (
                not (proposal.duration_ms or proposal.until_sim_time_ms)
                or (proposal.source == "rule" and not proposal.routine_step)
            ):
                return "invalid_action"
            if proposal.continue_current:
                if (agent.action_id != proposal.continue_current or agent.action_type != proposal.action.value
                        or agent.action_type not in ("WAIT", "JOIN_ACTIVITY")
                        or proposal.target != agent.activity_id or proposal.location_note
                        or proposal.duration_ms or proposal.until_sim_time_ms or proposal.routine_step
                        or self._active_conversation(agent)):
                    return "invalid_action"
                if proposal.message or proposal.opportunity_index is not None:
                    if not self._hosting(agent):
                        return "invalid_action"
                    activity = self.activities[agent.activity_id]
                    if (activity.status in ("cancelled", "finished")
                            or proposal.transition_version not in (None, activity.state.get("transition_version", 0))):
                        return "stale_resource"
                    slot = public.due_slot(activity, clock, self.sim_time_ms)
                    if not slot or proposal.opportunity_index not in (None, slot):
                        return "stale_resource"
                return None
        elif proposal.until_sim_time_ms or proposal.continue_current or proposal.routine_step or proposal.activity_kind:
            return "invalid_action"
        if proposal.duration_ms is not None and proposal.duration_ms > (
            clock.duration(1440) if clock else MAX_TIMED_ACTION_DURATION_MS
        ):
            return "invalid_action"
        if proposal.location_note is not None:
            if not proposal.location_note.strip() or len(proposal.location_note) > MAX_LOCATION_NOTE_CHARS:
                return "invalid_action"

        for location_id, revision in command.resource_revisions:
            location = self.locations.get(location_id)
            if location is None or location.resource_version != revision:
                return "stale_resource"

        schedule = self._schedule(agent.agent_id, schedule_updates=proposal.schedule_updates)
        item = schedule[0] if schedule else None
        schedule_id = getattr(command, "schedule_id", None)

        if proposal.routine_step:
            if proposal.source != "rule" or not clock or command.schedule_id or agent.action_id:
                return "invalid_action"
            due = item["at_sim_time_ms"] if item else None
            if due is not None and due <= self.sim_time_ms:
                return "invalid_schedule"
            expected = routine(
                clock, self.sim_time_ms, self.config_snapshot["seed"], agent.agent_id,
                self._agent_profile(agent.agent_id)["initial_location_id"], agent.location_id,
                {key for key, loc in self.locations.items() if loc.is_open},
                self.config_snapshot["map_id"], self._agent_arena_and_tile(agent)[1],
                agent.plan.get("last_routine_step"), due,
            )
            if (proposal.routine_step, proposal.action, proposal.target, proposal.activity_kind) != (
                expected.routine_step, expected.action, expected.target, expected.activity_kind
            ):
                return "invalid_action"
            if proposal.action == ActionType.WAIT and (
                not proposal.until_sim_time_ms or proposal.until_sim_time_ms > expected.until_sim_time_ms
                or (proposal.activity_kind == "sleep" and proposal.until_sim_time_ms != expected.until_sim_time_ms)
            ):
                return "invalid_action"
        if proposal.action == ActionType.TALK:
            return self._validate_talk(agent, command)
        if proposal.action == ActionType.JOIN_ACTIVITY or proposal.deferred_join:
            return self._validate_join_activity(agent, command)
        if proposal.action == ActionType.WAIT:
            return self._validate_wait(agent, command, item, schedule_id)
        if proposal.action == ActionType.MOVE:
            return self._validate_move(agent, command, item, schedule_id)
        return "invalid_action"

    def _validate_wait(
        self, agent: AgentRuntime, command: ProposeActionCommand, item: dict | None, schedule_id: str | None
    ) -> str | None:
        proposal = command.proposal
        if proposal.target is not None:
            return "invalid_target"
        if proposal.location_note is not None:
            if agent.location_id is None or agent.location_id not in self.locations:
                return "invalid_target"
        if proposal.source == "rule":
            if proposal.routine_step:
                return "actor_busy" if self._active_conversation(agent) or self._is_partner_speaking_to(agent) else None
            if proposal.duration_ms is not None or proposal.until_sim_time_ms is not None:
                if agent.action_id is not None or self._active_conversation(agent) is not None or self._is_partner_speaking_to(agent):
                    return "actor_busy"
            else:
                if agent.action_id and agent.action_type != "MOVE" and not (
                    self._is_hybrid_v3() and agent.action_type in ("WAIT", "JOIN_ACTIVITY")
                ):
                    return "actor_busy"
                if schedule_id is not None and (item is None or item["schedule_id"] != schedule_id):
                    return "invalid_schedule"
                if item is not None and schedule_id != item["schedule_id"]:
                    return "invalid_schedule"
                if item and item["at_sim_time_ms"] <= self.sim_time_ms and (
                    (agent.action_id and agent.action_type == "MOVE")
                    or item["target_location_id"] != agent.location_id
                ):
                    # A WAIT based on a pre-deadline context may cross a clock tick
                    # in the inbox. Keep its now-due wake point so cognition can
                    # recompute MOVE from a fresh context.
                    evaluated_at = command.expires_at_sim_time_ms - PROPOSAL_VALIDITY_MS
                    if not 0 <= evaluated_at < item["at_sim_time_ms"]:
                        return "invalid_schedule"
            return None

        # source == "model": allow continuing or replacing an ongoing stationary WAIT/JOIN_ACTIVITY
        if schedule_id is not None and (item is None or item["schedule_id"] != schedule_id):
            return "invalid_schedule"
        if agent.action_type in ("MOVE", "TALK") or self._is_partner_speaking_to(agent):
            return "actor_busy"
        if (proposal.duration_ms is not None or proposal.until_sim_time_ms) and self._active_conversation(agent) is not None:
            return "actor_busy"
        return None

    def _validate_move(
        self, agent: AgentRuntime, command: ProposeActionCommand, item: dict | None, schedule_id: str | None
    ) -> str | None:
        proposal = command.proposal
        if agent.action_type == "TALK" or self._is_partner_speaking_to(agent):
            return "actor_busy"
        active_conv = self._active_conversation(agent)
        if active_conv is not None:
            if proposal.source == "rule" or active_conv.get("last_speaker_id") == agent.agent_id:
                return "actor_busy"

        if proposal.target_tile is not None:
            grid = self._grid_manifest()
            tile = proposal.target_tile
            if not grid or not grid.in_bounds(*tile) or not grid.is_walkable(*tile):
                return "invalid_target"
            destination = self._tile_location(grid, tile)
            if destination and not self.locations[destination].is_open:
                return "invalid_target"
            if self._proposed_route(agent, destination, tile) is None:
                return "no_route"
            if agent.action_type != "MOVE" and tile == self._agent_arena_and_tile(agent)[1]:
                return "already_here"
            return None

        if proposal.source == "rule" and not proposal.routine_step:
            replacing_stationary_v3 = (self._is_hybrid_v3() or bool(self.config_snapshot.get("campus_clock"))) and agent.action_type in ("WAIT", "JOIN_ACTIVITY")
            if agent.action_id and not replacing_stationary_v3 and (
                agent.action_type != "MOVE" or item is None or schedule_id != item["schedule_id"]
            ):
                return "actor_busy"
            if schedule_id is not None and (item is None or item["schedule_id"] != schedule_id):
                return "invalid_schedule"
            if item is None or item["schedule_id"] != schedule_id or item["at_sim_time_ms"] > self.sim_time_ms:
                return "invalid_schedule"
            target = self.locations.get(proposal.target)
            if target is None or not target.is_open or proposal.target != item["target_location_id"]:
                return "invalid_target"
        else:
            if schedule_id is not None:
                if item is None or item["schedule_id"] != schedule_id or item["at_sim_time_ms"] > self.sim_time_ms:
                    return "invalid_schedule"
            target = self.locations.get(proposal.target)
            if target is None or not target.is_open:
                return "invalid_target"

        currently_moving = agent.action_id is not None and agent.action_type == "MOVE"
        if not currently_moving and proposal.target == agent.location_id:
            return "invalid_action"
        if (proposal.target, target.resource_version) not in command.resource_revisions:
            return "stale_resource"
        if currently_moving and proposal.target == agent.action_payload["to_location_id"]:
            return None
        path = self._proposed_route(agent, proposal.target)
        if path is None or (not currently_moving and not path):
            return "no_route"
        return None

    def _validate_talk(self, agent: AgentRuntime, command: ProposeActionCommand) -> str | None:
        proposal = command.proposal
        target_agent = self.agents.get(proposal.target) if proposal.target else None
        if target_agent is None or target_agent.agent_id == agent.agent_id:
            return "invalid_target"
        dialogue = self._dialogue_config()
        if (
            proposal.message is None
            or not proposal.message.strip()
            or len(proposal.message) > dialogue["max_message_chars"]
        ):
            return "invalid_message"

        # Spatial proximity check
        if self._schema_version() == 3:
            actor_arena, actor_tile = self._agent_arena_and_tile(agent)
            target_arena, target_tile = self._agent_arena_and_tile(target_agent)
            radius = self._perception_config()["vision_radius_tiles"]
            if (
                actor_arena is None
                or actor_arena != target_arena
                or actor_tile is None
                or target_tile is None
                or hypot(actor_tile[0] - target_tile[0], actor_tile[1] - target_tile[1]) > radius
            ):
                return "not_nearby"
        else:
            if agent.location_id is None or agent.location_id != target_agent.location_id:
                return "not_nearby"

        # Concurrency & occupation check (active action + inter-turn lease)
        if agent.action_type in ("MOVE", "TALK"):
            return "actor_busy"
        actor_conv = self._active_conversation(agent)
        if actor_conv is not None and actor_conv.get("partner_agent_id") != target_agent.agent_id:
            return "actor_busy"

        if self._hosting(target_agent) or sleeping(target_agent) or target_agent.action_type == "MOVE":
            return "target_busy"
        if target_agent.action_type == "TALK" and target_agent.action_payload.get("target_agent_id") != agent.agent_id:
            return "target_busy"
        target_conv = self._active_conversation(target_agent)
        if target_conv is not None and target_conv.get("partner_agent_id") != agent.agent_id:
            return "target_busy"

        if player_id(self.config_snapshot) in (agent.agent_id, target_agent.agent_id):
            if proposal.conversation_id and (
                not actor_conv or proposal.conversation_id != actor_conv.get("conversation_id")
            ):
                return "stale_conversation"
            if proposal.source == "human" and actor_conv and not proposal.conversation_id:
                return "stale_conversation"
            if actor_conv and actor_conv.get("last_speaker_id") == agent.agent_id and not proposal.end_conversation:
                return "waiting_for_reply"
            if target_agent.action_type == "TALK":
                return "target_busy"

        # Conversation turn limit & ownership check
        max_turns = dialogue["max_turns"]
        conv_id = proposal.conversation_id
        if conv_id is not None:
            meta = self._conversation_history_lookup(conv_id)
            if meta is not None:
                if set(meta.get("participants", [])) != {agent.agent_id, target_agent.agent_id}:
                    return "invalid_action"
                if meta.get("ended", False) or meta.get("turn", 0) + 1 > max_turns:
                    return "dialogue_turn_limit"
        elif actor_conv is not None and actor_conv.get("partner_agent_id") == target_agent.agent_id:
            if actor_conv.get("ended", False) or actor_conv.get("turn", 0) + 1 > max_turns:
                return "dialogue_turn_limit"
        return None

    def _validate_join_activity(self, agent: AgentRuntime, command: ProposeActionCommand) -> str | None:
        proposal = command.proposal
        activity = self._resolve_activity(proposal.deferred_join or proposal.target)
        if activity is None or activity.status in ("cancelled", "finished"):
            return "invalid_target"
        if self.config_snapshot.get("campus_clock") and self.sim_time_ms >= activity.ends_at_ms:
            return "invalid_target"
        activity_location = self.locations.get(activity.location_id)
        if activity_location is None or not activity_location.is_open:
            return "invalid_target"
        cfg = self._activity_config(activity.activity_id)
        if proposal.deferred_join and not cfg.get("activity_type"):
            return "invalid_target"
        if not cfg.get("activity_type") and proposal.message:
            return "invalid_message"
        if cfg.get("activity_type"):
            if not proposal.deferred_join and not activity.starts_at_ms <= self.sim_time_ms < activity.ends_at_ms:
                return "invalid_target"
            if not public.at_spot(self.config_snapshot, cfg, agent) or not self.locations[agent.location_id].is_open:
                return "not_nearby"
            if proposal.transition_version not in (None, activity.state.get("transition_version", 0)):
                return "stale_resource"
            host = cfg.get("host_agent_id")
            if agent.activity_id == activity.activity_id:
                return "invalid_action"
            if proposal.deferred_join:
                if proposal.transition_version is None or command.schedule_id is not None:
                    return "invalid_action"
                if self.sim_time_ms < activity.starts_at_ms:
                    if proposal.until_sim_time_ms != activity.starts_at_ms:
                        return "stale_resource"
                elif (not host or agent.agent_id == host or self._hosting(self.agents[host], activity.activity_id)
                      or proposal.duration_ms != clock_for(self.config_snapshot).duration(public.HOST_WAIT_MINUTES)):
                    return "stale_resource"
            elif agent.agent_id == host:
                if proposal.source != "model":
                    return "invalid_action"
                if "first_started_at_ms" not in activity.state:
                    if not proposal.message:
                        return "invalid_message"
                elif proposal.message:
                    slot = public.recovery_slot(activity, clock_for(self.config_snapshot), self.sim_time_ms)
                    if not slot or proposal.opportunity_index not in (None, slot):
                        return "invalid_message"
            elif proposal.message or (host and not self._hosting(self.agents[host], activity.activity_id)):
                return "invalid_target"
        actor_arena, _ = self._agent_arena_and_tile(agent)
        activity_arena = activity_location.arena_id
        same_location = agent.location_id == activity.location_id
        same_arena = actor_arena is not None and actor_arena == activity_arena
        if not (same_location or same_arena):
            return "not_nearby"
        if agent.action_type in ("MOVE", "TALK") or self._active_conversation(agent) is not None or self._is_partner_speaking_to(agent):
            return "actor_busy"
        return None

    def _select_target_slot(
        self,
        agent: AgentRuntime,
        target_location_id: str,
        manifest: GridMapManifest,
    ) -> tuple[int, int] | None:
        """Select a walkable target slot with soft degradation (never blocks MOVE)."""
        spot = manifest.spot(target_location_id)
        if spot is None:
            return None
        slots = spot.effective_slots()
        if len(slots) <= 1:
            return (slots[0].x, slots[0].y)

        slot_coords = [(slot.x, slot.y) for slot in slots]
        slot_set = set(slot_coords)
        counts: dict[tuple[int, int], int] = {coord: 0 for coord in slot_coords}

        for other in self.agents.values():
            if other.agent_id == agent.agent_id:
                continue
            if other.action_id and other.action_type == "MOVE":
                if other.action_payload.get("to_location_id") == target_location_id:
                    segments = other.action_payload.get("segments") or []
                    if segments and segments[-1].get("path"):
                        end_pt = segments[-1]["path"][-1]
                        reserved_tile = manifest.pixel_to_tile(float(end_pt["x"]), float(end_pt["y"]))
                        if reserved_tile in slot_set:
                            counts[reserved_tile] += 1
                            continue
                    default_coord = (spot.tile.x, spot.tile.y)
                    if default_coord in slot_set:
                        counts[default_coord] += 1
            else:
                _, other_tile = self._agent_arena_and_tile(other)
                if other_tile in slot_set:
                    counts[other_tile] += 1

        currently_moving = bool(agent.action_id and agent.action_type == "MOVE")
        if currently_moving:
            raw_pos = action_position(agent.current_action(), self.sim_time_ms)
            actor_tile: tuple[int, int] | None = manifest.pixel_to_tile(float(raw_pos["x"]), float(raw_pos["y"]))
        else:
            _, actor_tile = self._agent_arena_and_tile(agent)
        if actor_tile is None:
            actor_tile = (spot.tile.x, spot.tile.y)

        avoid_self_tile = not currently_moving and agent.location_id is None
        best_idx = min(
            range(len(slot_coords)),
            key=lambda idx: (
                1 if (avoid_self_tile and slot_coords[idx] == actor_tile) else 0,
                counts[slot_coords[idx]],
                abs(slot_coords[idx][0] - actor_tile[0]) + abs(slot_coords[idx][1] - actor_tile[1]),
                idx,
            ),
        )
        return slot_coords[best_idx]

    def _tile_location(self, grid: GridMapManifest, tile: tuple[int, int]) -> str | None:
        return next((spot.location_id for spot in grid.spots if spot.location_id in self.locations
                     and any((slot.x, slot.y) == tile for slot in spot.effective_slots())), None)

    def _proposed_route(self, agent: AgentRuntime, target: str | None,
                        tile_goal: tuple[int, int] | None = None) -> list[dict] | None:
        if self._schema_version() == 3:
            manifest = self._grid_manifest()
            if manifest is None:
                return None
            target_tile = tile_goal or self._select_target_slot(agent, target, manifest)
            if target_tile is None:
                return None
            if agent.action_id and agent.action_type == "MOVE":
                return redirect_grid_route(
                    manifest,
                    agent.current_action(),
                    self.sim_time_ms,
                    target,
                    target_tile=target_tile,
                )
            _, tile = self._agent_arena_and_tile(agent)
            if tile is None and agent.location_id:
                spot = manifest.spot(agent.location_id)
                if spot is not None:
                    tile = (spot.tile.x, spot.tile.y)
            if tile is None:
                return None
            return grid_route(manifest, tile, target, target_tile=target_tile)
        routes = self.config_snapshot.get("routes", [])
        if agent.action_id and agent.action_type == "MOVE":
            return redirect_route(routes, agent.current_action(), self.sim_time_ms, target)
        if agent.location_id:
            return shortest_route(routes, agent.location_id, target)
        return None

    def _completion_error(self, command: CompleteActionCommand) -> str | None:
        if self.status in (RunStatus.FINISHED, RunStatus.FAILED):
            return "run_terminal"
        if self.status != RunStatus.RUNNING:
            return "invalid_run_state"
        if command.run_epoch != self.run_epoch:
            return "stale_epoch"
        agent = self.agents.get(command.agent_id)
        if agent is None:
            return "invalid_target"
        if command.action_id in agent.state.get("completed_action_ids", []):
            return None
        if command.agent_plan_version != agent.plan_version:
            return "stale_plan"
        if agent.action_id != command.action_id or agent.action_type not in ("MOVE", "TALK", "WAIT", "JOIN_ACTIVITY"):
            return "invalid_action"
        if command.due_sim_time_ms != agent.action_ends_at_ms or self.sim_time_ms < command.due_sim_time_ms:
            return "invalid_action"
        return None

    def validate(self, command: WorldCommand) -> ValidationResult:
        if command.run_id != self.run_id:
            return ValidationResult(allowed=False, reason="invalid_run")
        if isinstance(command, ProposeActionCommand):
            reason = self._proposal_error(command)
            return ValidationResult(allowed=reason is None, reason=reason)
        if isinstance(command, CompleteActionCommand):
            reason = self._completion_error(command)
            return ValidationResult(allowed=reason is None, reason=reason)
        if self.state.classify(command.kind) != Disposition.EXECUTE:
            reason = f"运行状态{self.status.value}不允许发布通知" if isinstance(command, PublishNoticeCommand) else "invalid_run_state"
            return ValidationResult(allowed=False, reason=reason)
        if isinstance(command, (PlaceObjectCommand, RemoveObjectCommand)):
            reason = self._object_error(command)
            return ValidationResult(allowed=reason is None, reason=reason)
        if isinstance(command, (ValidateConfigCommand, ResumeRunCommand)):
            if not (isinstance(command, ResumeRunCommand) and self.status == RunStatus.RUNNING):
                if not self._snapshot_valid():
                    return ValidationResult(allowed=False, reason="invalid_config")
        if isinstance(command, PublishNoticeCommand):
            if not command.content.strip():
                return ValidationResult(allowed=False, reason="通知内容不能为空")
            if len(command.content) > 2000:
                return ValidationResult(allowed=False, reason="通知内容不能超过2000字符")
            if not self.agent_ids:
                return ValidationResult(allowed=False, reason="当前运行没有可接收通知的角色")
            if set(command.recipient_agent_ids) - set(self.agent_ids):
                return ValidationResult(allowed=False, reason="通知收件人不属于当前运行")
        return ValidationResult(allowed=True)

    def _require(self, command: WorldCommand) -> None:
        if self._read_only:
            raise CommandRejected("read_only_world")
        self.result_reason = None
        validation = self.validate(command)
        if not validation.allowed:
            raise CommandRejected(validation.reason or "invalid_run_state")

    def _objects(self) -> ObjectService:
        options = settings_for(self.config_snapshot)
        return ObjectService(options, self.world_objects, self._grid_manifest() if options.enabled else None,
                             self._perception_config()["vision_radius_tiles"])

    def _object_actor(self, agent: AgentRuntime, *, observing: bool = False) -> Actor:
        return Actor(agent.agent_id, self._agent_arena_and_tile(agent)[1], not sleeping(agent),
                     not observing and self._is_observer_eligible(agent),
                     automated=agent.agent_id != player_id(self.config_snapshot))

    def _plan_object(self, command: PlaceObjectCommand | RemoveObjectCommand | ProposeActionCommand) -> Change:
        service = self._objects()
        if isinstance(command, PlaceObjectCommand):
            oid = uuid5(NAMESPACE_URL, f"{self.run_id}/objects/{command.command_id}")
            return service.place_object(
                oid=f"obj-{oid.hex}", tile=(command.tile_x, command.tile_y), name=command.name,
                description=command.description, portable=command.portable, visibility=command.visibility,
            )
        if isinstance(command, RemoveObjectCommand):
            return service.remove_object(command.object_id, command.version)
        p = command.proposal
        actor = self._object_actor(self.agents[p.agent_id])
        if p.new_object:
            if actor.automated or not actor.awake or not actor.idle or not actor.tile:
                raise CommandRejected("actor_busy")
            oid = uuid5(NAMESPACE_URL, f"{self.run_id}/objects/{command.command_id}")
            change = service.place_object(oid=f"obj-{oid.hex}", tile=actor.tile, **p.new_object.model_dump())
            return replace(change, agent_id=actor.agent_id)
        return service.interact(actor, action=p.action.value,
                                oid=p.target or "", version=p.object_version, hide=p.hide)

    def _object_error(self, command: PlaceObjectCommand | RemoveObjectCommand | ProposeActionCommand) -> str | None:
        try:
            self._plan_object(command)
        except CommandRejected as error:
            return str(error)
        return None

    def _commit_object(self, change: Change, command_id: str | None) -> EventDraft:
        payload = change.payload()
        apply_object_event(self.world_objects, change.kind, payload)
        self.objects_dirty = True
        return self._draft(change.kind, payload, command_id)

    def _scan_objects(self, command_id: str | None = None) -> list[EventDraft]:
        if not self.world_objects or self.status != RunStatus.RUNNING:
            return []
        service = self._objects()
        if not service.settings.reacts and not player_id(self.config_snapshot):
            return []
        actors = (self._object_actor(self.agents[aid], observing=True) for aid in sorted(self.agents))
        return [self._commit_object(change, command_id) for change in service.observations(actors)]

    def place_object(self, command: PlaceObjectCommand) -> tuple[EventDraft, ...]:
        self._require(command)
        placed = self._commit_object(self._plan_object(command), command.command_id)
        return (placed, *self._scan_objects(command.command_id))

    def remove_object(self, command: RemoveObjectCommand) -> tuple[EventDraft, ...]:
        self._require(command)
        return (self._commit_object(self._plan_object(command), command.command_id),)

    def _execute_object_action(self, agent: AgentRuntime, command: ProposeActionCommand) -> tuple[EventDraft, ...]:
        change = self._plan_object(command)
        self._apply_dynamic_schedule_updates(agent, command.proposal.schedule_updates)
        self.mark_agent_dirty(agent.agent_id)
        agent.plan_version += 1
        decision = self._build_decision_record(command.proposal)
        due = None if command.proposal.source == "human" else self.sim_time_ms + 1
        agent.plan.update(last_decision=decision, last_proposal_command_id=command.command_id,
                          next_evaluation_at_sim_time_ms=due)
        record = self._draft(EventType.DECISION_RECORDED, {
            "agent_id": agent.agent_id, **decision, "next_evaluation_at_sim_time_ms": due,
        }, command.command_id)
        event = self._commit_object(change, command.command_id)
        return (record, event, *self._scan_objects(command.command_id))

    def publish_notice(self, command: PublishNoticeCommand) -> tuple[EventDraft, ...]:
        self._require(command)
        requested = set(command.recipient_agent_ids)
        is_broadcast = not requested
        recipients = [agent_id for agent_id in self.agent_ids if is_broadcast or agent_id in requested]
        return (self._draft(EventType.NOTICE_PUBLISHED, {
            "content": command.content,
            "recipient_agent_ids": recipients,
            **({"perceived_agent_ids": [aid for aid in recipients if not sleeping(self.agents[aid])]}
               if self.config_snapshot.get("campus_clock") else {}),
            "is_broadcast": is_broadcast,
        }, command.command_id),)

    def record_rejection(self, command: WorldCommand, reason: str) -> tuple[EventDraft, ...]:
        if not isinstance(command, ProposeActionCommand):
            return ()
        return (self._draft(EventType.ACTION_REJECTED, {
            "agent_id": command.proposal.agent_id, "reason": reason,
            "schedule_id": getattr(command, "schedule_id", None),
            "run_epoch": self.run_epoch,
        }, command.command_id),)

    def validate_config(self, command: ValidateConfigCommand) -> tuple[EventDraft, ...]:
        self._require(command)
        if self.status == RunStatus.READY:
            self.result_reason = "already_ready"
            return ()
        self.status = self.state.transition(command.kind)
        return (self._draft(EventType.CONFIG_VALIDATED, {"status": self.status.value}, command.command_id),)

    def _lifecycle(self, command: WorldCommand, kind: EventType, reason: str) -> tuple[EventDraft, ...]:
        self.status = self.state.transition(command.kind)
        return (self._draft(kind, {"status": self.status.value, "run_epoch": self.run_epoch,
                                   "reason": reason}, command.command_id),)

    def start_run(self, command: StartRunCommand) -> tuple[EventDraft, ...]:
        self._require(command)
        if self.status == RunStatus.RUNNING:
            self.result_reason = "already_running"
            return ()
        self.has_started = True
        self.recovery_reason = None
        return self._lifecycle(command, EventType.RUN_STARTED, "user_start")

    def pause_run(self, command: PauseRunCommand) -> tuple[EventDraft, ...]:
        self._require(command)
        if self.status == RunStatus.PAUSED:
            self.result_reason = "already_paused"
            return ()
        return self._lifecycle(command, EventType.RUN_PAUSED, "user_pause")

    def resume_run(self, command: ResumeRunCommand) -> tuple[EventDraft, ...]:
        self._require(command)
        if self.status == RunStatus.RUNNING:
            self.result_reason = "already_running"
            return ()
        kind = EventType.RUN_RESUMED if self.has_started else EventType.RUN_STARTED
        self.has_started = True
        self.recovery_reason = None
        return self._lifecycle(command, kind, "user_resume")

    def stop_run(self, command: StopRunCommand) -> tuple[EventDraft, ...]:
        self._require(command)
        if self.status == RunStatus.FINISHED:
            self.result_reason = "already_finished"
            return ()
        self.run_epoch += 1
        events = list(self._lifecycle(command, EventType.RUN_STOPPED, "user_stop"))
        for agent in sorted(self.agents.values(), key=lambda item: item.agent_id):
            if agent.state.get("active_conversation") is not None or agent.state.get("chatting_with") is not None:
                conv = agent.state.get("active_conversation")
                conv_id = conv.get("conversation_id") if isinstance(conv, dict) else None
                self._release_conversation_lock(agent, None, mark_ended_conv_id=conv_id)
            if agent.action_id is None:
                continue
            action = agent.current_action()
            if agent.action_type == "MOVE":
                position = self._position_for_world(action_position(action, self.sim_time_ms))
                agent.position = position
                if self.sim_time_ms >= action["ends_at_ms"]:
                    agent.location_id = action["to_location_id"]
                elif self.sim_time_ms > action["started_at_ms"] or action.get("replaces_action_id"):
                    agent.location_id = None
            else:
                position = dict(agent.position)
                if agent.action_type == "JOIN_ACTIVITY":
                    agent.activity_id = None
            events.append(self._draft(EventType.ACTION_INTERRUPTED, {
                "agent_id": agent.agent_id, "action_id": agent.action_id,
                **self._experience(agent),
                "reason": "run_stopped", "position": position,
            }, command.command_id))
            self._clear_action(agent)
            agent.plan["next_evaluation_at_sim_time_ms"] = None
            self.mark_agent_dirty(agent.agent_id)
        return tuple(events)

    def consume_clock_events(self) -> tuple[EventDraft, ...]:
        drafts = tuple(self._clock_drafts)
        self._clock_drafts.clear()
        return drafts

    def _is_hybrid_v3(self) -> bool:
        return (
            self._schema_version() == 3
            and self.config_snapshot.get("simulation_mode") == "hybrid"
        )

    def _is_observer_eligible(self, agent: AgentRuntime) -> bool:
        return (
            agent.action_id is None
            and self._active_conversation(agent) is None
            and not self._is_partner_speaking_to(agent)
        )

    def _is_neighbor_interactable(self, observer_id: str, other: AgentRuntime) -> bool:
        if other.action_type == "MOVE":
            return False
        if other.action_type == "TALK" and other.action_payload.get("target_agent_id") != observer_id:
            return False
        other_conv = self._active_conversation(other)
        if other_conv is not None and other_conv.get("partner_agent_id") != observer_id:
            return False
        return True

    def _scan_perception(
        self,
        observer_ids: tuple[str, ...] | None = None,
        *,
        command_id: str | None = None,
    ) -> list[EventDraft]:
        human = player_id(self.config_snapshot)
        hybrid = self._is_hybrid_v3()
        if (not hybrid and not human) or self.status != RunStatus.RUNNING:
            return []
        perception = self._perception_config()
        radius = perception["vision_radius_tiles"]
        bandwidth = perception["attention_bandwidth"]
        cooldown_ms = perception["encounter_cooldown_ms"]

        positions: dict[str, tuple[str | None, tuple[int, int] | None]] = {
            agent_id: self._agent_arena_and_tile(agent)
            for agent_id, agent in self.agents.items()
        }
        arena_notes: dict[str, list[tuple[str, str]]] = {}
        for location in self.locations.values():
            if not location.arena_id:
                continue
            raw_notes = location.state.get("notes") or ()
            for entry in raw_notes:
                if not isinstance(entry, dict):
                    continue
                note_id = entry.get("note_id")
                text = entry.get("text")
                if isinstance(note_id, str) and isinstance(text, str) and text.strip():
                    arena_notes.setdefault(location.arena_id, []).append((note_id, text))

        targets = observer_ids if observer_ids is not None else tuple(sorted(self.agents))
        drafts: list[EventDraft] = []
        for agent_id in targets:
            observer = self.agents.get(agent_id)
            if observer is None or not self._is_observer_eligible(observer):
                continue
            arena_id, tile = positions.get(agent_id, (None, None))
            if arena_id is None or tile is None:
                continue

            cooldowns = dict(observer.state.get("encounter_cooldowns") or {})
            visible_neighbors: list[tuple[float, str]] = []
            for other_id, other in self.agents.items():
                if not hybrid and other_id != human:
                    continue
                if other_id == agent_id or sleeping(other) or not self._is_neighbor_interactable(agent_id, other):
                    continue
                other_arena, other_tile = positions.get(other_id, (None, None))
                if other_arena != arena_id or other_tile is None:
                    continue
                dist = hypot(tile[0] - other_tile[0], tile[1] - other_tile[1])
                if dist <= radius and self.sim_time_ms >= cooldowns.get(other_id, 0):
                    visible_neighbors.append((dist, other_id))
            visible_neighbors.sort(key=lambda item: (item[0], item[1]))
            selected_neighbors = [other_id for _, other_id in visible_neighbors[:bandwidth]]

            seen_notes = list(observer.state.get("seen_note_ids") or [])
            seen_set = set(seen_notes)
            new_notes: list[tuple[str, str]] = []
            for note_id, note_text in arena_notes.get(arena_id, []):
                if note_id not in seen_set:
                    new_notes.append((note_id, note_text))
            selected_notes = new_notes[-bandwidth:] if hybrid else []

            if not selected_neighbors and not selected_notes:
                continue

            if selected_neighbors:
                for other_id in selected_neighbors:
                    cooldowns[other_id] = self.sim_time_ms + cooldown_ms
                observer.state["encounter_cooldowns"] = cooldowns
            if selected_notes:
                seen_notes.extend(note_id for note_id, _ in selected_notes)
                observer.state["seen_note_ids"] = seen_notes[-MAX_SEEN_NOTE_IDS:]
            self.mark_agent_dirty(agent_id)

            drafts.append(self._draft(EventType.AGENT_OBSERVED, {
                "agent_id": agent_id,
                "arena_id": arena_id,
                "tile": {"x": tile[0], "y": tile[1]},
                "observed_agent_ids": selected_neighbors,
                "observed_notes": [note_text for _, note_text in selected_notes],
            }, command_id))
        return drafts

    def advance_time(self, elapsed_ms: int) -> bool:
        if self._read_only:
            raise CommandRejected("read_only_world")
        if type(elapsed_ms) is not int or elapsed_ms < 0:
            raise ValueError("elapsed_ms must be a nonnegative integer")
        if not self.state.can_advance() or elapsed_ms == 0:
            return False
        prev_bucket = self.sim_time_ms // PERCEPTION_SCAN_INTERVAL_MS
        self.sim_time_ms += elapsed_ms
        for agent in self.agents.values():
            if agent.action_id is not None and agent.action_type == "MOVE":
                agent.position = self._position_for_world(
                    action_position(agent.current_action(), self.sim_time_ms)
                )
                self.mark_agent_dirty(agent.agent_id)
        self._clock_drafts.clear()
        self._clock_drafts.extend(self._expire_stale_conversations())
        self._clock_drafts.extend(self._scan_objects())
        if self.sim_time_ms // PERCEPTION_SCAN_INTERVAL_MS > prev_bucket:
            self._clock_drafts.extend(self._scan_perception())
        return True

    def recover(self) -> tuple[EventDraft, ...]:
        if self.status in (RunStatus.FINISHED, RunStatus.FAILED):
            return ()
        previous = self.status
        self.recovery_reason = "restart_recovery"
        self.status = RunStatus.PAUSED
        if previous == RunStatus.PAUSED:
            return ()
        return (self._draft(EventType.RUN_PAUSED, {
            "status": self.status.value, "run_epoch": self.run_epoch,
            "reason": "restart_recovery", "recovered_from": previous.value,
        }),)

    def _interrupt_stationary_action(
        self, agent: AgentRuntime, reason: str, command_id: str
    ) -> EventDraft | None:
        if agent.action_id is None or agent.action_type not in ("WAIT", "JOIN_ACTIVITY"):
            return None
        old_id = agent.action_id
        experience = self._experience(agent)
        if agent.action_type == "JOIN_ACTIVITY":
            agent.activity_id = None
            if reason == "conversation_started" and self.config_snapshot.get("campus_clock"):
                agent.plan.update(next_evaluation_at_sim_time_ms=None, wake_reasons=[])
        self._clear_action(agent)
        return self._draft(EventType.ACTION_INTERRUPTED, {
            "agent_id": agent.agent_id,
            "action_id": old_id, **experience,
            "reason": reason,
            "position": dict(agent.position),
        }, command_id)

    def _experience(self, agent: AgentRuntime) -> dict:
        if not self.config_snapshot.get("campus_clock") or not agent.action_id:
            return {}
        p = agent.action_payload
        return {"experience": {
            "type": agent.action_type, "activity_kind": p.get("activity_kind"),
            "started_at_ms": agent.action_started_at_ms, "ended_at_ms": self.sim_time_ms,
            "location_id": agent.location_id, "description": p.get("description"),
            "from_location_id": p.get("from_location_id"), "to_location_id": p.get("to_location_id"),
            "activity_id": p.get("activity_id"), "conversation_id": p.get("conversation_id"),
            "routine_step": p.get("routine_step"),
        }}

    def _continue(self, agent: AgentRuntime, command: ProposeActionCommand) -> tuple[EventDraft, ...]:
        self.mark_agent_dirty(agent.agent_id)
        proposal = command.proposal
        self._apply_dynamic_schedule_updates(agent, proposal.schedule_updates)
        if proposal.source == "model":
            self._settle_due_model_schedules(agent)
        decision = self._build_decision_record(proposal)
        agent.plan.update(last_proposal_command_id=command.command_id, last_decision=decision)
        extra = {}
        if current := self._hosting(agent):
            clock = clock_for(self.config_snapshot)
            n = public.due_slot(current, clock, self.sim_time_ms)
            if n and (proposal.observed_at_ms is None or proposal.opportunity_index == n):
                extra = self._speech(current, agent, "continuation", n, proposal.message)
                if proposal.speech_outcome:
                    extra["speech_outcome"] = proposal.speech_outcome
        return (self._draft(EventType.DECISION_RECORDED, {
            "agent_id": agent.agent_id, **decision, "continue_current": agent.action_id, **extra,
        }, command.command_id),)

    def propose_action(self, command: ProposeActionCommand) -> tuple[EventDraft, ...]:
        self._require(command)
        proposal = command.proposal
        agent = self.agents[proposal.agent_id]
        clock = clock_for(self.config_snapshot)
        if not clock:
            return self._dispatch_action(command)
        hosting = self._hosting(agent)
        before = {i["schedule_id"]: i for i in self._base_schedule_items(agent.agent_id)}
        done = len(agent.plan.get("completed_schedule_ids", []))
        superseded = len(agent.plan.get("superseded_schedule_ids", []))
        if proposal.until_sim_time_ms:
            duration = proposal.until_sim_time_ms - self.sim_time_ms
            proposal = proposal.model_copy(update={"duration_ms": duration})
            command = command.model_copy(update={"proposal": proposal})
        elif proposal.deferred_join:
            remaining = self.activities[proposal.deferred_join].ends_at_ms - self.sim_time_ms
            proposal = proposal.model_copy(update={"duration_ms": min(proposal.duration_ms, remaining)})
            command = command.model_copy(update={"proposal": proposal})
        events = self._continue(agent, command) if proposal.continue_current else self._dispatch_action(command)
        if proposal.release_turn:
            partner = self.agents[proposal.release_partner]
            self._release_conversation_lock(agent, partner, mark_ended_conv_id=proposal.conversation_id)
            events += (self._draft(EventType.ACTION_INTERRUPTED, dict(
                agent_id=agent.agent_id, partner_agent_id=partner.agent_id, run_epoch=self.run_epoch,
                action_id=proposal.conversation_id, conversation_id=proposal.conversation_id,
                reason="conversation_failed", position=dict(agent.position)), command.command_id),)
        if hosting and agent.activity_id != hosting.activity_id:
            events = self._host_exit(hosting, events, command.command_id)
        after = {i["schedule_id"]: i for i in self._base_schedule_items(agent.agent_id)}
        delta = {
            "upsert": [v for k, v in after.items() if before.get(k) != v],
            "remove": sorted(before.keys() - after.keys()),
            "completed": agent.plan.get("completed_schedule_ids", [])[done:],
            "superseded": agent.plan.get("superseded_schedule_ids", [])[superseded:],
        }
        candidates = {}
        seen = set(agent.plan.get("host_reminders", []))
        remaining = self._schedule(agent.agent_id)
        if not sleeping(agent):
            observed = proposal.observed_at_ms if proposal.observed_at_ms is not None else self.sim_time_ms
            for item in self.config_snapshot.get("activities", []):
                aid = item["activity_id"]
                if item.get("host_agent_id") != agent.agent_id or aid in seen:
                    continue
                if item["starts_at_ms"] <= observed:
                    seen.add(aid)
                elif self.sim_time_ms < item["ends_at_ms"]:
                    candidates["host:" + aid] = item["starts_at_ms"]
            if seen:
                agent.plan["host_reminders"] = sorted(seen)
            current = self._hosting(agent)
            if current:
                for n, t in public.opportunities(current, clock).items():
                    if (n > current.state.get("consumed", 0) and t < agent.action_ends_at_ms
                            and self.sim_time_ms + clock.duration(10) <= current.ends_at_ms):
                        candidates["speech:" + current.activity_id] = t
                        break
            if remaining and not (current and remaining[0]["at_sim_time_ms"] <= self.sim_time_ms):
                candidates["schedule"] = remaining[0]["at_sim_time_ms"]
            if proposal.source != "human" and proposal.action in (ActionType.PICK_UP, ActionType.PLACE):
                candidates["reevaluate"] = self.sim_time_ms + 1
            if not proposal.release_turn and not agent.action_id and proposal.source == "rule" and self._active_conversation(agent) is None:
                candidates["reevaluate"] = self.sim_time_ms + 1
        due, reasons = next_evaluation(candidates)
        agent.plan.update(next_evaluation_at_sim_time_ms=due, wake_reasons=reasons)
        result = []
        for event in events:
            if event.type == EventType.DECISION_RECORDED:
                payload = {**event.payload, "schedule_delta": delta, "plan_version": agent.plan_version,
                           "next_evaluation_at_sim_time_ms": due, "wake_reasons": reasons,
                           **({"host_reminders": sorted(seen)} if seen else {})}
                event = EventDraft.model_validate({**event.model_dump(), "payload": payload})
            result.append(event)
        return tuple(result)

    def _dispatch_action(self, command: ProposeActionCommand) -> tuple[EventDraft, ...]:
        proposal = command.proposal
        agent = self.agents[proposal.agent_id]
        if proposal.action == ActionType.TALK:
            return self._execute_talk(agent, command)
        if proposal.action == ActionType.JOIN_ACTIVITY:
            return self._execute_join_activity(agent, command)
        if proposal.action == ActionType.WAIT:
            return self._execute_wait(agent, command)
        if proposal.action in (ActionType.PICK_UP, ActionType.PLACE):
            return self._execute_object_action(agent, command)
        if proposal.action == ActionType.MOVE:
            return self._execute_move(agent, command)
        raise CommandRejected("invalid_action")

    def _build_decision_record(self, proposal, *, default_emoji: str | None = None) -> dict:
        decision = {
            "source": proposal.source,
            "action": proposal.action.value,
            "target": proposal.target,
            "summary": proposal.summary,
            "memory_refs": list(proposal.memory_refs),
        }
        emoji = proposal.emoji if proposal.emoji is not None else default_emoji
        if emoji is not None or proposal.activity_description is not None or proposal.message is not None:
            decision["emoji"] = emoji
            decision["activity_description"] = proposal.activity_description
            if proposal.action == ActionType.JOIN_ACTIVITY and proposal.message:
                decision.update(summary="参与公共活动", activity_description=None)
            else:
                decision["message"] = proposal.message
        return decision

    def _settle_due_model_schedules(
        self, agent: AgentRuntime, *, active_schedule_id: str | None = None
    ) -> None:
        """Advance past-due schedules when a model explicitly chooses a non-TALK action."""
        completed = agent.plan.setdefault("completed_schedule_ids", [])
        superseded = agent.plan.setdefault("superseded_schedule_ids", [])
        for item in self._schedule(agent.agent_id):
            sid = item["schedule_id"]
            if sid == active_schedule_id:
                continue
            if item["at_sim_time_ms"] > self.sim_time_ms:
                break
            missed = agent.plan.get("missed_until_ms", -1) >= item["at_sim_time_ms"]
            if item["target_location_id"] == agent.location_id and not missed:
                if sid not in completed:
                    completed.append(sid)
            else:
                if sid not in superseded:
                    superseded.append(sid)
            self._remove_from_dynamic_schedule(agent, sid)

    def _execute_move(self, agent: AgentRuntime, command: ProposeActionCommand) -> tuple[EventDraft, ...]:
        self.mark_agent_dirty(agent.agent_id)
        proposal = command.proposal
        schedule_id = getattr(command, "schedule_id", None)
        previous_action = agent.current_action()
        previous_moving = previous_action is not None and previous_action.get("type") == "MOVE"
        destination = proposal.target
        if proposal.target_tile is not None:
            destination = self._tile_location(self._grid_manifest(), proposal.target_tile)
        same_destination = (previous_moving and proposal.target_tile is None
                            and destination == previous_action["to_location_id"])

        # Apply dynamic schedule updates BEFORE settling due items or computing next wake point.
        self._apply_dynamic_schedule_updates(agent, proposal.schedule_updates)

        # If a conversation responder chooses to MOVE in the inter-turn gap, release the pair's lock
        # and emit an ActionInterrupted(conversation_partner_left) for the left-behind partner.
        partner_left_event: EventDraft | None = None
        active_conv = self._active_conversation(agent)
        if active_conv is not None and active_conv.get("last_speaker_id") != agent.agent_id:
            conv_id = active_conv.get("conversation_id")
            partner_id = active_conv.get("partner_agent_id")
            partner = self.agents.get(partner_id) if partner_id else None
            self._release_conversation_lock(agent, partner, mark_ended_conv_id=conv_id)
            if partner is not None and isinstance(conv_id, str):
                partner_left_event = self._draft(EventType.ACTION_INTERRUPTED, {
                    "agent_id": partner.agent_id,
                    "action_id": conv_id,
                    "reason": "conversation_partner_left",
                    "position": dict(partner.position),
                    "conversation_id": conv_id,
                    "partner_agent_id": agent.agent_id,
                    "run_epoch": self.run_epoch,
                }, command.command_id)

        completed = agent.plan.setdefault("completed_schedule_ids", [])
        if previous_action is None or not same_destination:
            agent.plan_version += 1

        interrupted_schedule = agent.action_payload.get("schedule_id") if previous_moving else None
        if interrupted_schedule is not None:
            superseded = agent.plan.setdefault("superseded_schedule_ids", [])
            if interrupted_schedule not in superseded:
                superseded.append(interrupted_schedule)
            self._remove_from_dynamic_schedule(agent, interrupted_schedule)
        if proposal.source == "model":
            self._settle_due_model_schedules(agent, active_schedule_id=schedule_id)
        remaining_before = self._schedule(agent.agent_id)
        remaining = [item for item in remaining_before if item["schedule_id"] != schedule_id] if schedule_id is not None else remaining_before
        due = remaining[0]["at_sim_time_ms"] if remaining else None

        decision = self._build_decision_record(proposal)
        agent.plan.update({
            "next_evaluation_at_sim_time_ms": due,
            "last_proposal_command_id": command.command_id,
            "last_decision": decision,
        })
        events = [self._draft(EventType.DECISION_RECORDED, {
            "agent_id": agent.agent_id, **decision, "schedule_id": schedule_id,
            "next_evaluation_at_sim_time_ms": due,
        }, command.command_id)]
        if partner_left_event is not None:
            events.append(partner_left_event)

        if same_destination:
            if schedule_id is not None:
                agent.action_payload["schedule_id"] = schedule_id
            return tuple(events)

        segments = self._proposed_route(agent, destination, proposal.target_tile)
        replaced_id = None
        if previous_moving:
            agent.position = self._position_for_world(action_position(previous_action, self.sim_time_ms))
            replaced_id = previous_action["action_id"]
            events.append(self._draft(EventType.ACTION_INTERRUPTED, {
                "agent_id": agent.agent_id, "action_id": replaced_id,
                **self._experience(agent),
                "reason": "schedule_changed" if proposal.source == "rule" else "redirected",
                "position": dict(agent.position),
                "target_location_id": destination,
            }, command.command_id))
        elif previous_action is not None:
            replaced_id = previous_action["action_id"]
            interrupted = self._interrupt_stationary_action(agent, "action_replaced", command.command_id)
            if interrupted is not None:
                events.append(interrupted)

        if not segments:
            agent.location_id = destination
            self._clear_action(agent)
            if schedule_id is not None and schedule_id not in completed:
                completed.append(schedule_id)
            self._remove_from_dynamic_schedule(agent, schedule_id)
            # A redirect can land exactly on a slot centre. The interrupted
            # action records the physical position, this records the new spot.
            if previous_moving and self._schema_version() == 3:
                events.append(self._draft(EventType.AGENT_ARRIVED, {
                    "agent_id": agent.agent_id, "action_id": f"action-{uuid4().hex}",
                    "location_id": agent.location_id, "schedule_id": schedule_id,
                }, command.command_id))
            events.extend(self._scan_objects(command.command_id))
            return tuple(events)

        duration = sum(segment["duration_ms"] for segment in segments)
        agent.action_id = f"action-{uuid4().hex}"
        agent.action_type = "MOVE"
        agent.action_payload = {
            "from_location_id": agent.location_id,
            "to_location_id": destination,
            "segments": segments,
            "schedule_id": schedule_id,
        }
        if proposal.emoji is not None:
            agent.action_payload["emoji"] = proposal.emoji
        if replaced_id is not None:
            agent.action_payload["replaces_action_id"] = replaced_id
        agent.action_started_at_ms = self.sim_time_ms
        agent.action_ends_at_ms = self.sim_time_ms + duration
        started_payload = {
            "agent_id": agent.agent_id,
            **agent.current_action(),
            **({"target_tile": list(proposal.target_tile)} if proposal.target_tile is not None else {}),
            "schedule_id": schedule_id,
        }
        if proposal.emoji is not None:
            started_payload["emoji"] = proposal.emoji
        events.append(self._draft(EventType.ACTION_STARTED, started_payload, command.command_id))
        return tuple(events)

    def _wait_metadata(self, proposal) -> dict:
        if not self.config_snapshot.get("campus_clock"):
            return {}
        return {"activity_kind": proposal.activity_kind or "other", "routine_step": proposal.routine_step}

    def _execute_wait(self, agent: AgentRuntime, command: ProposeActionCommand) -> tuple[EventDraft, ...]:
        self.mark_agent_dirty(agent.agent_id)
        proposal = command.proposal
        schedule_id = getattr(command, "schedule_id", None)
        previous_action = agent.current_action()
        replacing_stationary = (
            proposal.source in ("model", "human")
            and agent.action_id is not None
            and agent.action_type in ("WAIT", "JOIN_ACTIVITY")
        )

        # Apply dynamic schedule updates BEFORE settling due items or computing next wake point.
        self._apply_dynamic_schedule_updates(agent, proposal.schedule_updates)

        completed = agent.plan.setdefault("completed_schedule_ids", [])
        remaining_before = self._schedule(agent.agent_id)
        if (
            proposal.source == "rule"
            and proposal.duration_ms is None
            and (previous_action is None or previous_action.get("type") in ("WAIT", "JOIN_ACTIVITY"))
            and schedule_id is not None
            and remaining_before
            and remaining_before[0]["at_sim_time_ms"] <= self.sim_time_ms
            and remaining_before[0]["target_location_id"] == agent.location_id
        ):
            if remaining_before[0]["at_sim_time_ms"] <= agent.plan.get("missed_until_ms", -1):
                agent.plan.setdefault("superseded_schedule_ids", []).append(schedule_id)
            elif schedule_id not in completed:
                completed.append(schedule_id)
            self._remove_from_dynamic_schedule(agent, schedule_id)
        if previous_action is None or replacing_stationary:
            agent.plan_version += 1

        note_entry: dict | None = None
        note_location_id = agent.location_id
        if proposal.location_note is not None and note_location_id in self.locations:
            note_entry = self.locations[note_location_id].append_note(
                agent.agent_id, proposal.location_note, self.sim_time_ms
            )
            self.mark_location_dirty(note_location_id)

        if proposal.source == "model":
            self._settle_due_model_schedules(agent)
        remaining = self._schedule(agent.agent_id)
        due = remaining[0]["at_sim_time_ms"] if remaining else None
        decision = self._build_decision_record(proposal)
        agent.plan.update({
            "next_evaluation_at_sim_time_ms": due,
            "last_proposal_command_id": command.command_id,
            "last_decision": decision,
        })
        decision_payload: dict = {
            "agent_id": agent.agent_id, **decision, "schedule_id": schedule_id,
            "next_evaluation_at_sim_time_ms": due,
        }
        if note_entry is not None:
            decision_payload["location_note"] = note_entry["text"]
            decision_payload["location_note_id"] = note_entry["note_id"]
            decision_payload["location_note_location_id"] = note_location_id
        events = [self._draft(EventType.DECISION_RECORDED, decision_payload, command.command_id)]

        if replacing_stationary:
            interrupted = self._interrupt_stationary_action(agent, "action_replaced", command.command_id)
            if interrupted is not None:
                events.append(interrupted)

        if proposal.duration_ms is not None:
            arena_id, _ = self._agent_arena_and_tile(agent)
            description = proposal.activity_description or proposal.summary
            agent.action_id = f"action-{uuid4().hex}"
            agent.action_type = "WAIT"
            agent.action_payload = {
                **self._wait_metadata(proposal),
                "description": description,
                "emoji": proposal.emoji,
                "location_id": agent.location_id,
                "arena_id": arena_id,
                "location_note": proposal.location_note,
            }
            agent.action_started_at_ms = self.sim_time_ms
            agent.action_ends_at_ms = self.sim_time_ms + proposal.duration_ms
            wait_started_payload: dict = {
                "agent_id": agent.agent_id,
                "action_id": agent.action_id,
                "type": "WAIT",
                **self._wait_metadata(proposal),
                "description": description,
                "emoji": proposal.emoji,
                "location_id": agent.location_id,
                "arena_id": arena_id,
                "started_at_ms": agent.action_started_at_ms,
                "ends_at_ms": agent.action_ends_at_ms,
            }
            if note_entry is not None:
                wait_started_payload["location_note"] = note_entry["text"]
                wait_started_payload["location_note_id"] = note_entry["note_id"]
            events.append(self._draft(EventType.ACTION_STARTED, wait_started_payload, command.command_id))
        return tuple(events)

    def _execute_talk(self, agent: AgentRuntime, command: ProposeActionCommand) -> tuple[EventDraft, ...]:
        proposal = command.proposal
        target_agent = self.agents[proposal.target]
        self.mark_agent_dirty(agent.agent_id)
        self.mark_agent_dirty(target_agent.agent_id)
        dialogue = self._dialogue_config()
        turn_duration_ms = dialogue["turn_duration_ms"]
        max_turns = dialogue["max_turns"]
        emoji = proposal.emoji if proposal.emoji is not None else "💬"

        # Apply dynamic schedule updates (e.g. real-time adjustment during chat),
        # while NEVER auto-superseding due schedules mid-conversation.
        self._apply_dynamic_schedule_updates(agent, proposal.schedule_updates)

        events: list[EventDraft] = []
        # Gracefully interrupt stationary WAIT/JOIN_ACTIVITY on either participant
        for participant in (agent, target_agent):
            interrupted = self._interrupt_stationary_action(participant, "conversation_started", command.command_id)
            if interrupted is not None:
                if participant is target_agent:
                    target_agent.plan_version += 1
                    interrupted = EventDraft.model_validate({**interrupted.model_dump(), "payload": {
                        **interrupted.payload, "plan_version": target_agent.plan_version}})
                events.append(interrupted)

        # Resolve or create conversation_id & turn
        actor_conv = self._active_conversation(agent)
        if proposal.conversation_id is not None:
            conv_id = proposal.conversation_id
            existing = self._conversation_history_lookup(conv_id)
            turn = (existing["turn"] + 1) if existing is not None else 1
        elif actor_conv is not None and actor_conv.get("partner_agent_id") == target_agent.agent_id:
            conv_id = actor_conv["conversation_id"]
            turn = actor_conv["turn"] + 1
        else:
            conv_id = f"conv-{uuid4().hex}"
            turn = 1

        ended = bool(proposal.end_conversation or turn >= max_turns)
        agent.plan_version += 1

        remaining = self._schedule(agent.agent_id)
        due = remaining[0]["at_sim_time_ms"] if remaining else None
        decision = self._build_decision_record(proposal, default_emoji=emoji)
        agent.plan.update({
            "next_evaluation_at_sim_time_ms": due,
            "last_proposal_command_id": command.command_id,
            "last_decision": decision,
        })
        events.insert(0, self._draft(EventType.DECISION_RECORDED, {
            "agent_id": agent.agent_id, **decision, "schedule_id": None,
            "next_evaluation_at_sim_time_ms": due,
        }, command.command_id))

        actor_arena, _ = self._agent_arena_and_tile(agent)
        action_id = f"action-{uuid4().hex}"
        ends_at_ms = self.sim_time_ms + turn_duration_ms
        with_player = player_id(self.config_snapshot) in (agent.agent_id, target_agent.agent_id)
        grace = PLAYER_GRACE_MS if with_player else CONVERSATION_REPLY_GRACE_MS
        locked_until_ms = ends_at_ms if ended else ends_at_ms + grace

        agent.action_id = action_id
        agent.action_type = "TALK"
        agent.action_payload = {
            "target_agent_id": target_agent.agent_id,
            "conversation_id": conv_id,
            "turn": turn,
            "end_conversation": ended,
            "description": proposal.message,
            "emoji": emoji,
            "location_id": agent.location_id,
            "arena_id": actor_arena,
        }
        agent.action_started_at_ms = self.sim_time_ms
        agent.action_ends_at_ms = ends_at_ms

        history_meta = {
            "participants": sorted([agent.agent_id, target_agent.agent_id]),
            "turn": turn,
            "ended": ended,
            "last_speaker_id": agent.agent_id,
        }
        self._record_conversation_meta(agent, conv_id, history_meta)
        self._record_conversation_meta(target_agent, conv_id, history_meta)

        agent.state["chatting_with"] = target_agent.agent_id
        agent.state["active_conversation"] = {
            "conversation_id": conv_id,
            "partner_agent_id": target_agent.agent_id,
            "turn": turn,
            "last_speaker_id": agent.agent_id,
            "ended": ended,
            "locked_until_ms": locked_until_ms,
        }
        target_agent.state["chatting_with"] = agent.agent_id
        target_agent.state["active_conversation"] = {
            "conversation_id": conv_id,
            "partner_agent_id": agent.agent_id,
            "turn": turn,
            "last_speaker_id": agent.agent_id,
            "ended": ended,
            "locked_until_ms": locked_until_ms,
        }

        events.append(self._draft(EventType.ACTION_STARTED, {
            "agent_id": agent.agent_id,
            "action_id": action_id,
            "type": "TALK",
            "target_agent_id": target_agent.agent_id,
            "conversation_id": conv_id,
            "turn": turn,
            "end_conversation": ended,
            **({"locked_until_ms": locked_until_ms} if with_player else {}),
            "description": proposal.message,
            "emoji": emoji,
            "started_at_ms": self.sim_time_ms,
            "ends_at_ms": ends_at_ms,
        }, command.command_id))

        overheard_ids: list[str] = []
        if proposal.aloud:
            for other in self.agents.values():
                if other.agent_id in (agent.agent_id, target_agent.agent_id) or sleeping(other):
                    continue
                if self._schema_version() == 3:
                    if other.action_id and other.action_type == "MOVE":
                        other_arena = self._position_for_world(
                            action_position(other.current_action(), self.sim_time_ms)
                        ).get("arena_id")
                    else:
                        other_arena, _ = self._agent_arena_and_tile(other)
                    if actor_arena is not None and other_arena == actor_arena:
                        overheard_ids.append(other.agent_id)
                elif agent.location_id is not None and other.location_id == agent.location_id:
                    overheard_ids.append(other.agent_id)
            overheard_ids.sort()

        message_payload = {
            "conversation_id": conv_id,
            "turn": turn,
            "from_agent_id": agent.agent_id,
            "to_agent_id": target_agent.agent_id,
            "message": proposal.message,
            "end_conversation": ended,
            "location_id": agent.location_id,
            "arena_id": actor_arena,
            "position": dict(agent.position),
            "emoji": emoji,
        }
        if proposal.aloud:
            message_payload["aloud"] = True
            message_payload["overheard_agent_ids"] = overheard_ids
        events.append(self._draft(EventType.MESSAGE_DELIVERED, message_payload, command.command_id))
        return tuple(events)

    def _execute_join_activity(self, agent: AgentRuntime, command: ProposeActionCommand) -> tuple[EventDraft, ...]:
        proposal = command.proposal
        activity = self._resolve_activity(proposal.target)
        assert activity is not None

        # Apply dynamic schedule updates BEFORE settling due items or computing next wake point.
        self._apply_dynamic_schedule_updates(agent, proposal.schedule_updates)

        interrupted = self._interrupt_stationary_action(agent, "action_replaced", command.command_id)
        if activity.add_participant(agent.agent_id):
            self.mark_activity_dirty(activity.activity_id)
        self.mark_agent_dirty(agent.agent_id)
        agent.plan_version += 1
        agent.activity_id = activity.activity_id

        note_entry: dict | None = None
        note_location_id = agent.location_id or activity.location_id
        if proposal.location_note is not None and note_location_id in self.locations:
            note_entry = self.locations[note_location_id].append_note(
                agent.agent_id, proposal.location_note, self.sim_time_ms
            )
            self.mark_location_dirty(note_location_id)

        if clock := clock_for(self.config_snapshot):
            duration_ms = min(proposal.duration_ms or clock.duration(1440), activity.ends_at_ms - self.sim_time_ms)
        elif proposal.duration_ms is not None:
            duration_ms = proposal.duration_ms
        elif activity.ends_at_ms > self.sim_time_ms:
            duration_ms = min(MAX_TIMED_ACTION_DURATION_MS, max(1, activity.ends_at_ms - self.sim_time_ms))
        else:
            duration_ms = DEFAULT_ACTIVITY_JOIN_DURATION_MS

        actor_arena, _ = self._agent_arena_and_tile(agent)
        if actor_arena is None and activity.location_id in self.locations:
            actor_arena = self.locations[activity.location_id].arena_id
        description = proposal.activity_description or activity.name
        emoji = proposal.emoji if proposal.emoji is not None else "🎉"

        if proposal.source == "model":
            self._settle_due_model_schedules(agent)
        remaining = self._schedule(agent.agent_id)
        due = remaining[0]["at_sim_time_ms"] if remaining else None
        decision = self._build_decision_record(proposal, default_emoji=emoji)
        agent.plan.update({
            "next_evaluation_at_sim_time_ms": due,
            "last_proposal_command_id": command.command_id,
            "last_decision": decision,
        })

        action_id = f"action-{uuid4().hex}"
        agent.action_id = action_id
        agent.action_type = "JOIN_ACTIVITY"
        agent.action_payload = {
            "activity_id": activity.activity_id,
            "location_id": agent.location_id or activity.location_id,
            "arena_id": actor_arena,
            "description": description,
            "emoji": emoji,
            "location_note": proposal.location_note,
        }
        agent.action_started_at_ms = self.sim_time_ms
        agent.action_ends_at_ms = self.sim_time_ms + duration_ms

        decision_payload: dict = {
            "agent_id": agent.agent_id, **decision, "schedule_id": None,
            "next_evaluation_at_sim_time_ms": due,
        }
        if note_entry is not None:
            decision_payload["location_note"] = note_entry["text"]
            decision_payload["location_note_id"] = note_entry["note_id"]
            decision_payload["location_note_location_id"] = note_location_id
        events = [self._draft(EventType.DECISION_RECORDED, decision_payload, command.command_id)]
        if interrupted is not None:
            events.append(interrupted)
        join_started_payload: dict = {
            "agent_id": agent.agent_id,
            "action_id": action_id,
            "type": "JOIN_ACTIVITY",
            "activity_id": activity.activity_id,
            "location_id": agent.location_id or activity.location_id,
            "arena_id": actor_arena,
            "description": description,
            "emoji": emoji,
            "started_at_ms": agent.action_started_at_ms,
            "ends_at_ms": agent.action_ends_at_ms,
        }
        join_started_payload["participant_count"] = len(activity.participants)
        cfg = self._activity_config(activity.activity_id)
        if cfg.get("activity_type"):
            role = "host" if cfg.get("host_agent_id") == agent.agent_id else "participant"
            agent.action_payload["activity_role"] = join_started_payload["activity_role"] = role
            if role == "host":
                join_started_payload.update(self._open_activity(activity, agent, proposal.message))
        if note_entry is not None:
            join_started_payload["location_note"] = note_entry["text"]
            join_started_payload["location_note_id"] = note_entry["note_id"]
        events.append(self._draft(EventType.ACTION_STARTED, join_started_payload, command.command_id))
        return tuple(events)

    @staticmethod
    def _clear_action(agent: AgentRuntime) -> None:
        agent.action_id = None
        agent.action_type = None
        agent.action_payload = {}
        agent.action_started_at_ms = None
        agent.action_ends_at_ms = None

    def complete_action(self, command: CompleteActionCommand) -> tuple[EventDraft, ...]:
        self._require(command)
        agent = self.agents[command.agent_id]
        if command.action_id in agent.state.get("completed_action_ids", []):
            self.result_reason = "already_completed"
            return ()
        self.mark_agent_dirty(agent.agent_id)
        action_type = agent.action_type
        action = agent.current_action()
        payload = dict(agent.action_payload)
        experience = self._experience(agent)
        if self.config_snapshot.get("campus_clock"):
            # Completion has its own committed stimulus. Never enqueue a second wake for the same tick.
            agent.plan.update(next_evaluation_at_sim_time_ms=None, wake_reasons=[])
        if sleeping(agent):
            agent.plan["sleep_through_seq"] = self.last_seq
            agent.plan["missed_until_ms"] = self.sim_time_ms
        if payload.get("routine_step"):
            agent.plan["last_routine_step"] = payload["routine_step"]

        if action_type == "MOVE":
            agent.position = self._position_for_world(action_position(action, self.sim_time_ms))
            agent.location_id = action["to_location_id"]
            schedule_id = payload.get("schedule_id")
            completed = agent.plan.setdefault("completed_schedule_ids", [])
            if schedule_id is not None and schedule_id not in completed:
                completed.append(schedule_id)
            self._remove_from_dynamic_schedule(agent, schedule_id)
            agent.state.setdefault("completed_action_ids", []).append(command.action_id)
            self._clear_action(agent)
            events: list[EventDraft] = [self._draft(EventType.AGENT_ARRIVED, {
                "agent_id": agent.agent_id, "action_id": command.action_id,
                "location_id": agent.location_id, "schedule_id": schedule_id, **experience,
                **({"arena_id": agent.position.get("arena_id")}
                   if agent.agent_id == player_id(self.config_snapshot) else {}),
            }, command.command_id)]
            events.extend(self._scan_objects(command.command_id))
            arrived_arena, _ = self._agent_arena_and_tile(agent)
            if arrived_arena is not None and (self._is_hybrid_v3() or player_id(self.config_snapshot)):
                same_arena_ids = tuple(sorted(
                    aid for aid, other in self.agents.items()
                    if self._agent_arena_and_tile(other)[0] == arrived_arena
                ))
                events.extend(self._scan_perception(observer_ids=same_arena_ids, command_id=command.command_id))
            return tuple(events)

        # Non-MOVE timed action completion: TALK | WAIT | JOIN_ACTIVITY
        if action_type == "JOIN_ACTIVITY":
            agent.activity_id = None

        conv_id = payload.get("conversation_id")
        partner_id = payload.get("target_agent_id")
        conversation_released = False
        if action_type == "TALK":
            completed_turn = payload.get("turn")
            partner = self.agents.get(partner_id) if partner_id else None
            active_conv = agent.state.get("active_conversation")
            if isinstance(active_conv, dict) and active_conv.get("conversation_id") == conv_id:
                partner_still_talking = (
                    partner is not None
                    and partner.action_type == "TALK"
                    and partner.action_payload.get("conversation_id") == conv_id
                )
                same_turn = active_conv.get("turn") == completed_turn
                should_release = (
                    not partner_still_talking
                    and same_turn
                    and (active_conv.get("ended", False) or self.sim_time_ms >= active_conv.get("locked_until_ms", 0))
                )
                if should_release:
                    self._release_conversation_lock(agent, partner, mark_ended_conv_id=conv_id)
                    conversation_released = True

        agent.state.setdefault("completed_action_ids", []).append(command.action_id)
        self._clear_action(agent)
        arena_id = payload.get("arena_id")
        if arena_id is None:
            arena_id, _ = self._agent_arena_and_tile(agent)
        completed_payload: dict = {
            **experience,
            "agent_id": agent.agent_id,
            "action_id": command.action_id,
            "type": action_type,
            "location_id": agent.location_id,
            "arena_id": arena_id,
            "conversation_id": conv_id,
        }
        if action_type == "TALK" and conversation_released:
            completed_payload.update({
                "partner_agent_id": partner_id,
                "conversation_ended": True,
                "end_reason": "completed",
            })
        events = (self._draft(EventType.ACTION_COMPLETED, completed_payload, command.command_id),)
        if payload.get("activity_role") == "host":
            events = self._host_exit(self.activities[payload["activity_id"]], events, command.command_id)
        return (*events, *self._scan_objects(command.command_id))

    def create_memento(self) -> WorldMemento:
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

    @classmethod
    def from_memento(
        cls,
        memento: WorldMemento,
        *,
        read_only: bool,
        config_snapshot: dict | None = None,
    ) -> "CampusWorld":
        decoded = deserialize_world_entities(memento)
        world = cls(
            run_id=decoded["run_id"],
            status=decoded["status"],
            sim_time_ms=decoded["sim_time_ms"],
            run_epoch=decoded["run_epoch"],
            last_seq=decoded["last_seq"],
            agent_ids=tuple(sorted(decoded["agents"])),
            config_snapshot=dict(config_snapshot or {}),
            agents=decoded["agents"],
            locations=decoded["locations"],
            recovery_reason=decoded["recovery_reason"],
            has_started=decoded["has_started"],
            activities=decoded["activities"],
            world_objects=decoded["world_objects"],
        )
        world._read_only = bool(read_only)
        return world

    def apply_event(self, event: DomainEvent) -> None:
        projected = ReplayWorldState(
            run_id=self.run_id,
            status=self.status,
            sim_time_ms=self.sim_time_ms,
            run_epoch=self.run_epoch,
            last_seq=self.last_seq,
            config_snapshot=self.config_snapshot,
            recovery_reason=self.recovery_reason,
            has_started=self.has_started,
            agents=self.agents,
            locations=self.locations,
            activities=self.activities,
            world_objects=self.world_objects,
        )
        DEFAULT_REPLAY_PROJECTOR.apply(projected, event)
        self.status = projected.status
        self.sim_time_ms = projected.sim_time_ms
        self.run_epoch = projected.run_epoch
        self.last_seq = projected.last_seq
        self.recovery_reason = projected.recovery_reason
        self.has_started = projected.has_started

    def close_location(self, command: CloseLocationCommand) -> tuple[EventDraft, ...]:
        raise NotImplementedError("Location closure is outside W2")

    def change_activity_time(self, command: ChangeActivityTimeCommand) -> tuple[EventDraft, ...]:
        raise NotImplementedError("Activity changes are outside W2")
