"""Offline unit & API contract tests for Stage 5: Archive management & zero-LLM replay."""
from __future__ import annotations

import ast
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio

from app.api.main import create_app
from app.api.workbench import archive_service, queries, replay_service
from app.application.command_processor import CommandProcessor, ProcessStatus
from app.application.demo import default_config as default_v1_config
from app.application.replay_service import ReplayAgentNotFound, ReplayService
from app.application.workbench import EventPage, MemoryView, RunList, RunSummary
from app.config import Settings
from app.domain.campus_world import CampusWorld
from app.domain.commands import (
    CommandEnvelope,
    CommandKind,
    CompleteActionCommand,
    PauseRunCommand,
    ProposeActionCommand,
    PublishNoticeCommand,
    ResumeRunCommand,
    StartRunCommand,
    StopRunCommand,
    ValidateConfigCommand,
)
from app.domain.configuration import default_config as default_v2_config
from app.domain.configuration import default_v3_config
from app.domain.decisions import ActionProposal, ActionType
from app.domain.errors import CommandRejected
from app.domain.events import DomainEvent, EventType
from app.domain.memento import ReadOnlyView, WorldMemento, decode_memento_state
from app.domain.replay_projector import (
    DEFAULT_REPLAY_PROJECTOR,
    ReplayWorldState,
)
from app.domain.run_states import RunStatus
from app.domain.world import ExecutionContext
from app.infrastructure.postgres.models import COMMAND_TYPES, EVENT_TYPES
from app.infrastructure.postgres.repositories import (
    RunNotFound,
    RunRunningDeleteForbidden,
    RuntimeCommandCodec,
)


def _drafts_to_events(world: CampusWorld, drafts, *, start_seq: int) -> list[DomainEvent]:
    events: list[DomainEvent] = []
    seq = start_seq
    for draft in drafts:
        seq += 1
        events.append(DomainEvent(**draft.model_dump(), event_id=f"evt-{seq}", seq=seq))
    world.last_seq = seq
    return events


def _make_v3_world(run_id: str = "run-stage5-v3") -> tuple[CampusWorld, dict]:
    config = default_v3_config(preset="demo8_hybrid")
    initial = ReplayWorldState.from_config_snapshot(run_id, config)
    world = CampusWorld(
        run_id=run_id,
        status=RunStatus.DRAFT,
        sim_time_ms=0,
        run_epoch=0,
        last_seq=0,
        agent_ids=tuple(sorted(initial.agents)),
        config_snapshot=config,
        agents=deepcopy(initial.agents),
        locations=deepcopy(initial.locations),
        activities=deepcopy(initial.activities),
    )
    return world, config


def test_stage5_preserves_domain_purity_zero_migration_and_frozen_enums():
    # Domain purity: no infrastructure/framework imports in backend/app/domain/
    forbidden = {"sqlalchemy", "fastapi", "redis", "asyncpg", "openai", "anthropic"}
    domain_dir = Path(__file__).resolve().parents[1] / "app" / "domain"
    for path in domain_dir.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported = [name.name for name in node.names]
            elif isinstance(node, ast.ImportFrom):
                imported = [node.module or ""]
            else:
                continue
            assert all(name.split(".")[0] not in forbidden for name in imported), path.name
            assert all(not name.startswith("app.infrastructure") for name in imported), path.name

    # Both published 0006 revisions share 0005 and converge at a single head.
    migrations_dir = Path(__file__).resolve().parents[1] / "alembic" / "versions"
    migration_files = sorted(p.name for p in migrations_dir.glob("*.py") if not p.name.startswith("__"))
    assert len(migration_files) == 8
    assert migration_files[-4:] == [
        "0005_memory_embeddings.py", "0006_cognitive_memory.py",
        "0006_world_objects.py", "0007_world_objects.py",
    ]

    # Zero new EventType / CommandKind enums
    assert tuple(e.value for e in EventType) == EVENT_TYPES
    assert tuple(c.value for c in CommandKind) == COMMAND_TYPES


def test_snapshot_event_interval_settings_validation(monkeypatch):
    monkeypatch.setenv("SNAPSHOT_EVENT_INTERVAL", "")
    assert Settings(_env_file=None).snapshot_event_interval == 500
    monkeypatch.setenv("SNAPSHOT_EVENT_INTERVAL", "0")
    assert Settings(_env_file=None).snapshot_event_interval == 0
    monkeypatch.setenv("SNAPSHOT_EVENT_INTERVAL", "250")
    assert Settings(_env_file=None).snapshot_event_interval == 250


