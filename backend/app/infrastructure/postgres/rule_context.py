"""One coherent, actor-scoped decision context reader + non-world-locked memory updates."""
from collections.abc import Mapping, Sequence
from math import hypot

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.player import player_id
from app.domain.world_objects import load_objects, perceived_objects, settings_for
from app.cognition.memory import CandidateMemory, MemoryRetriever, build_query_text
from app.domain.campus_world import normalize_schedule_item
from app.domain.decisions import (
    ActiveConversationView, ConversationTurnView, CurrentMoveAction, DecisionContext,
    KnownActivityView, KnownLocation, MemoryImportanceUpdate, NearbyAgentView,
    OngoingStationaryAction, RuleScheduleItem,
)
from app.domain.campus_clock import clock_for, meal_hours_for, sleeping
from app.domain.maps import MapNotFoundError, load_map_manifest
from app.infrastructure.postgres.models import (
    Activity, AgentState, EventRecord, LocationState, Memory, Run,
)
from app.infrastructure.postgres.budget import campus_history, quota
from app.infrastructure.postgres.cognitive import load_personal, long_term
from app.infrastructure.postgres.observations import ensure_experiences
from app.infrastructure.postgres.repositories import RunNotFound
from app.domain import activities as public

MAX_CANDIDATE_MEMORIES = 200
MAX_CONVERSATION_HISTORY_TURNS = 8


class RuleActorNotFound(LookupError):
    pass


def _agent_status(row: AgentState, sim_time_ms: int) -> tuple[str, str | None]:
    if row.action_id is not None:
        if row.action_type == "MOVE":
            return "moving", None
        if row.action_type == "TALK":
            return "talking", None
        if row.action_type == "WAIT":
            return "waiting", row.action_payload.get("description")
        if row.action_type == "JOIN_ACTIVITY":
            if row.action_payload.get("activity_role") == "host":
                return "in_activity", "正在主持，不可搭话"
            return "in_activity", row.action_payload.get("description")
    active_conv = row.state.get("active_conversation") if isinstance(row.state, dict) else None
    if isinstance(active_conv, dict) and sim_time_ms < active_conv.get("locked_until_ms", 0):
        return "talking", None
    return "idle", None


def _agent_arena_tile(
    row: AgentState,
    locations_by_id: dict[str, LocationState],
) -> tuple[str | None, tuple[int, int] | None]:
    pos = row.position if isinstance(row.position, dict) else {}
    arena_id = pos.get("arena_id")
    tile: tuple[int, int] | None = None
    if "tile_x" in pos and "tile_y" in pos:
        tile = (int(pos["tile_x"]), int(pos["tile_y"]))
    loc = locations_by_id.get(row.location_id) if row.location_id else None
    if loc is not None and isinstance(loc.state, dict):
        if arena_id is None:
            arena_id = loc.state.get("arena_id")
        raw_tile = loc.state.get("tile")
        if tile is None and isinstance(raw_tile, dict) and "x" in raw_tile and "y" in raw_tile:
            tile = (int(raw_tile["x"]), int(raw_tile["y"]))
    return arena_id, tile


def is_broadcast_notice(payload: Mapping | None, all_agent_ids: Sequence[str] = ()) -> bool:
    """Identify broadcast vs targeted notices, with backward-compatible inference for legacy events."""
    if not isinstance(payload, Mapping):
        return False
    explicit = payload.get("is_broadcast")
    if isinstance(explicit, bool):
        return explicit
    recipients = payload.get("recipient_agent_ids")
    if not isinstance(recipients, (list, tuple)) or not recipients:
        return True
    if len(all_agent_ids) > 1:
        return set(all_agent_ids).issubset(set(recipients))
    return False


def _should_allow_model(
    *,
    llm_enabled: bool,
    schema_version: object,
    simulation_mode: str,
    agent_tier: str,
    agent_id: str,
    trigger_event_type: str | None,
    trigger_payload: Mapping | None,
    all_agent_ids: Sequence[str] = (),
) -> bool:
    if not llm_enabled or schema_version != 3 or simulation_mode != "hybrid":
        return False
    if agent_tier == "background":
        if trigger_event_type == "MessageDelivered" and isinstance(trigger_payload, Mapping):
            return trigger_payload.get("to_agent_id") == agent_id
        if trigger_event_type == "NoticePublished" and isinstance(trigger_payload, Mapping):
            if is_broadcast_notice(trigger_payload, all_agent_ids):
                return False
            recipients = trigger_payload.get("recipient_agent_ids") or ()
            return agent_id in recipients
        return False
    return True


