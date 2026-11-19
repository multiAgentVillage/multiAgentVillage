"""Pure read projection of persisted action segments at authoritative sim time."""
from math import hypot

from app.application.workbench import AgentView, MoveView, Position


def interpolate(action: MoveView, sim_time_ms: int) -> Position:
    remaining = max(0, sim_time_ms - action.started_at_ms)
    for segment in action.segments:
        if remaining <= segment.duration_ms:
            lengths = [hypot(b.x - a.x, b.y - a.y) for a, b in zip(segment.path, segment.path[1:])]
            distance = sum(lengths) * remaining / segment.duration_ms
            for index, length in enumerate(lengths):
                if 0 < length and distance <= length:
                    a, b = segment.path[index:index + 2]
                    ratio = distance / length
                    return Position(x=a.x + (b.x - a.x) * ratio, y=a.y + (b.y - a.y) * ratio)
                distance -= length
            return segment.path[-1]
        remaining -= segment.duration_ms
    return action.segments[-1].path[-1]


def project_agent(row, snapshot: dict, sim_time_ms: int, location_names: dict[str, str]) -> AgentView:
    profile = next((a for a in snapshot.get("agents", []) if a["agent_id"] == row.agent_id), {})
    plan = row.plan or {}
    legacy = snapshot.get("schema_version", 1) != 2
    action = None
    if not legacy and row.action_id and row.action_type == "MOVE":
        payload = row.action_payload or {}
        action = MoveView(
            action_id=row.action_id, from_location_id=payload["from_location_id"],
            to_location_id=payload["to_location_id"], segments=payload["segments"],
            started_at_ms=row.action_started_at_ms, ends_at_ms=row.action_ends_at_ms,
        )
    position = Position.model_validate(row.position) if row.position else None
    if action and action.segments:
        position = interpolate(action, sim_time_ms)
    remaining = sorted((s for s in profile.get("schedule", [])
                        if s.get("schedule_id") not in plan.get("completed_schedule_ids", [])),
                       key=lambda s: (s["at_sim_time_ms"], s["schedule_id"])) if not legacy else []
    return AgentView(
        agent_id=row.agent_id, name=profile.get("name", row.agent_id),
        location_id=row.location_id, location_name=location_names.get(row.location_id),
        position=position, current_goal=remaining[0]["target_location_id"] if remaining else None,
        action=action, plan_version=row.plan_version,
        last_decision=plan.get("last_decision") if not legacy else None,
    )