def test_world_memento_roundtrip_integrity_and_read_only_guard():
    world, config = _make_v3_world()
    world.set_execution_context(ExecutionContext("cmd-1", "corr-1"))
    drafts = world.validate_config(ValidateConfigCommand(command_id="cmd-1", run_id=world.run_id))
    _drafts_to_events(world, drafts, start_seq=0)
    drafts = world.start_run(StartRunCommand(command_id="cmd-2", run_id=world.run_id))
    _drafts_to_events(world, drafts, start_seq=world.last_seq)

    memento = world.create_memento()
    assert memento.run_id == world.run_id
    assert memento.seq == 2
    assert decode_memento_state(memento)["status"] == "RUNNING"

    # Tampered hash must raise ValueError
    tampered = WorldMemento(
        run_id=memento.run_id,
        seq=memento.seq,
        sim_time_ms=memento.sim_time_ms,
        schema_version=memento.schema_version,
        state_hash="deadbeef",
        _opaque_state_json=memento._opaque_state_json,
    )
    with pytest.raises(ValueError, match="state_hash"):
        decode_memento_state(tampered)

    # Read-only world reconstructed from memento forbids mutations
    ro_world = CampusWorld.from_memento(memento, read_only=True, config_snapshot=config)
    assert ro_world.status == RunStatus.RUNNING
    with pytest.raises(CommandRejected, match="read_only_world"):
        ro_world.advance_time(500)
    with pytest.raises(CommandRejected, match="read_only_world"):
        ro_world.pause_run(PauseRunCommand(command_id="cmd-ro", run_id=world.run_id))


