"""Shared fallback intent. Workers suggest it and CampusWorld independently verifies it."""
from hashlib import sha256

from app.domain.campus_clock import CampusClock
from app.domain.decisions import ActionProposal, ActionType
from app.domain.travel import distance


def wash_locations(bed: str) -> list[str]:
    public = ["dorm-washroom-sinks"]
    if bed.startswith("zhaolan-prof-"):
        return [bed.removesuffix("-bed") + "-wash", *public]
    return public


def routine(clock: CampusClock, now: int, seed: int, agent_id: str, bed: str, here: str | None,
            available: set[str], map_id: str | None, tile: tuple[int, int] | None,
            last_step: str | None, next_due: int | None) -> ActionProposal:
    number = int.from_bytes(sha256(f"{seed}:{agent_id}".encode()).digest()[:4], "big")
    offset = number % 21
    origin = clock.now(0)
    start = origin.hour * 60 + origin.minute
    day, minute = divmod(start + now * clock.time_multiplier // 60000 - offset, 1440)
    home = bed.removesuffix("-bed").removesuffix("-beds")
    professor = bed.startswith("zhaolan-prof-")
    staff = professor or bed.startswith("dorm-counselor")
    office = home + ("-office" if bed.startswith("dorm-counselor") else "-study")
    work = [office, home + "-desk", "xuetang-desks", "old-lib-desks", "old-lib-carrel-desks"]
    if not staff and not bed.startswith("dorm-grad"):
        work = [work[2 + number % 3], *work]
    wash = wash_locations(bed)
    meals = ["canteen-dining-tables", "canteen-coffee-lounge"]
    leisure = ["plaza-benches", "lotus-shore-bench", "canteen-coffee-lounge", "dorm-lobby-lounge"]
    leisure = [leisure[number % len(leisure)], *leisure]
    study = "work" if staff else "study"
    label = "工作与科研" if staff else "学习"
    windows = (
        (390, "wash", "早间洗漱", wash),
        (450, "meal", "吃早餐", meals),
        (690, study, label, work),
        (750, "meal", "吃午餐", meals),
        (810, "rest", "午间休息", [here]),
        (1050, study, label, work),
        (1110, "meal", "吃晚餐", meals),
        (1290, "leisure", "晚间休闲", leisure),
        (1340, "wash", "晚间洗漱", wash),
        (1350, "rest", "返寝休息", [bed]),
        (1800, "sleep", "睡觉", [bed]),
    )
    if minute < 360:
        day -= 1
        minute += 1440
    end, kind, description, locations = next(w for w in windows if minute < w[0])
    if day < 0 and start == 360 and kind == "sleep":
        kind, description, locations = "rest", "起床前休息", [here]
    step = f"{day}/{end}/{kind}"
    deadline = clock.duration(day * 1440 + end + offset - start)
    if kind != "sleep" and next_due is not None:
        deadline = min(deadline, next_due)
    target = next((loc for loc in locations if loc in available and (
        loc == here or not map_id or not tile or distance(map_id, tile, loc) is not None)), here)
    if step == last_step:
        target, kind, description = here, "rest", "短暂休息"
    if target and target != here:
        return ActionProposal(agent_id=agent_id, source="rule", action=ActionType.MOVE, target=target,
                              summary=f"前往{target}，准备{description}", routine_step=step)
    if kind in ("meal", "wash"):
        deadline = min(deadline, now + clock.duration(30 if kind == "meal" else 15))
    return ActionProposal(agent_id=agent_id, source="rule", action=ActionType.WAIT, target=None,
                          summary=description, activity_description=description, activity_kind=kind,
                          until_sim_time_ms=deadline, routine_step=step)
