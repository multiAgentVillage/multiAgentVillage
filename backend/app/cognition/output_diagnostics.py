"""Allowlisted observations of failed responses. Never serialize exception text or free text."""
import json
from typing import get_args

from app.cognition.prompts import _extract_json_object
from app.domain.decisions import ActionType, ActivityKind, DecisionContext
from app.ports.model_gateway import InvalidModelOutput


# Preserve the older model_calls.error_code categories used by the historical reports.
# Only fixed labels leave the parser boundary. Some exceptions include arbitrary model text.
_DETAILS = {
    "invalid MOVE target:": "move_target_unavailable",
    "MOVE target equals": "move_already_here",
    "invalid or non-nearby TALK target:": "talk_target_unavailable",
    "WAIT target must be null": "wait_has_target",
    "target must be string": "target_type",
    "JOIN_ACTIVITY requires target": "join_missing_target",
    "unknown activity target:": "join_unknown_activity",
    "actor is not nearby activity": "join_outside_arena",
    "invalid activity target": "join_ineligible",
    "missing opening message": "host_missing_opening",
    "conflicting conversation action": "conversation_action_conflict",
    "conflicting duration fields": "multiple_durations",
    "conflicting message": "unexpected_message",
    "cannot TALK while moving": "talk_while_moving",
    "cannot JOIN_ACTIVITY while moving": "join_while_moving",
    "cannot WAIT while moving": "wait_while_moving",
    "dialogue turn limit": "turn_limit",
    "TALK requires": "talk_missing_message",
    "long sleep requires own bed": "sleep_outside_bed",
    "missing schedule_items": "schedule_items_type",
    "no valid schedule items": "schedule_items_invalid",
    "missing speech field": "speech_missing_message",
    "invalid speech field": "speech_invalid_message",
    "invalid speech JSON": "speech_json",
    "model output is empty": "empty",
    "model output root": "root_type",
    "model output JSON parse failed": "invalid_json",
    "model output does not contain": "no_json",
}
_FIELDS = (
    "action", "target", "continue_current", "message", "end_conversation", "aloud", "activity_kind",
    "duration_ms", "duration_minutes", "until", "activity_description", "location_note",
    "schedule_items", "schedule_updates", "memory_importance_updates", "activity_id",
    "target_location_id", "target_agent_id", "action_type", "emoji",
)


def _target_kind(ctx: DecisionContext, value: str) -> str:
    if not value:
        return "blank"
    if value == ctx.location_id:
        return "here"
    if value == ctx.agent_id:
        return "self"
    for loc in ctx.known_locations:
        if value == loc.location_id:
            return "location_id" if loc.is_open else "closed_location"
        if value == loc.name:
            return "location_name"
    for activity in ctx.known_activities:
        if value == activity.activity_id:
            return "activity_id"
        if value == activity.name:
            return "activity_name"
    for peer in ctx.nearby_agents:
        if value == peer.agent_id:
            return "hosting_peer" if peer.hosting else "peer_" + peer.status
        if value == peer.name:
            return "peer_name"
    return "unknown"


def describe_output(ctx: DecisionContext, phase: str, error: InvalidModelOutput,
                    text: str, category: str) -> tuple[dict, dict | None]:
    """Return durable metadata and a separate, opt-in sanitized JSON sample."""
    detail = next((code for prefix, code in _DETAILS.items() if str(error).startswith(prefix)), category)
    info = dict(phase=phase, detail=detail, response_chars=len(text),
                sim_ms=ctx.sim_time_ms, context_seq=ctx.context_event_seq, trigger=ctx.trigger_event_type)
    if isinstance(error.__cause__, json.JSONDecodeError):
        info["json_error"] = {"line": error.__cause__.lineno, "column": error.__cause__.colno}
    if error.error_code == "invalid_model_output.speech_json":
        # The speech parser also rejects duplicate keys and non-finite numbers.
        # A second, more permissive parse would misrepresent what the model returned.
        return info, None
    try:
        obj = _extract_json_object(text)
    except (InvalidModelOutput, RecursionError):
        return info, None

    sample = {}
    for field in _FIELDS:
        if field not in obj:
            continue
        value = obj[field]
        if value is None or type(value) is bool:
            sample[field] = value
        elif isinstance(value, str):
            sample[field] = {"type": "str", "chars": len(value), "blank": not value.strip()}
        elif field in ("duration_minutes", "duration_ms") and type(value) is int and abs(value) <= 86_400_000:
            sample[field] = value
        else:
            sample[field] = {"type": type(value).__name__}
    info["field_types"] = {k: type(obj[k]).__name__ for k in sample}
    info["extra_field_count"] = len(obj) - len(sample)
    action = obj.get("action")
    if isinstance(action, str) and action.strip().upper() in (*ActionType, "CONTINUE_CURRENT"):
        info["action"] = sample["action"] = action.strip().upper()
    if obj.get("activity_kind") in get_args(ActivityKind):
        sample["activity_kind"] = obj["activity_kind"]
    target = obj.get("target")
    if isinstance(target, str):
        value = target.strip()
        kind = info["target_kind"] = _target_kind(ctx, value)
        # Only echo references already known to this agent. Unknown targets may contain private text.
        if kind not in ("unknown", "blank") and len(value) <= 128:
            sample["target"] = value
    if isinstance(obj.get("message"), str):
        info["message_chars"] = len(obj["message"])
    return info, sample