def test_replay_projector_matches_live_v3_actions_notes_dialogue_and_extensibility():
    world, config = _make_v3_world()
    all_events: list[DomainEvent] = []

    def run_cmd(drafts):
        evs = _drafts_to_events(world, drafts, start_seq=world.last_seq)
        all_events.extend(evs)
        return evs

    world.set_execution_context(ExecutionContext("cmd-val", "corr-1"))
    run_cmd(world.validate_config(ValidateConfigCommand(command_id="cmd-val", run_id=world.run_id)))
    run_cmd(world.start_run(StartRunCommand(command_id="cmd-start", run_id=world.run_id)))

    # 1. WAIT with location_note -> ActionStarted emits backward-compatible location_note
    actor_id = "chen-yu"
    loc_id = world.agents[actor_id].location_id
    assert loc_id is not None
    wait_evs = run_cmd(world.propose_action(ProposeActionCommand(
        command_id="cmd-wait",
        run_id=world.run_id,
        run_epoch=world.run_epoch,
        agent_plan_version=world.agents[actor_id].plan_version,
        resource_revisions=(),
        expires_at_sim_time_ms=60_000,
        proposal=ActionProposal(
            agent_id=actor_id,
            action=ActionType.WAIT,
            target=None,
            source="model",
            summary="在桌面留下活动通知便签",
            activity_description="整理读书会海报",
            emoji="📝",
            duration_ms=5_000,
            location_note="下午三点图书馆阅览大厅见",
        ),
    )))
    started_wait = next(ev for ev in wait_evs if ev.type is EventType.ACTION_STARTED)
    assert started_wait.payload["location_note"] == "下午三点图书馆阅览大厅见"

    # Complete WAIT
    world.advance_time(5_000)
    run_cmd(world.consume_clock_events())
    run_cmd(world.complete_action(CompleteActionCommand(
        command_id="cmd-wait-done",
        run_id=world.run_id,
        run_epoch=world.run_epoch,
        agent_id=actor_id,
        agent_plan_version=world.agents[actor_id].plan_version,
        action_id=started_wait.payload["action_id"],
        due_sim_time_ms=5_000,
    )))

    # 2. MOVE to another spot, interrupt mid-way via StopRun
    target_loc = next(lid for lid in sorted(world.locations) if lid != loc_id)
    move_evs = run_cmd(world.propose_action(ProposeActionCommand(
        command_id="cmd-move",
        run_id=world.run_id,
        run_epoch=world.run_epoch,
        agent_plan_version=world.agents[actor_id].plan_version,
        resource_revisions=((target_loc, world.locations[target_loc].resource_version),),
        expires_at_sim_time_ms=60_000,
        proposal=ActionProposal(
            agent_id=actor_id,
            action=ActionType.MOVE,
            target=target_loc,
            source="model",
            summary="前往目标地点",
            emoji="🚶",
        ),
    )))
    started_move = next(ev for ev in move_evs if ev.type is EventType.ACTION_STARTED)
    mid_time = (started_move.payload["started_at_ms"] + started_move.payload["ends_at_ms"]) // 2
    world.advance_time(max(1, mid_time - world.sim_time_ms))
    run_cmd(world.consume_clock_events())
    mid_seq = world.last_seq
    live_mid_pos = dict(world.agents[actor_id].position)

    # Stop run mid-walk
    run_cmd(world.stop_run(StopRunCommand(command_id="cmd-stop", run_id=world.run_id)))

    # Project from seq=0 to mid_seq -> interpolated position matches live position exactly
    projected_mid = ReplayWorldState.from_config_snapshot(world.run_id, config)
    for ev in all_events:
        if ev.seq <= mid_seq:
            projected_mid.apply_event(ev)
    proj_mid_pos = projected_mid.position_at(actor_id, mid_time)
    assert proj_mid_pos["x"] == pytest.approx(live_mid_pos["x"])
    assert proj_mid_pos["y"] == pytest.approx(live_mid_pos["y"])
    assert projected_mid.locations[loc_id].state["notes"][0]["text"] == "下午三点图书馆阅览大厅见"

    # Project to final seq -> FINISHED, stopped mid-walk with location_id=None and exact frozen position
    projected_end = ReplayWorldState.from_config_snapshot(world.run_id, config)
    for ev in all_events:
        projected_end.apply_event(ev)
    assert projected_end.status == RunStatus.FINISHED
    assert projected_end.agents[actor_id].location_id is None
    assert projected_end.agents[actor_id].action_id is None
    assert projected_end.agents[actor_id].position["x"] == pytest.approx(world.agents[actor_id].position["x"])

    # Extensibility: custom future event handler & unknown event graceful passthrough
    custom_registry = DEFAULT_REPLAY_PROJECTOR.clone()
    seen_custom: list[str] = []
    custom_registry.register("ObjectPlaced", lambda st, ev: seen_custom.append(ev.payload["object_id"]))
    fake_future = SimpleNamespace(
        seq=projected_end.last_seq + 1,
        sim_time_ms=projected_end.sim_time_ms + 100,
        type="ObjectPlaced",
        payload={"object_id": "obj-key-1"},
    )
    custom_registry.apply(projected_end, fake_future)  # type: ignore[arg-type]
    assert seen_custom == ["obj-key-1"]
    assert projected_end.last_seq == fake_future.seq

    # Unregistered future event passes through safely without raising
    unknown_future = SimpleNamespace(
        seq=projected_end.last_seq + 1,
        sim_time_ms=projected_end.sim_time_ms + 200,
        type="MysteryAccusationRecorded",
        payload={"suspect": "chen-yu"},
    )
    DEFAULT_REPLAY_PROJECTOR.apply(projected_end, unknown_future)  # type: ignore[arg-type]
    assert projected_end.last_seq == unknown_future.seq


def test_legacy_v1_and_v2_initial_state_projection():
    v1_cfg = default_v1_config()
    v1_state = ReplayWorldState.from_config_snapshot("run-v1", v1_cfg)
    assert v1_state.status == RunStatus.RUNNING
    assert len(v1_state.locations) == 5
    assert len(v1_state.agents) == 8
    assert all(agent.location_id is not None and "x" in agent.position for agent in v1_state.agents.values())

    v2_cfg = default_v2_config()
    v2_state = ReplayWorldState.from_config_snapshot("run-v2", v2_cfg)
    assert v2_state.status == RunStatus.DRAFT
    assert len(v2_state.locations) == 5
    assert len(v2_state.agents) == 8


