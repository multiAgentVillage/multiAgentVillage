"""Offline Alembic 0004 parity checks and CommandProcessor v3 atomic transaction tests."""
from copy import deepcopy
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest

from app.application.command_processor import CommandProcessor, ProcessStatus
from app.domain.campus_world import CampusWorld
from app.domain.commands import CommandEnvelope
from app.domain.configuration import default_v3_config
from app.domain.events import DomainEvent, EventType
from app.domain.maps import load_map_manifest
from app.domain.run_states import RunStatus
from app.domain.world import AgentRuntime, LocationRuntime
from app.infrastructure.postgres.models import Base, EVENT_TYPES
from app.infrastructure.postgres.repositories import RuntimeCommandCodec


def _make_v3_world(status: RunStatus = RunStatus.DRAFT) -> CampusWorld:
    cfg = default_v3_config()
    manifest = load_map_manifest(cfg["map_id"])
    spots = manifest.spot_map()
    locations = {
        item["location_id"]: LocationRuntime(
            location_id=item["location_id"],
            position={"x": spots[item["location_id"]].position.x, "y": spots[item["location_id"]].position.y},
            state={
                "position": {"x": spots[item["location_id"]].position.x, "y": spots[item["location_id"]].position.y},
                "tile": {"x": spots[item["location_id"]].tile.x, "y": spots[item["location_id"]].tile.y},
                "sector_id": spots[item["location_id"]].sector_id,
                "arena_id": spots[item["location_id"]].arena_id,
                "object_name": spots[item["location_id"]].object_name,
                "notes": [],
            },
        )
        for item in cfg["locations"]
    }
    agents = {
        item["agent_id"]: AgentRuntime(
            agent_id=item["agent_id"],
            location_id=item["initial_location_id"],
            position={
                "x": spots[item["initial_location_id"]].position.x,
                "y": spots[item["initial_location_id"]].position.y,
                "tile_x": spots[item["initial_location_id"]].tile.x,
                "tile_y": spots[item["initial_location_id"]].tile.y,
                "arena_id": spots[item["initial_location_id"]].arena_id,
            },
            plan={"completed_schedule_ids": []},
        )
        for item in cfg["agents"]
    }
    return CampusWorld("run-v3", status, 0, 0, 0, tuple(agents), cfg, agents, locations)


def _place(world: CampusWorld, agent_id: str, location_id: str) -> None:
    loc = world.locations[location_id]
    agent = world.agents[agent_id]
    agent.location_id = location_id
    agent.position = {
        "x": loc.position["x"], "y": loc.position["y"],
        "tile_x": loc.tile[0], "tile_y": loc.tile[1], "arena_id": loc.arena_id,
    }


