"""Immutable, run-local objects. The observer list is never sent to decision prompts."""
from typing import Literal

from pydantic import StrictBool, StrictStr, model_validator

from app.domain.contract_types import ContractModel, Identifier, NonNegativeInt, PositiveInt


class ObjectView(ContractModel):
    object_id: Identifier
    map_id: Identifier | None = None
    version: PositiveInt = 1
    name: Identifier
    description: StrictStr
    portable: StrictBool = True
    visibility: Literal["public", "room"]
    tile_x: NonNegativeInt | None
    tile_y: NonNegativeInt | None
    arena_id: Identifier | None
    holder_id: Identifier | None = None
    hidden: StrictBool = False

    @model_validator(mode="after")
    def check_position(self):
        if self.holder_id:
            if not self.portable or self.arena_id or self.tile_x is not None or self.tile_y is not None or self.hidden:
                raise ValueError("held object cannot also be on the ground")
        elif self.tile_x is None or self.tile_y is None or (self.visibility == "room" and not self.arena_id):
            raise ValueError("missing ground position")
        return self


class WorldObject(ObjectView):
    observed_by: tuple[Identifier, ...] = ()

    def view(self) -> ObjectView:
        return ObjectView.model_validate(self.model_dump(exclude={"observed_by"}))

    def observe(self, agent_id: str) -> "WorldObject":
        return self.model_copy(update={"observed_by": tuple(sorted({*self.observed_by, agent_id}))})

    def moved(self, **changes) -> "WorldObject":
        return WorldObject.model_validate({
            **self.model_dump(), **changes, "version": self.version + 1, "observed_by": (),
        })


def load_objects(raw: dict | None) -> dict[str, WorldObject]:
    objects = {key: WorldObject.model_validate(value) for key, value in (raw or {}).items()}
    if any(key != obj.object_id for key, obj in objects.items()):
        raise ValueError("object key mismatch")
    return objects


def dump_objects(objects: dict[str, WorldObject]) -> dict:
    return {key: obj.model_dump(mode="json") for key, obj in objects.items()}


def object_views(objects: dict[str, WorldObject]) -> tuple[ObjectView, ...]:
    return tuple(objects[key].view() for key in sorted(objects))