async def test_command_processor_automatic_snapshot_cadence_and_stop():
    world, _config = _make_v3_world("run-snap-cadence")
    saved_mementos: list[WorldMemento] = []
    commands_queue: list[CommandEnvelope] = []
    receipts: dict[str, object] = {}
    events_log: list[DomainEvent] = []

    class MemorySnapshotStore:
        async def save(self, memento: WorldMemento) -> None:
            saved_mementos.append(memento)

        async def load_nearest(self, run_id: str, seq: int) -> WorldMemento | None:
            candidates = [m for m in saved_mementos if m.run_id == run_id and m.seq <= seq]
            return candidates[-1] if candidates else None

        async def list_cursors(self, run_id: str) -> tuple[tuple[int, int], ...]:
            return tuple((m.seq, m.sim_time_ms) for m in saved_mementos if m.run_id == run_id)

    class MemoryUow:
        async def __aenter__(self):
            self.w = deepcopy(world)
            self._ev: list[DomainEvent] = []
            self._snaps: list[WorldMemento] = []
            self.worlds = SimpleNamespace(load=self._load, save=self._save)
            self.commands = SimpleNamespace(
                next_eligible=self._next,
                defer=self._defer,
                finish=self._finish,
                execution_context=self._ctx,
            )
            self.events = SimpleNamespace(append_with_seq=self._append)
            self.outbox = SimpleNamespace(add=self._outbox)
            self.snapshots = SimpleNamespace(save=self._save_snap)
            return self

        async def __aexit__(self, *_):
            pass

        async def _load(self, *_args, **_kwargs):
            return self.w

        async def _save(self, updated):
            self.w = updated

        async def _next(self, *_args, **_kwargs):
            return next((c for c in commands_queue if c.command_id not in receipts), None)

        async def _defer(self, _):
            pass

        async def _finish(self, receipt):
            self._receipt = receipt

        async def _ctx(self, command_id: str):
            return ExecutionContext(command_id, "corr-snap")

        async def _append(self, _, drafts):
            created = []
            for d in drafts:
                self.w.last_seq += 1
                created.append(DomainEvent(**d.model_dump(), event_id=f"evt-{self.w.last_seq}", seq=self.w.last_seq))
            self._ev.extend(created)
            return tuple(created)

        async def _outbox(self, _events):
            pass

        async def _save_snap(self, memento: WorldMemento):
            self._snaps.append(memento)

        async def commit(self):
            nonlocal world
            world = self.w
            if hasattr(self, "_receipt"):
                receipts[self._receipt.command_id] = self._receipt
            events_log.extend(self._ev)
            saved_mementos.extend(self._snaps)

    # Interval = 2 events -> seq 2 and RunStopped trigger automatic snapshots
    processor = CommandProcessor(MemoryUow, RuntimeCommandCodec(), snapshot_interval=2)

    def push(kind: CommandKind, payload: dict | None = None):
        commands_queue.append(CommandEnvelope(
            command_id=f"cmd-{uuid4().hex[:8]}",
            request_id=f"req-{uuid4().hex[:8]}",
            run_id=world.run_id,
            type=kind,
            payload=payload or {},
        ))

    push(CommandKind.VALIDATE_CONFIG)
    assert (await processor.process_next(world.run_id)).status == ProcessStatus.APPLIED
    assert len(saved_mementos) == 0  # seq=1 < interval 2

    push(CommandKind.START)
    assert (await processor.process_next(world.run_id)).status == ProcessStatus.APPLIED
    assert [m.seq for m in saved_mementos] == [2]  # crossed interval=2

    push(CommandKind.PUBLISH_NOTICE, {"content": "测试公告", "recipient_agent_ids": []})
    assert (await processor.process_next(world.run_id)).status == ProcessStatus.APPLIED
    assert [m.seq for m in saved_mementos] == [2]  # seq=3

    push(CommandKind.STOP)
    assert (await processor.process_next(world.run_id)).status == ProcessStatus.APPLIED
    assert saved_mementos[-1].seq == 4  # RunStopped always checkpoints
    assert decode_memento_state(saved_mementos[-1])["status"] == "FINISHED"


@dataclass(frozen=True)
class _InMemoryHeader:
    run_id: str
    experiment_id: str
    name: str
    status: str
    sim_time_ms: int
    last_seq: int
    run_epoch: int
    config_snapshot: dict
    max_model_requests: int = 200
    model_requests_used: int = 3
    model_requests_reserved: int = 0
    recovery_reason: str | None = None
    created_at: datetime | None = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    updated_at: datetime | None = datetime(2026, 12, 14, 12, 5, tzinfo=timezone.utc)