def test_alembic_revision_chain_and_0004_parity_with_orm():
    backend_dir = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))

    script = ScriptDirectory.from_config(cfg)
    assert script.get_heads() == ["0007_world_objects"]
    siblings = {"0006_cognitive_memory", "0006_world_objects"}
    assert set(script.get_revision("0007_world_objects").down_revision) == siblings
    revisions = [rev.revision for rev in script.walk_revisions("base", "heads")]
    assert revisions[0] == "0007_world_objects"
    assert set(revisions[1:3]) == siblings
    assert revisions[3:] == [
        "0005_memory_embeddings",
        "0004_v3_interaction",
        "0003_w2_runtime",
        "0002_core_schema",
        "0001_baseline",
    ]

    # ORM metadata contains both 25-agent indexes, ActionCompleted, and 0005 embedding columns
    assert "ActionCompleted" in EVENT_TYPES
    assert set(EVENT_TYPES) == {item.value for item in EventType}
    dj_indexes = {idx.name: tuple(idx.columns.keys()) for idx in Base.metadata.tables["decision_jobs"].indexes}
    mem_table = Base.metadata.tables["memories"]
    mem_indexes = {idx.name: tuple(idx.columns.keys()) for idx in mem_table.indexes}
    assert dj_indexes["ix_decision_jobs_run_status"] == ("run_id", "status")
    assert mem_indexes["ix_memories_agent_importance"] == ("run_id", "agent_id", "importance")
    assert "embedding" in mem_table.c and mem_table.c["embedding"].nullable
    assert "embedding_model" in mem_table.c and mem_table.c["embedding_model"].nullable

    # Offline upgrade and downgrade SQL compile cleanly and contain all 0004 & 0005 DDL objects
    up_buf = StringIO()
    cfg.output_buffer = up_buf
    command.upgrade(cfg, "0003_w2_runtime:head", sql=True)
    up_sql = up_buf.getvalue()
    assert "CREATE TABLE cognitive_entries" in up_sql
    assert "ADD COLUMN world_objects JSONB" in up_sql
    assert all(value in up_sql for value in ("PlaceObject", "RemoveObject", "ObjectPlaced", "ObjectMoved", "ObjectObserved", "ObjectRemoved"))
    assert "ActionCompleted" in up_sql
    assert "ix_decision_jobs_run_status" in up_sql
    assert "ix_memories_agent_importance" in up_sql
    assert "ADD COLUMN embedding JSONB" in up_sql
    assert "ADD COLUMN embedding_model VARCHAR(200)" in up_sql

    down_buf = StringIO()
    cfg.output_buffer = down_buf
    command.downgrade(cfg, "head:0003_w2_runtime", sql=True)
    down_sql = down_buf.getvalue()
    assert "DROP TABLE cognitive_entries" in down_sql
    assert "DROP COLUMN world_objects" in down_sql
    assert "DROP COLUMN embedding_model" in down_sql
    assert "DROP COLUMN embedding" in down_sql
    assert "DROP INDEX ix_decision_jobs_run_status" in down_sql
    assert "DROP INDEX ix_memories_agent_importance" in down_sql


@pytest.mark.parametrize("start,missing,applied", [
    ("0006_cognitive_memory", "ADD COLUMN world_objects JSONB", "CREATE TABLE cognitive_entries"),
    ("0006_world_objects", "CREATE TABLE cognitive_entries", "ADD COLUMN world_objects JSONB"),
])
def test_upgrade_either_published_branch_applies_only_missing_schema(start, missing, applied):
    backend_dir = Path(__file__).resolve().parents[1]
    sql = StringIO()
    cfg = Config(str(backend_dir / "alembic.ini"), output_buffer=sql)
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    command.upgrade(cfg, f"{start}:head", sql=True)
    text = sql.getvalue()
    assert text.count(missing) == 1 and applied not in text
    assert "0007_world_objects" in text
    assert "DROP TABLE" not in text and "DROP COLUMN" not in text


class V3Store:
    def __init__(self):
        self.world = _make_v3_world(RunStatus.DRAFT)
        self.inputs, self.receipts, self.events, self.outbox = [], {}, [], []
        self.fail_outbox = False

    def append(self, kind: str, payload: dict | None = None):
        cmd = CommandEnvelope(
            command_id=f"cmd-{uuid4().hex}",
            request_id=f"req-{uuid4().hex}",
            run_id=self.world.run_id,
            type=kind,
            payload=payload or {},
        )
        self.inputs.append(cmd)
        return cmd


