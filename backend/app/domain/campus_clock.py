"""Run-local, integer campus calendar. No wall-clock reads or global mutable map."""
from datetime import datetime, timedelta
from functools import lru_cache
from typing import Annotated

from pydantic import Field, StrictInt, StrictStr, field_validator

from app.domain.contract_types import ContractModel, PositiveInt

DAY_MINUTES = 1440
MINUTE = 60_000
MealTime = Annotated[StrictStr, Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]
MealWindow = tuple[MealTime, MealTime]


class MealHours(ContractModel):
    """Daily local campus times. They do not control location access."""
    breakfast: MealWindow
    lunch: MealWindow
    dinner: MealWindow

    @field_validator("breakfast", "lunch", "dinner")
    @classmethod
    def same_day(cls, interval: MealWindow) -> MealWindow:
        if interval[0] >= interval[1]:
            raise ValueError("供餐开始时间须早于同日结束时间")
        return interval


# Keep this version stable for clock-enabled runs created before meal_hours existed.
TSINGHUA_MEALS_V1 = MealHours(
    breakfast=("06:30", "09:00"), lunch=("11:00", "13:30"), dinner=("17:00", "19:30"),
)


def meal_hours_for(config: dict) -> MealHours | None:
    if not config.get("campus_clock") or config.get("map_id") != "tsinghua-grid-v1":
        return None
    raw = config.get("meal_hours")
    return TSINGHUA_MEALS_V1 if raw is None else MealHours.model_validate(raw)


def parse_at(value: str) -> datetime:
    if not isinstance(value, str) or len(value) != 16:
        raise ValueError("需要 YYYY-MM-DDTHH:mm")
    dt = datetime.fromisoformat(value)
    if dt.isoformat(timespec="minutes") != value:
        raise ValueError("需要 YYYY-MM-DDTHH:mm")
    return dt


class CampusClock(ContractModel):
    start_at: str = "2026-09-07T06:00"
    time_multiplier: Annotated[StrictInt, Field(ge=1, le=120)] = 60
    ms_per_tile: PositiveInt = 160

    @field_validator("start_at")
    @classmethod
    def check_start(cls, value: str) -> str:
        if not 2 <= parse_at(value).year <= 9998:
            raise ValueError("起始年需为 0002–9998")
        return value

    def now(self, sim_ms: int) -> datetime:
        return parse_at(self.start_at) + timedelta(milliseconds=sim_ms * self.time_multiplier)

    def format(self, sim_ms: int, *, weekday: bool = False) -> str:
        dt = self.now(sim_ms)
        stamp = dt.isoformat(timespec="minutes")
        return stamp + (" 星期" + "一二三四五六日"[dt.weekday()] if weekday else "")

    def duration(self, minutes: int) -> int:
        return -(-minutes * MINUTE // self.time_multiplier)

    def minutes(self, sim_ms: int) -> int:
        return -(-sim_ms * self.time_multiplier // MINUTE)

    def at(self, value: str) -> int:
        delta = parse_at(value) - parse_at(self.start_at)
        return self.duration(delta.days * DAY_MINUTES + delta.seconds // 60)

    def cycle(self, sim_ms: int) -> str:
        return (self.now(sim_ms) - timedelta(hours=4)).date().isoformat()

    def window(self, start: int, end: int) -> dict[str, int]:
        dt = self.now(0)
        offset = start - dt.hour * 60 - dt.minute
        if offset < 0:
            offset += DAY_MINUTES
        return {"starts_at_ms": self.duration(offset), "ends_at_ms": self.duration(offset + end - start)}


@lru_cache(maxsize=128)
def _clock(start_at: str, multiplier: int, ms_per_tile: int) -> CampusClock:
    return CampusClock(start_at=start_at, time_multiplier=multiplier, ms_per_tile=ms_per_tile)


def clock_for(config: dict) -> CampusClock | None:
    raw = config.get("campus_clock")
    if config.get("schema_version") != 3 or not raw:
        return None
    return _clock(raw["start_at"], raw["time_multiplier"], raw["ms_per_tile"])


def sleeping(actor) -> bool:
    return actor.action_type == "WAIT" and actor.action_payload.get("activity_kind") == "sleep"


def routine_view(actor) -> dict:
    kind = actor.action_payload.get("activity_kind", "other") if actor.action_type == "WAIT" else None
    return {"activity_kind": kind, "is_sleeping": sleeping(actor),
            "expected_wake_at_sim_time_ms": actor.action_ends_at_ms if sleeping(actor) else None}