class _InMemoryReplaySource:
    def __init__(
        self,
        header: _InMemoryHeader,
        events: list[DomainEvent],
        snapshots: list[WorldMemento],
        memories: list[tuple[int, MemoryView]],
    ) -> None:
        self.header = header
        self.events = events
        self.snapshots = snapshots
        self.memories = memories

    async def load_run_header(self, run_id: str):
        if run_id != self.header.run_id:
            raise RunNotFound(run_id)
        return self.header

    async def event_count(self, run_id: str, *, max_seq: int | None = None) -> int:
        return sum(1 for ev in self.events if max_seq is None or ev.seq <= max_seq)

    async def resolve_seq_at_time(self, run_id: str, sim_time_ms: int, *, max_seq: int | None = None) -> int:
        matched = [
            ev.seq for ev in self.events
            if ev.sim_time_ms <= sim_time_ms and (max_seq is None or ev.seq <= max_seq)
        ]
        return max(matched) if matched else 0

    async def events_between(self, run_id: str, from_seq: int, to_seq: int) -> tuple[DomainEvent, ...]:
        return tuple(ev for ev in self.events if from_seq < ev.seq <= to_seq)

    async def events_page(self, run_id: str, *, after_seq: int, limit: int, to_seq: int | None = None) -> EventPage:
        if run_id != self.header.run_id:
            raise RunNotFound(run_id)
        filtered = [
            ev for ev in self.events
            if ev.seq > after_seq and (to_seq is None or ev.seq <= to_seq)
        ]
        page = tuple(filtered[:limit])
        return EventPage(
            items=page,
            next_seq=page[-1].seq if page else after_seq,
            has_more=len(filtered) > limit,
        )

    async def load_nearest_snapshot(self, run_id: str, seq: int) -> WorldMemento | None:
        candidates = [snap for snap in self.snapshots if snap.run_id == run_id and snap.seq <= seq]
        return max(candidates, key=lambda s: (s.seq, s.sim_time_ms)) if candidates else None

    async def list_snapshot_cursors(self, run_id: str) -> tuple[tuple[int, int], ...]:
        return tuple((s.seq, s.sim_time_ms) for s in sorted(self.snapshots, key=lambda x: (x.seq, x.sim_time_ms)))

    async def memories_until_seq(self, run_id: str, agent_id: str, at_seq: int, *, limit: int = 100):
        rows = [mem for seq, mem in self.memories if seq <= at_seq]
        return tuple(reversed(rows))[:limit]


async def test_replay_service_snapshot_vs_no_snapshot_parity_and_spoiler_free_memories():
    world, config = _make_v3_world("run-parity")
    events: list[DomainEvent] = []

    def apply_cmd(drafts):
        evs = _drafts_to_events(world, drafts, start_seq=world.last_seq)
        events.extend(evs)

    world.set_execution_context(ExecutionContext("cmd-1", "corr-1"))
    apply_cmd(world.validate_config(ValidateConfigCommand(command_id="cmd-1", run_id=world.run_id)))
    apply_cmd(world.start_run(StartRunCommand(command_id="cmd-2", run_id=world.run_id)))
    world.advance_time(1_000)
    apply_cmd(world.publish_notice(PublishNoticeCommand(
        command_id="cmd-3", run_id=world.run_id, content="第一条通知",
    )))
    snap_at_3 = world.create_memento()

    world.advance_time(2_000)
    apply_cmd(world.publish_notice(PublishNoticeCommand(
        command_id="cmd-4", run_id=world.run_id, content="第二条未来通知",
    )))
    apply_cmd(world.stop_run(StopRunCommand(command_id="cmd-5", run_id=world.run_id)))

    header = _InMemoryHeader(
        run_id=world.run_id,
        experiment_id="exp-1",
        name=config["name"],
        status=world.status.value,
        sim_time_ms=world.sim_time_ms,
        last_seq=world.last_seq,
        run_epoch=world.run_epoch,
        config_snapshot=config,
    )
    memories = [
        (3, MemoryView(memory_id="m-1", source_event_id="evt-3", content="第一条通知", sim_time_ms=1000, importance=5)),
        (4, MemoryView(memory_id="m-2", source_event_id="evt-4", content="第二条未来通知", sim_time_ms=3000, importance=6)),
    ]

    svc_with_snap = ReplayService.from_source(_InMemoryReplaySource(header, events, [snap_at_3], memories))
    svc_no_snap = ReplayService.from_source(_InMemoryReplaySource(header, events, [], memories))

    # state_at returns ReadOnlyView protocol
    ro_view = await svc_with_snap.state_at(world.run_id, seq=5)
    assert isinstance(ro_view.snapshot, WorldMemento)
    assert ro_view.seq == 5

    # Snapshot-accelerated projection matches full from-zero projection bit-for-bit
    view_snap = await svc_with_snap.view_at(world.run_id, seq=5, sim_time_ms=3000)
    view_raw = await svc_no_snap.view_at(world.run_id, seq=5, sim_time_ms=3000)
    assert view_snap.snapshot_seq_used == 3
    assert view_raw.snapshot_seq_used is None
    assert view_snap.state.model_dump(exclude={"sampled_at"}) == view_raw.state.model_dump(exclude={"sampled_at"})

    # Spoiler-free memories: at seq=3, memory from seq=4 MUST NOT appear
    agent_early = await svc_with_snap.agent_at(world.run_id, "chen-yu", at_seq=3)
    assert [m.memory_id for m in agent_early.memories] == ["m-1"]
    agent_late = await svc_with_snap.agent_at(world.run_id, "chen-yu", at_seq=4)
    assert [m.memory_id for m in agent_late.memories] == ["m-2", "m-1"]

    with pytest.raises(ReplayAgentNotFound):
        await svc_with_snap.agent_at(world.run_id, "non-existent-agent", at_seq=3)