class V3MemoryUow:
    def __init__(self, store: V3Store):
        self.store = store

    async def __aenter__(self):
        from app.domain.world import ExecutionContext
        self._ctx = ExecutionContext
        self.tx = SimpleNamespace(
            world=deepcopy(self.store.world),
            inputs=list(self.store.inputs),
            receipts=dict(self.store.receipts),
            events=list(self.store.events),
            outbox=list(self.store.outbox),
        )
        self.worlds = SimpleNamespace(load=self.load, save=self.save)
        self.commands = SimpleNamespace(
            next_eligible=self.next, defer=self.defer, finish=self.finish, execution_context=self.context,
        )
        self.events = SimpleNamespace(append_with_seq=self.append)
        self.outbox = SimpleNamespace(add=self.publish)
        self.snapshots = None
        return self

    async def __aexit__(self, *_):
        pass

    async def load(self, *_args, **_kwargs):
        return self.tx.world

    async def save(self, world):
        self.tx.world = world

    async def next(self, *_args, **_kwargs):
        return next((cmd for cmd in self.tx.inputs if cmd.command_id not in self.tx.receipts), None)

    async def context(self, command_id: str):
        return self._ctx(command_id, "v3-trace", "v3-cause")

    async def defer(self, _):
        pass

    async def finish(self, receipt):
        self.tx.receipts[receipt.command_id] = receipt

    async def append(self, _, drafts):
        events = []
        for draft in drafts:
            self.tx.world.last_seq += 1
            events.append(DomainEvent(**draft.model_dump(), event_id=f"evt-{uuid4().hex}", seq=self.tx.world.last_seq))
        self.tx.events.extend(events)
        return tuple(events)

    async def publish(self, events):
        self.tx.outbox.extend(events)
        if self.store.fail_outbox:
            raise ConnectionError("injected outbox failure")

    async def commit(self):
        self.store.__dict__.update(self.tx.__dict__)


async def test_command_processor_v3_talk_wait_completion_and_rollback():
    store = V3Store()
    _place(store.world, "lin-xia", "library-desk-1")
    _place(store.world, "sun-ke", "library-desk-2")
    _place(store.world, "chen-yu", "library-stacks")
    processor = CommandProcessor(lambda: V3MemoryUow(store), RuntimeCommandCodec())

    for kind in ("ValidateConfig", "StartRun"):
        store.append(kind)
        assert (await processor.process_next("run-v3")).status == ProcessStatus.APPLIED

    # Outbox failure rolls back TALK + MessageDelivered atomically
    talk_cmd = store.append("ProposeAction", {
        "run_epoch": 0, "agent_plan_version": 0, "resource_revisions": [],
        "proposal": {
            "agent_id": "lin-xia", "action": "TALK", "target": "sun-ke",
            "source": "model", "summary": "发起交流", "message": "一起看书吗？",
        },
        "expires_at_sim_time_ms": 60000,
    })
    store.fail_outbox = True
    with pytest.raises(ConnectionError):
        await processor.process_next("run-v3")
    assert store.world.agents["lin-xia"].action_id is None
    assert store.world.agents["lin-xia"].state.get("chatting_with") is None
    store.fail_outbox = False

    # Retry succeeds atomically
    res = await processor.process_next("run-v3")
    assert res.status == ProcessStatus.APPLIED and len(res.event_ids) == 3
    assert store.receipts[talk_cmd.command_id].result_event_ids == res.event_ids

    # Complete Turn 1 -> ActionCompleted committed atomically; inter-turn lock still blocks chen-yu
    assert await processor.advance_time("run-v3", 4000)
    lin = store.world.agents["lin-xia"]
    store.append("CompleteAction", {
        "action_id": lin.action_id, "agent_id": "lin-xia",
        "run_epoch": 0, "agent_plan_version": lin.plan_version, "due_sim_time_ms": lin.action_ends_at_ms,
    })
    comp_res = await processor.process_next("run-v3")
    assert comp_res.status == ProcessStatus.APPLIED
    assert store.events[-1].type == EventType.ACTION_COMPLETED

    # Third party chen-yu rejected with ActionRejected(reason="target_busy") during inter-turn gap
    store.append("ProposeAction", {
        "run_epoch": 0, "agent_plan_version": 0, "resource_revisions": [],
        "proposal": {
            "agent_id": "chen-yu", "action": "TALK", "target": "sun-ke",
            "source": "model", "summary": "插话", "message": "你们在聊什么？",
        },
        "expires_at_sim_time_ms": 60000,
    })
    rej_res = await processor.process_next("run-v3")
    assert rej_res.status == ProcessStatus.REJECTED
    assert store.events[-1].type == EventType.ACTION_REJECTED
    assert store.events[-1].payload["reason"] == "target_busy"
