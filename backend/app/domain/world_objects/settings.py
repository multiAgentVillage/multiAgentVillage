"""Optional v3 experiment settings. Absent on historical snapshots."""
from typing import Annotated

from pydantic import Field, StrictBool

from app.domain.contract_types import ContractModel


class ObjectSettings(ContractModel):
    enabled: StrictBool = False
    max_objects: Annotated[int, Field(strict=True, ge=1, le=512)] = 128
    allow_user_placement: StrictBool = True
    allow_agent_pickup: StrictBool = True
    allow_agent_hiding: StrictBool = True
    enable_ai_reaction: StrictBool = True

    @property
    def reacts(self) -> bool:
        return self.enabled and self.enable_ai_reaction


OFF = ObjectSettings()


def settings_for(snapshot: dict) -> ObjectSettings:
    raw = snapshot.get("world_objects")
    if snapshot.get("schema_version") != 3 or not raw or not snapshot.get("map_id"):
        return OFF
    return ObjectSettings.model_validate(raw)