async def test_location_note_snapshot_vs_no_snapshot_exact_parity_for_wait_and_join_activity():
    world, config = _make_v3_world("run-note-parity")
    events: list[DomainEvent] = []

    def apply_cmd(drafts):
        evs = _drafts_to_events(world, drafts, start_seq=world.last_seq)
        events.extend(evs)
        return evs

    world.set_execution_context(ExecutionContext("cmd-1", "corr-notes"))
    apply_cmd(world.validate_config(ValidateConfigCommand(command_id="cmd-1", run_id=world.run_id)))
    apply_cmd(world.start_run(StartRunCommand(command_id="cmd-2", run_id=world.run_id)))

    # 1. Instant WAIT (duration_ms=None) with location_note -> emits DecisionRecorded ONLY (no ActionStarted)
    actor_id = "chen-yu"
    loc_id = world.agents[actor_id].location_id
    assert loc_id is not None
    instant_evs = apply_cmd(world.propose_action(ProposeActionCommand(
        command_id="cmd-instant-wait",
        run_id=world.run_id,
        run_epoch=world.run_epoch,
        agent_plan_version=world.agents[actor_id].plan_version,
        resource_revisions=(),
        expires_at_sim_time_ms=60_000,
        proposal=ActionProposal(
            agent_id=actor_id,
            action=ActionType.WAIT,
            target=None,
            source="model",
            summary="留下即时便签",
            duration_ms=None,
            location_note="即时便签：活动提前十分钟",
        ),
    )))
    assert [ev.type for ev in instant_evs] == [EventType.DECISION_RECORDED]
    instant_note_id = instant_evs[0].payload["location_note_id"]
    assert isinstance(instant_note_id, str) and instant_note_id.startswith("note-")

    # 2. Timed WAIT with location_note -> DecisionRecorded + ActionStarted carry the SAME authoritative note_id
    world.advance_time(1_000)
    timed_evs = apply_cmd(world.propose_action(ProposeActionCommand(
        command_id="cmd-timed-wait",
        run_id=world.run_id,
        run_epoch=world.run_epoch,
        agent_plan_version=world.agents[actor_id].plan_version,
        resource_revisions=(),
        expires_at_sim_time_ms=60_000,
        proposal=ActionProposal(
            agent_id=actor_id,
            action=ActionType.WAIT,
            target=None,
            source="model",
            summary="整理海报并留言",
            activity_description="张贴社团公告",
            emoji="📌",
            duration_ms=5_000,
            location_note="定时便签：带好笔记本",
        ),
    )))
    dec_timed = next(ev for ev in timed_evs if ev.type is EventType.DECISION_RECORDED)
    start_timed = next(ev for ev in timed_evs if ev.type is EventType.ACTION_STARTED)
    assert dec_timed.payload["location_note_id"] == start_timed.payload["location_note_id"]
    timed_note_id = dec_timed.payload["location_note_id"]

    # 3. JOIN_ACTIVITY with location_note (pick an agent already at or move into an activity's arena)
    activity = next(iter(world.activities.values()))
    join_actor_id = next(aid for aid in sorted(world.agents) if aid != actor_id)
    # Place join_actor at activity.location_id in both config & world to test JOIN_ACTIVITY cleanly
    for cfg_agent in config["agents"]:
        if cfg_agent["agent_id"] == join_actor_id:
            cfg_agent["initial_location_id"] = activity.location_id
    world.agents[join_actor_id].location_id = activity.location_id
    world.agents[join_actor_id].position = dict(world.locations[activity.location_id].state["position"])
    world.advance_time(1_000)
    join_evs = apply_cmd(world.propose_action(ProposeActionCommand(
        command_id="cmd-join",
        run_id=world.run_id,
        run_epoch=world.run_epoch,
        agent_plan_version=world.agents[join_actor_id].plan_version,
        resource_revisions=(),
        expires_at_sim_time_ms=60_000,
        proposal=ActionProposal(
            agent_id=join_actor_id,
            action=ActionType.JOIN_ACTIVITY,
            target=activity.activity_id,
            source="model",
            summary="加入活动并留言",
            duration_ms=10_000,
            location_note="活动便签：签到表在前台",
        ),
    )))
    dec_join = next(ev for ev in join_evs if ev.type is EventType.DECISION_RECORDED)
    start_join = next(ev for ev in join_evs if ev.type is EventType.ACTION_STARTED)
    assert dec_join.payload["location_note_id"] == start_join.payload["location_note_id"]
    join_note_id = dec_join.payload["location_note_id"]

    snap_mid = world.create_memento()
    world.advance_time(1_000)
    apply_cmd(world.stop_run(StopRunCommand(command_id="cmd-stop", run_id=world.run_id)))

    # Clear dynamic_schedule on snapshot comparison only to test pure visual/note equivalence
    header = _InMemoryHeader(
        run_id=world.run_id,
        experiment_id="exp-notes",
        name=config["name"],
        status=world.status.value,
        sim_time_ms=world.sim_time_ms,
        last_seq=world.last_seq,
        run_epoch=world.run_epoch,
        config_snapshot=config,
    )
    svc_snap = ReplayService.from_source(_InMemoryReplaySource(header, events, [snap_mid], []))
    svc_raw = ReplayService.from_source(_InMemoryReplaySource(header, events, [], []))

    view_snap = await svc_snap.view_at(world.run_id)
    view_raw = await svc_raw.view_at(world.run_id)
    assert view_snap.snapshot_seq_used == snap_mid.seq
    assert view_raw.snapshot_seq_used is None
    # Exact full RunView equality including every LocationView.notes[*].note_id (no duplicates!)
    assert view_snap.state.model_dump(exclude={"sampled_at"}) == view_raw.state.model_dump(exclude={"sampled_at"})

    loc_map = {loc.location_id: loc for loc in view_raw.state.locations}
    assert [n.note_id for n in loc_map[loc_id].notes] == [instant_note_id, timed_note_id]
    assert [n.note_id for n in loc_map[activity.location_id].notes][-1] == join_note_id

    # Backward compatibility: legacy ActionStarted.location_note WITHOUT location_note_id still projects cleanly
    legacy_state = ReplayWorldState.from_config_snapshot("run-legacy-note", config)
    legacy_event = DomainEvent(
        event_id="evt-legacy-99",
        run_id="run-legacy-note",
        seq=1,
        type=EventType.ACTION_STARTED,
        sim_time_ms=500,
        occurred_at=datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc),
        correlation_id="corr-legacy",
        causation_id="cmd-legacy",
        payload={
            "agent_id": actor_id,
            "action_id": "act-legacy",
            "type": "WAIT",
            "location_id": loc_id,
            "description": "旧事件停留",
            "location_note": "旧版无note_id便签",
            "started_at_ms": 500,
            "ends_at_ms": 2500,
        },
    )
    legacy_state.apply_event(legacy_event)
    assert legacy_state.locations[loc_id].state["notes"][-1]["note_id"] == "replay-note-evt-legacy-99"
    assert legacy_state.locations[loc_id].state["notes"][-1]["text"] == "旧版无note_id便签"