def _partner_display_name(
    data: dict,
    actor_id: str | None,
    profiles: dict[str, dict],
) -> str:
    agent_id = data.get("agent_id")
    partner_id = data.get("partner_agent_id")
    if actor_id is not None and actor_id == partner_id:
        other_id = agent_id
    else:
        other_id = partner_id or agent_id
    if isinstance(other_id, str) and other_id:
        return str(profiles.get(other_id, {}).get("name", other_id))
    return "同伴"


def _build_trigger_summary(
    trigger_type: str | None,
    payload: Mapping | None,
    profiles: dict[str, dict],
    locations_by_id: dict[str, LocationState],
    *,
    actor_id: str | None = None,
    next_schedule: RuleScheduleItem | None = None,
) -> str | None:
    if not trigger_type:
        return None
    data = payload if isinstance(payload, Mapping) else {}
    if trigger_type == "ActionStarted" and data.get("activity_transition"):
        transition = "正式开场" if data["activity_transition"] == "opening" else "恢复"
        return f"区域内活动 {data['activity_id']} 已{transition}，可自由选择参加或继续原行动"
    if trigger_type == "Reminder":
        return "已有约定临近，请根据自己的情况决定是否继续、改期或沟通。"
    if trigger_type == "ScheduleDue":
        if next_schedule is not None:
            loc_name = (
                locations_by_id[next_schedule.target_location_id].name
                if next_schedule.target_location_id in locations_by_id
                else next_schedule.target_location_id
            )
            prio = {"high": "高", "normal": "中", "low": "低"}.get(next_schedule.priority, "中")
            desc = f"「{next_schedule.description}」" if next_schedule.description else ""
            return (
                f"计划日程已到点：前往{loc_name}{desc}（优先级：{prio}），"
                "请权衡是执行该日程、调整时间/取消还是继续当前行动"
            )
        return "计划日程已到点，请结合后续日程与当前状态决定下一步行动"
    if trigger_type == "MessageDelivered":
        speaker = profiles.get(str(data.get("from_agent_id", "")), {}).get("name", data.get("from_agent_id", "同伴"))
        if (
            actor_id is not None
            and actor_id not in (data.get("from_agent_id"), data.get("to_agent_id"))
            and actor_id in (data.get("overheard_agent_ids") or ())
        ):
            target = profiles.get(str(data.get("to_agent_id", "")), {}).get("name", data.get("to_agent_id", "同伴"))
            return f"在同区域听到{speaker}当众对{target}说：{data.get('message', '')}"
        return f"收到{speaker}发来的消息：{data.get('message', '')}"
    if trigger_type == "NoticePublished":
        return f"收到校园通知：{data.get('content', '')}"
    if trigger_type == "ObjectObserved":
        return "刚发现一件物体，请按当前可见清单决定行动"
    if trigger_type == "AgentObserved":
        seen_ids = data.get("observed_agent_ids") or ()
        seen_names = [profiles.get(aid, {}).get("name", aid) for aid in seen_ids if isinstance(aid, str)]
        notes = data.get("observed_notes") or ()
        chunks: list[str] = []
        if seen_names:
            chunks.append(f"看到周边角色：{'、'.join(seen_names)}")
        if notes:
            chunks.append(f"发现环境便签：{'；'.join(str(n) for n in notes)}")
        return "，".join(chunks) or "观察到周边环境变化"
    if trigger_type == "AgentArrived":
        loc_id = data.get("location_id")
        loc_name = locations_by_id[loc_id].name if isinstance(loc_id, str) and loc_id in locations_by_id else loc_id
        return f"刚抵达{loc_name or '目标地点'}"
    if trigger_type == "ActionCompleted":
        action_kind = data.get("type", "")
        if action_kind == "TALK" and data.get("conversation_ended"):
            partner_name = _partner_display_name(data, actor_id, profiles)
            return f"你刚与{partner_name}结束了对话，请结合刚获得的新情报与后续日程决定下一步行动（避免原地重复搭话）"
        if action_kind == "WAIT":
            return "刚完成了停留活动，请结合当前情况与后续日程决定下一步行动"
        if action_kind == "JOIN_ACTIVITY":
            return "刚完成了校园活动，请结合当前情况与后续日程决定下一步行动"
        return f"刚完成动作 {action_kind}"
    if trigger_type == "ActionInterrupted":
        reason = data.get("reason")
        partner_name = _partner_display_name(data, actor_id, profiles)
        if reason == "conversation_partner_left":
            return f"{partner_name}已离开并结束了刚才的对话，请结合当前情况与后续日程决定下一步行动（避免追着重复搭话）"
        if reason == "conversation_timeout":
            return f"与{partner_name}的对话因等待回复超时已自动结束，请结合当前情况与后续日程决定下一步行动（避免原地重复搭话）"
        return "当前动作已中断，请决定下一步行动"
    if trigger_type == "RunStarted":
        return "仿真刚刚开始，制定当前行动"
    if trigger_type == "RunResumed":
        return "仿真恢复运行"
    return trigger_type


