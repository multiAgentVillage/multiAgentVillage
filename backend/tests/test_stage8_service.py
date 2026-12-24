"""Pure module tests. No real map, agent runtime, database, or model is needed."""
from dataclasses import dataclass

import pytest
from pydantic import ValidationError

from app.domain.errors import CommandRejected
from app.domain.world_objects import ObjectSettings, inventory, perceived_objects, settings_for
from app.domain.world_objects.events import apply_object_event
from app.domain.world_objects.service import Actor, ObjectService


@dataclass
class SmallGrid:
    map_id: str = "new-map"

    def is_walkable(self, tile_x, tile_y):
        return 0 <= tile_x < 11 and 0 <= tile_y < 4

    def arena_at(self, tile_x, tile_y):
        return "west" if tile_x < 5 else "east"


def commit(objects, change):
    apply_object_event(objects, change.kind, change.payload())


def test_service_accepts_unknown_maps_actors_and_authorized_player_adapter():
    objects = {}
    grid = SmallGrid()
    options = ObjectSettings(enabled=True)
    service = ObjectService(options, objects, grid, 6)
    change = service.place_object(oid="o", tile=(4, 2), name="钥匙", description="三楼",
                                  portable=True, visibility="room")
    assert not objects
    commit(objects, change)
    actors = [Actor(str(i), (4, 2), True, True) for i in range(25)]
    player = Actor("future-player", (4, 2), True, True, automated=False)
    actors.extend([player, Actor("other-room", (5, 2), True, True), Actor("asleep", (4, 2), False, False)])
    for observation in service.observations(actors):
        commit(objects, observation)
    assert len(objects["o"].observed_by) == 26
    assert not list(service.observations(actors))
    assert not perceived_objects(objects, "0", "west", (4, 2), 6, map_id="unrelated")
    assert "observed_by" not in objects["o"].view().model_dump()
    with pytest.raises(CommandRejected, match="invalid_action"):
        service.interact(player, action="DESTROY", oid="o", version=1)
    commit(objects, service.interact(player, action="PICK_UP", oid="o", version=1))
    assert not inventory(objects, "0")
    assert inventory(objects, "future-player")[0].version == 2
    with pytest.raises(CommandRejected, match="stale_object"):
        service.interact(actors[0], action="PICK_UP", oid="o", version=1)
    player_at_target = Actor("future-player", (9, 1), True, True, automated=False)
    commit(objects, service.interact(player_at_target, action="PLACE", oid="o", version=2, hide=True))
    assert objects["o"].arena_id == "east"
    assert objects["o"].observed_by == ()
    assert not inventory(objects, "future-player")


def test_settings_are_strict_and_v3_only():
    for raw in ({"enabled": 1}, {"max_objects": 0}, {"max_objects": 513}, {"typo": True}):
        with pytest.raises(ValidationError):
            ObjectSettings.model_validate(raw)
    for version in (1, 2):
        assert not settings_for({"schema_version": version, "map_id": "x",
                                 "world_objects": {"enabled": True}}).enabled
    assert not settings_for({"schema_version": 3, "map_id": "x"}).enabled