@pytest_asyncio.fixture
async def stage5_api_client():
    world, config = _make_v3_world("run-finished")
    world.set_execution_context(ExecutionContext("c1", "corr-1"))
    events = _drafts_to_events(
        world,
        world.validate_config(ValidateConfigCommand(command_id="c1", run_id="run-finished")),
        start_seq=0,
    )
    events += _drafts_to_events(
        world,
        world.start_run(StartRunCommand(command_id="c2", run_id="run-finished")),
        start_seq=world.last_seq,
    )
    world.advance_time(2000)
    events += _drafts_to_events(
        world,
        world.stop_run(StopRunCommand(command_id="c3", run_id="run-finished")),
        start_seq=world.last_seq,
    )
    header = _InMemoryHeader(
        run_id="run-finished",
        experiment_id="exp-1",
        name="清华测试运行",
        status="FINISHED",
        sim_time_ms=2000,
        last_seq=len(events),
        run_epoch=world.run_epoch,
        config_snapshot=config,
    )
    replay_svc = ReplayService.from_source(_InMemoryReplaySource(header, events, [], []))

    runs_store: dict[str, RunSummary] = {
        "run-running": RunSummary(
            run_id="run-running", experiment_id="exp-1", name="正在运行", status="RUNNING",
            sim_time_ms=1500, last_seq=10, schema_version=3, map_id="campus-grid-v1",
            simulation_mode="hybrid", agent_count=25, model_requests_used=5, max_model_requests=1200,
        ),
        "run-finished": RunSummary(
            run_id="run-finished", experiment_id="exp-1", name="清华测试运行", status="FINISHED",
            sim_time_ms=2000, last_seq=len(events), schema_version=3, map_id="campus-grid-v1",
            simulation_mode="rule", agent_count=8, model_requests_used=0, max_model_requests=200,
        ),
    }

    class FakeQueries:
        async def list_runs(self, *, status=None, simulation_mode=None, map_id=None, q=None, limit=50, offset=0):
            items = list(runs_store.values())
            if status is not None:
                items = [r for r in items if r.status == status]
            if simulation_mode is not None:
                items = [r for r in items if r.simulation_mode == simulation_mode]
            if map_id is not None:
                items = [r for r in items if r.map_id == map_id]
            if q:
                needle = q.lower()
                items = [r for r in items if needle in r.name.lower() or needle in r.run_id.lower()]
            total = len(items)
            return RunList(items=tuple(items[offset:offset + limit]), total=total)

    class FakeArchive:
        async def delete_run(self, run_id: str) -> str:
            if run_id not in runs_store:
                raise RunNotFound(run_id)
            if runs_store[run_id].status == RunStatus.RUNNING:
                raise RunRunningDeleteForbidden("运行中的仿真禁止删除，请先暂停或停止后再删除")
            runs_store.pop(run_id)
            return run_id

    app = create_app(start_consumers=False)
    app.dependency_overrides[queries] = lambda: FakeQueries()
    app.dependency_overrides[archive_service] = lambda: FakeArchive()
    app.dependency_overrides[replay_service] = lambda: replay_svc
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def test_stage5_http_archive_filter_delete_and_replay_contracts(stage5_api_client):
    client = stage5_api_client

    # Filtered GET /runs
    res_all = await client.get("/runs")
    assert res_all.status_code == 200
    assert res_all.json()["total"] == 2

    res_hybrid = await client.get("/runs?simulation_mode=hybrid&status=RUNNING")
    assert res_hybrid.status_code == 200
    assert [item["run_id"] for item in res_hybrid.json()["items"]] == ["run-running"]
    assert res_hybrid.json()["total"] == 1

    res_search = await client.get("/runs?q=清华")
    assert res_search.status_code == 200
    assert [item["run_id"] for item in res_search.json()["items"]] == ["run-finished"]

    # Replay endpoints
    meta = await client.get("/runs/run-finished/replay/meta")
    assert meta.status_code == 200
    assert meta.json()["duration_ms"] == 2000
    assert meta.json()["total_seq"] == 3
    assert meta.json()["initial_state"]["sim_time_ms"] == 0

    state_res = await client.get("/runs/run-finished/replay/state?sim_time_ms=2000")
    assert state_res.status_code == 200
    assert state_res.json()["state"]["status"] == "FINISHED"

    events_res = await client.get("/runs/run-finished/replay/events?after_seq=0&limit=1000")
    assert events_res.status_code == 200
    assert len(events_res.json()["items"]) == 3
    assert (await client.get("/runs/run-finished/replay/events?after_seq=0&limit=1001")).status_code == 422

    agent_res = await client.get("/runs/run-finished/replay/agents/chen-yu?at_seq=3")
    assert agent_res.status_code == 200
    assert agent_res.json()["agent_id"] == "chen-yu"
    assert (await client.get("/runs/run-finished/replay/agents/nobody?at_seq=3")).status_code == 404

    # DELETE /runs/{run_id}: RUNNING -> 409, missing -> 404, non-RUNNING -> 200
    del_running = await client.delete("/runs/run-running")
    assert del_running.status_code == 409
    assert "运行中" in del_running.json()["detail"]

    del_missing = await client.delete("/runs/no-such-run")
    assert del_missing.status_code == 404

    del_ok = await client.delete("/runs/run-finished")
    assert del_ok.status_code == 200
    assert del_ok.json() == {"deleted": True, "run_id": "run-finished"}
    assert (await client.delete("/runs/run-finished")).status_code == 404
