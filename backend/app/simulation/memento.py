"""Opaque snapshot contract and canonical JSON/SHA-256 serialization helpers. 规范位置：app.simulation.memento。"""
from __future__ import annotations
from dataclasses import dataclass
import hashlib
import json
from typing import Any, Protocol


MEMENTO_SCHEMA_VERSION = 1


def encode_memento_state(state: dict[str, Any]) -> tuple[str, str]:
    """Serialize world state to canonical JSON and return (json_text, sha256_hex)."""
    encoded = json.dumps(
        state,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    return encoded, digest


def decode_memento_state(memento: WorldMemento) -> dict[str, Any]:
    """Decode and integrity-verify a WorldMemento payload."""
    actual = hashlib.sha256(memento._opaque_state_json.encode("utf-8")).hexdigest()
    if actual != memento.state_hash:
        raise ValueError("WorldMemento state_hash verification failed")
    parsed = json.loads(memento._opaque_state_json)
    if not isinstance(parsed, dict):
        raise ValueError("WorldMemento state payload must be a JSON object")
    return parsed


@dataclass(frozen=True)
class WorldMemento:
    run_id: str
    seq: int
    sim_time_ms: int
    schema_version: int
    state_hash: str
    _opaque_state_json: str


class ReadOnlyView(Protocol):
    """U07 public replay result; it grants no world or command write capabilities."""

    @property
    def run_id(self) -> str: ...
    @property
    def seq(self) -> int: ...
    @property
    def sim_time_ms(self) -> int: ...
    @property
    def snapshot(self) -> WorldMemento: ...


@dataclass(frozen=True)
class ReplayReadView:
    """Immutable concrete ReadOnlyView returned by ReplayService.state_at."""

    _snapshot: WorldMemento

    @property
    def run_id(self) -> str:
        return self._snapshot.run_id

    @property
    def seq(self) -> int:
        return self._snapshot.seq

    @property
    def sim_time_ms(self) -> int:
        return self._snapshot.sim_time_ms

    @property
    def snapshot(self) -> WorldMemento:
        return self._snapshot