class PostgresMemoryStore:
    """Short non-world-locked transactions for embedding backfill and importance write-back."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def save_embeddings(
        self,
        run_id: str,
        agent_id: str,
        updates: Sequence[tuple[str, list[float], str]],
    ) -> int:
        if not updates:
            return 0
        updated = 0
        async with self.sessions.begin() as session:
            for memory_id, vector, model_name in updates:
                res = await session.execute(
                    update(Memory)
                    .where(
                        Memory.run_id == run_id,
                        Memory.agent_id == agent_id,
                        Memory.memory_id == memory_id,
                    )
                    .values(embedding=vector, embedding_model=model_name)
                )
                updated += int(res.rowcount or 0)
        return updated

    async def update_importances(
        self,
        run_id: str,
        agent_id: str,
        updates: Sequence[MemoryImportanceUpdate],
    ) -> int:
        if not updates:
            return 0
        updated = 0
        async with self.sessions.begin() as session:
            for item in updates:
                if not (1 <= item.importance <= 10):
                    continue
                res = await session.execute(
                    update(Memory)
                    .where(
                        Memory.run_id == run_id,
                        Memory.agent_id == agent_id,
                        Memory.memory_id == item.memory_id,
                    )
                    .values(importance=item.importance)
                )
                updated += int(res.rowcount or 0)
        return updated


class PostgresRuleContextReader:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        llm_enabled: bool = False,
        personal_enabled: bool = False,
        memory_retriever: MemoryRetriever | None = None,
    ) -> None:
        self.sessions = sessions
        self.llm_enabled = llm_enabled
        self.personal_enabled = personal_enabled
        self.memory_retriever = memory_retriever or MemoryRetriever()

    def retriever_for(self, personal: bool) -> MemoryRetriever:
        # Never attach the server's embedding adapter or vector writer to personal runs.
        return MemoryRetriever() if personal else self.memory_retriever

    async def load(
        self,
        run_id: str,
        agent_id: str,
        *,
        trigger_event_id: str | None = None,
        trigger_event_type: str | None = None,
    ) -> DecisionContext:
        # Phase A: short consistent read transaction under FOR SHARE; zero external I/O.
        async with self.sessions() as session, session.begin():
            run = (await session.scalars(select(Run).where(
                Run.run_id == run_id,
            ).with_for_update(read=True))).one_or_none()
            if run is None:
                raise RunNotFound(run_id)
            all_agents = (await session.scalars(select(AgentState).where(
                AgentState.run_id == run_id,
            ).order_by(AgentState.agent_id))).all()
            agents_by_id = {row.agent_id: row for row in all_agents}
            actor = agents_by_id.get(agent_id)
            if actor is None:
                raise RuleActorNotFound(agent_id)

            config = run.config_snapshot
            personal = config.get("model_access")
            clock = clock_for(config)
            last_step = actor.plan.get("last_routine_step")
            missed_until = actor.plan.get("missed_until_ms")
            request_history = await campus_history(session, run, actor, clock) if clock else {}
            if clock and not config.get("cognition"):
                await ensure_experiences(session, run, agent_id)
            profiles = {profile["agent_id"]: profile for profile in config.get("agents", [])}
            profile = profiles.get(agent_id)
            if agent_id == player_id(config):
                raise RuleActorNotFound("player_controlled")
            if profile is None:
                raise RuleActorNotFound(f"{agent_id} has no run-local configuration")

            locations = (await session.scalars(select(LocationState).where(
                LocationState.run_id == run_id,
            ).order_by(LocationState.location_id))).all()
            locations_by_id = {loc.location_id: loc for loc in locations}
            config_locations = {
                location["location_id"]: location for location in config.get("locations", [])
            }
            activities = (await session.scalars(select(Activity).where(
                Activity.run_id == run_id,
                Activity.status.notin_(("cancelled", "finished")),
            ).order_by(Activity.starts_at_ms, Activity.activity_id))).all()

            trigger_record: EventRecord | None = None
            if trigger_event_id is not None:
                trigger_record = await session.get(EventRecord, trigger_event_id)
                if trigger_record is not None:
                    data = trigger_record.payload
                    if (trigger_record.run_id != run_id or trigger_record.seq > run.last_seq
                            or trigger_record.sim_time_ms > run.sim_time_ms
                            or (trigger_record.type == "MessageDelivered"
                                and agent_id not in (
                                    data.get("from_agent_id"),
                                    data.get("to_agent_id"),
                                    *(data.get("overheard_agent_ids") or ()),
                                ))
                            or (trigger_record.type == "NoticePublished" and agent_id not in (
                                data.get("perceived_agent_ids", data.get("recipient_agent_ids") or [agent_id]) or []))):
                        trigger_record = None
            resolved_trigger_type = trigger_event_type or (trigger_record.type if trigger_record else None)
            trigger_payload = trigger_record.payload if trigger_record is not None else None

            # Strictly bounded by run.sim_time_ms & run.last_seq (no future leakage, replay-safe).
            mem_rows = (await session.execute(
                select(Memory, EventRecord.seq)
                .join(
                    EventRecord,
                    (EventRecord.run_id == Memory.run_id) & (EventRecord.event_id == Memory.source_event_id),
                )
                .where(
                    Memory.run_id == run_id,
                    Memory.agent_id == agent_id,
                    Memory.sim_time_ms <= run.sim_time_ms,
                    EventRecord.seq <= run.last_seq,
                )
                .order_by(EventRecord.seq.desc(), Memory.memory_id)
                .limit(MAX_CANDIDATE_MEMORIES)
            )).all()

            cognition = None
            if config.get("cognition") and profile.get("tier", "core") == "core":
                cognition = await load_personal(session, run, agent_id)
            candidates: list[CandidateMemory] = []
            for mem, seq in mem_rows:
                raw_vec = mem.embedding if isinstance(mem.embedding, list) else None
                parsed_vec = (
                    tuple(float(v) for v in raw_vec)
                    if raw_vec and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in raw_vec)
                    else None
                )
                raw_topics = mem.topics if isinstance(mem.topics, list) else ()
                candidates.append(CandidateMemory(
                    memory_id=mem.memory_id,
                    source_event_id=mem.source_event_id,
                    sim_time_ms=mem.sim_time_ms,
                    seq=int(seq),
                    content=mem.content,
                    importance=int(mem.importance),
                    topics=tuple(str(t) for t in raw_topics if isinstance(t, str)),
                    embedding=parsed_vec,
                    embedding_model=mem.embedding_model,
                ))

            schema_version = config.get("schema_version")
            simulation_mode = config.get("simulation_mode", "rule")
            if simulation_mode not in ("rule", "hybrid"):
                simulation_mode = "rule"
            agent_tier = profile.get("tier", "core")
            if agent_tier not in ("core", "background"):
                agent_tier = "core"
            perception = config.get("perception") or {}
            vision_radius = perception.get("vision_radius_tiles", 6)
            attention_bandwidth = perception.get("attention_bandwidth", 6)
            dialogue = config.get("dialogue") or {}
            max_turns = int(dialogue.get("max_turns", 4))
            max_message_chars = int(dialogue.get("max_message_chars", 160))

            actor_arena, actor_tile = _agent_arena_tile(actor, locations_by_id)
            world_objects = ()
            options = settings_for(config)
            if options.reacts and run.world_objects and not sleeping(actor) and actor_tile:
                grid = load_map_manifest(config["map_id"])
                world_objects = perceived_objects(
                    load_objects(run.world_objects), agent_id, grid.arena_at(*actor_tile), actor_tile,
                    vision_radius, map_id=grid.map_id,
                )
            arena_name: str | None = None
            arena_environment_info: list[str] = []
            if schema_version == 3 and actor_arena and isinstance(config.get("map_id"), str):
                try:
                    manifest = load_map_manifest(config["map_id"])
                    arena_meta = next((a for a in manifest.arenas if a.arena_id == actor_arena), None)
                    arena_name = arena_meta.name if arena_meta is not None else None
                    for spot in manifest.spots:
                        if spot.arena_id == actor_arena and spot.info_text:
                            arena_environment_info.append(f"[{spot.name}] {spot.info_text}")
                except MapNotFoundError:
                    arena_name = None

            # Nearby agents (all statuses visible so LLM distinguishes talkable vs moving/busy)
            nearby_candidates: list[tuple[float, NearbyAgentView]] = []
            if actor_arena is not None and actor_tile is not None:
                for other in all_agents:
                    if other.agent_id == agent_id or sleeping(other):
                        continue
                    other_arena, other_tile = _agent_arena_tile(other, locations_by_id)
                    if other_arena != actor_arena or other_tile is None:
                        continue
                    dist = round(hypot(actor_tile[0] - other_tile[0], actor_tile[1] - other_tile[1]), 2)
                    if dist <= vision_radius:
                        status, desc = _agent_status(other, run.sim_time_ms)
                        other_name = profiles.get(other.agent_id, {}).get("name", other.agent_id)
                        nearby_candidates.append((dist, NearbyAgentView(
                            agent_id=other.agent_id,
                            name=other_name,
                            status=status,
                            activity_description=desc,
                            distance_tiles=dist,
                            hosting=other.action_payload.get("activity_role") == "host",
                        )))
            human = player_id(config)
            nearby_candidates.sort(key=lambda item: (item[1].agent_id != human, item[0], item[1].agent_id))
            nearby_agents = tuple(view for _, view in nearby_candidates[:attention_bandwidth])

            if cognition:
                old = await long_term(session, run, agent_id, cognition, nearby_agents, mem_rows)
                for mem, seq in old:
                    candidates.append(CandidateMemory(mem.memory_id, mem.source_event_id, mem.sim_time_ms, seq,
                        mem.content, mem.importance, tuple(mem.topics), tuple(mem.embedding or ()) or None,
                        mem.embedding_model))

            # Nearby public location notes in the same arena
            notes_raw: list[tuple[int, str]] = []
            if actor_arena is not None:
                for loc in locations:
                    if isinstance(loc.state, dict) and loc.state.get("arena_id") == actor_arena:
                        for note in loc.state.get("notes") or ():
                            if isinstance(note, dict) and isinstance(note.get("text"), str) and note["text"].strip():
                                notes_raw.append((int(note.get("sim_time_ms", 0)), f"[{loc.name}] {note['text'].strip()}"))
            notes_raw.sort(key=lambda item: item[0])
            nearby_notes = tuple(text for _, text in notes_raw[-attention_bandwidth:])

            # Active conversation view + recent history turns
            active_conversation: ActiveConversationView | None = None
            raw_conv = actor.state.get("active_conversation") if isinstance(actor.state, dict) else None
            if isinstance(raw_conv, dict) and not raw_conv.get("ended", False):
                conv_id = raw_conv.get("conversation_id")
                partner_id = raw_conv.get("partner_agent_id")
                in_flight_talk = (
                    actor.action_type == "TALK"
                    and actor.action_payload.get("conversation_id") == conv_id
                )
                within_lease = run.sim_time_ms < int(raw_conv.get("locked_until_ms", 0))
                if isinstance(conv_id, str) and isinstance(partner_id, str) and (in_flight_talk or within_lease):
                    turn_records = (await session.scalars(
                        select(EventRecord).where(
                            EventRecord.run_id == run_id,
                            EventRecord.type == "MessageDelivered",
                            EventRecord.seq <= run.last_seq,
                            EventRecord.payload["conversation_id"].astext == conv_id,
                            EventRecord.payload["from_agent_id"].astext.in_((agent_id, partner_id)),
                            EventRecord.payload["to_agent_id"].astext.in_((agent_id, partner_id)),
                            EventRecord.sim_time_ms <= run.sim_time_ms,
                        ).order_by(EventRecord.seq.desc()).limit(MAX_CONVERSATION_HISTORY_TURNS)
                    )).all()
                    history = tuple(
                        ConversationTurnView(
                            source_event_id=rec.event_id,
                            speaker=profiles.get(rec.payload.get("from_agent_id", ""), {}).get(
                                "name", rec.payload.get("from_agent_id", "")
                            ),
                            message=str(rec.payload.get("message", "")),
                        )
                        for rec in reversed(turn_records)
                    )
                    partner_name = profiles.get(partner_id, {}).get("name", partner_id)
                    active_conversation = ActiveConversationView(
                        conversation_id=conv_id,
                        partner_agent_id=partner_id,
                        partner_name=partner_name,
                        turn=int(raw_conv.get("turn", len(history))),
                        max_turns=max_turns,
                        history=history,
                    )

            action = None
            ongoing_action: OngoingStationaryAction | None = None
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
            elif actor.action_id is not None and actor.action_type in ("WAIT", "JOIN_ACTIVITY"):
                started_at = int(actor.action_started_at_ms or 0)
                ends_at = int(actor.action_ends_at_ms if actor.action_ends_at_ms is not None else started_at)
                ongoing_action = OngoingStationaryAction(
                    action_id=actor.action_id,
                    type=actor.action_type,
                    activity_kind=actor.action_payload.get("activity_kind"),
                    description=actor.action_payload.get("description"),
                    emoji=actor.action_payload.get("emoji"),
                    started_at_ms=started_at,
                    ends_at_ms=ends_at,
                    activity_id=actor.action_payload.get("activity_id") or actor.activity_id,
                )

            known_locations = []
            for location in locations:
                loc_cfg = config_locations.get(location.location_id, {})
                position = location.state.get("position") or loc_cfg.get("position") or {
                    "x": loc_cfg.get("x", 0), "y": loc_cfg.get("y", 0),
                }
                known_locations.append(KnownLocation(
                    location_id=location.location_id,
                    name=location.name,
                    position=position,
                    is_open=location.is_open,
                    arena_id=location.state.get("arena_id") if isinstance(location.state, dict) else None,
                ))

            known = []
            for act in activities:
                cfg = public.config_for(config, act.activity_id)
                if not cfg:
                    continue
                host = cfg.get("host_agent_id") == agent_id
                legal = public.places(cfg, agent_id)
                loc = actor.location_id if actor.location_id in legal else legal[0]
                status = public.activity_view(config, act, all_agents, run.sim_time_ms)["status"]
                previous, slot = (), None
                if host and status == "active":
                    slot = public.due_slot(act, clock, run.sim_time_ms)
                    previous = tuple((await session.scalars(select(
                        EventRecord.payload["public_speech"]["message"].astext
                    ).where(EventRecord.run_id == run_id, EventRecord.seq <= run.last_seq,
                            EventRecord.payload["public_speech"]["activity_id"].astext == act.activity_id)
                        .order_by(EventRecord.seq).limit(3))).all())
                elif host and status == "interrupted":
                    slot = public.recovery_slot(act, clock, run.sim_time_ms)
                remaining = sum(1 for n, t in public.opportunities(act, clock).items()
                                if n > slot and t < actor.action_ends_at_ms) if host and status == "active" and slot else 0
                known.append(KnownActivityView(remaining_opportunities=remaining,
                    activity_id=act.activity_id, name=act.name, location_id=loc,
                    location_name=locations_by_id[loc].name, arena_id=locations_by_id[loc].state.get("arena_id"),
                    starts_at_ms=act.starts_at_ms, ends_at_ms=act.ends_at_ms, status=status,
                    activity_type=cfg.get("activity_type"), description=cfg.get("description"),
                    host_agent_id=cfg.get("host_agent_id"), places=tuple(legal),
                    host_name=profiles.get(cfg.get("host_agent_id"), {}).get("name"),
                    previous_speeches=previous, opportunity_index=slot,
                    transition_version=act.state.get("transition_version", 0),
                ))
            known_activities = tuple(known)

            model_allowed = _should_allow_model(
                llm_enabled=self.personal_enabled if personal else self.llm_enabled,
                schema_version=schema_version,
                simulation_mode=simulation_mode,
                agent_tier=agent_tier,
                agent_id=agent_id,
                trigger_event_type=resolved_trigger_type,
                trigger_payload=trigger_payload,
                all_agent_ids=tuple(agents_by_id),
            )
            ceiling, conserve = quota(run)
            if cognition and conserve:
                cognition = cognition.model_copy(update={"conserve": True})
                if resolved_trigger_type == "AgentObserved" and not active_conversation and not any(
                        n.due_ms is not None and n.due_ms <= run.sim_time_ms for n in cognition.notes):
                    model_allowed = False
            if clock and (sleeping(actor) or run.model_requests_used >= ceiling):
                model_allowed = False
            actor_loc_name = locations_by_id[actor.location_id].name if actor.location_id in locations_by_id else None
            budget_exhausted = run.model_requests_used >= ceiling
            extra_reasons = tuple(f"host:{a.activity_id}" for a in known
                                  if a.host_agent_id == agent_id and a.starts_at_ms <= run.sim_time_ms < a.ends_at_ms
                                  and a.activity_id not in actor.plan.get("host_reminders", ()))
            snapshot_run_epoch = run.run_epoch
            snapshot_sim_time_ms = run.sim_time_ms
            snapshot_last_seq = run.last_seq
            snapshot_plan_version = actor.plan_version
            snapshot_location_id = actor.location_id
            snapshot_completed_schedules = tuple(actor.plan.get("completed_schedule_ids", []))
            snapshot_superseded_schedules = tuple(actor.plan.get("superseded_schedule_ids", []))
            snapshot_active_schedule_id = actor.action_payload.get("schedule_id") if action else None
            snapshot_resource_revisions = tuple((row.location_id, row.resource_version) for row in locations)
            snapshot_max_in_tokens = max(1, int(run.max_input_tokens_per_call))
            snapshot_max_out_tokens = max(1, int(run.max_output_tokens_per_call))
            uses_dynamic = (
                schema_version == 3
                and simulation_mode == "hybrid"
                and agent_tier != "background"
                and isinstance(actor.plan.get("dynamic_schedule"), list)
            )
            raw_sched_items = actor.plan["dynamic_schedule"] if uses_dynamic else profile.get("schedule", [])
            snapshot_schedule = tuple(
                RuleScheduleItem.model_validate(normalize_schedule_item(item))
                for item in sorted(
                    (
                        entry for entry in raw_sched_items
                        if isinstance(entry, dict) and entry.get("schedule_id")
                    ),
                    key=lambda item: (int(item["at_sim_time_ms"]), str(item["schedule_id"])),
                )
            )
            handled_sids = {
                *snapshot_completed_schedules,
                *snapshot_superseded_schedules,
                snapshot_active_schedule_id,
            }
            next_due_schedule = next(
                (item for item in snapshot_schedule if item.schedule_id not in handled_sids),
                None,
            )
            trigger_summary = _build_trigger_summary(
                resolved_trigger_type,
                trigger_payload,
                profiles,
                locations_by_id,
                actor_id=agent_id,
                next_schedule=next_due_schedule,
            )
            snapshot_interests = tuple(str(i) for i in profile.get("interests", ()))
            snapshot_goals = tuple(str(g) for g in profile.get("goals", ()))
            by_name: dict[str, list[str]] = {}
            for pid, prof in profiles.items():
                pname = str(prof.get("name", "")).strip()
                if pname:
                    by_name.setdefault(pname, []).append(pid)
            raw_rels = profile.get("relationships") or {}
            snapshot_relationships: dict[str, str] = {}
            for k, v in raw_rels.items():
                if not (isinstance(k, str) and isinstance(v, str) and v.strip()):
                    continue
                if k in profiles:
                    label = f"{profiles[k].get('name', k)}({k})"
                elif len(by_name.get(k, ())) == 1:
                    tid = by_name[k][0]
                    label = f"{k}({tid})"
                else:
                    label = k
                snapshot_relationships[label] = v.strip()
            snapshot_bio = str(profile.get("biography", ""))
            snapshot_name = str(profile.get("name", agent_id))

        # Phase B: outside DB transaction/locks -> optional batch lazy embedding & Top-K ranking.
        conv_snippet = None
        if active_conversation is not None and active_conversation.history:
            conv_snippet = " / ".join(
                f"{turn.speaker}:{turn.message}" for turn in active_conversation.history[-2:]
            )
        query_text = build_query_text(
            location_name=actor_loc_name,
            arena_name=arena_name,
            trigger_summary=(f"{clock.format(snapshot_sim_time_ms)} {trigger_summary or ''}"
                             if cognition else trigger_summary),
            conversation_snippet=conv_snippet,
            nearby_agent_names=[a.name for a in nearby_agents],
            nearby_notes=() if clock else nearby_notes,
            goals=(*(n.text for n in cognition.notes[:2]), *snapshot_goals) if cognition else snapshot_goals,
            interests=snapshot_interests,
        )
        retriever = self.retriever_for(bool(personal))
        retrieved_memories = await retriever.retrieve(
            run_id=run_id,
            agent_id=agent_id,
            sim_time_ms=snapshot_sim_time_ms,
            query_text=query_text,
            candidates=candidates,
            **({"long_ids": tuple(mid for n in cognition.notes for mid in n.refs)} if cognition else {}),
            **({"campus_day_ms": clock.duration(1440)} if clock else {}),
            trigger_event_id=trigger_event_id,
            model_allowed=model_allowed,
        )

        return DecisionContext(
            cognition=cognition,
            personal_preset=personal["preset"] if personal else None,
            wake_reasons=extra_reasons, budget_exhausted=budget_exhausted,
            **request_history, campus_clock=clock, map_id=config.get("map_id"), seed=config.get("seed", 0),
            meal_hours=meal_hours_for(config) if clock else None,
            initial_location_id=profile.get("initial_location_id"), last_routine_step=last_step,
            missed_until_ms=missed_until,
            run_id=run_id,
            agent_id=agent_id,
            run_epoch=snapshot_run_epoch,
            agent_plan_version=snapshot_plan_version,
            visible_facts=tuple(item.content for item in candidates[:100]),
            model_allowed=model_allowed,
            sim_time_ms=snapshot_sim_time_ms,
            context_event_seq=snapshot_last_seq,
            location_id=snapshot_location_id,
            current_action=action,
            ongoing_action=ongoing_action,
            schedule=snapshot_schedule,
            completed_schedule_ids=snapshot_completed_schedules,
            superseded_schedule_ids=snapshot_superseded_schedules,
            active_schedule_id=snapshot_active_schedule_id,
            known_locations=tuple(known_locations),
            resource_revisions=snapshot_resource_revisions,
            agent_name=snapshot_name,
            biography=snapshot_bio,
            interests=snapshot_interests,
            goals=snapshot_goals,
            relationships=snapshot_relationships,
            location_name=actor_loc_name,
            arena_id=actor_arena,
            arena_name=arena_name,
            tile=actor_tile,
            world_objects=world_objects,
            object_settings=options if world_objects else None,
            player_id=human,
            nearby_agents=nearby_agents,
            nearby_notes=nearby_notes,
            arena_environment_info=tuple(arena_environment_info),
            known_activities=known_activities,
            active_conversation=active_conversation,
            retrieved_memories=retrieved_memories,
            trigger_event_type=resolved_trigger_type,
            trigger_event_id=trigger_event_id,
            trigger_summary=trigger_summary,
            simulation_mode=simulation_mode,
            agent_tier=agent_tier,
            dialogue_max_turns=max_turns,
            dialogue_max_message_chars=max_message_chars,
            max_input_tokens_per_call=snapshot_max_in_tokens,
            max_output_tokens_per_call=snapshot_max_out_tokens,
        )


def build_rule_context_reader(
    sessions: async_sessionmaker[AsyncSession],
    *,
    llm_enabled: bool = False,
    memory_retriever: MemoryRetriever | None = None,
) -> PostgresRuleContextReader:
    return PostgresRuleContextReader(
        sessions, llm_enabled=llm_enabled, memory_retriever=memory_retriever,
    )
