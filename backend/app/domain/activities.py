"""Pure activity policy shared by commands, decision reads and replay."""
from app.domain.maps import load_map_manifest

HOST_WAIT_MINUTES = 10


def config_for(snapshot, activity_id):
    return next((a for a in snapshot.get("activities", ()) if a["activity_id"] == activity_id), {})


def places(cfg, agent_id):
    if cfg.get("host_agent_id") == agent_id:
        return [cfg["location_id"]]
    return cfg.get("participant_location_ids") or [cfg["location_id"]]


def at_spot(snapshot, cfg, actor):
    if actor.location_id not in places(cfg, actor.agent_id):
        return False
    manifest = load_map_manifest(snapshot["map_id"])
    spot = manifest.spot(actor.location_id)
    pos = actor.position
    if spot is None or "x" not in pos or "y" not in pos:
        return False
    tile = manifest.pixel_to_tile(pos["x"], pos["y"])
    return (tile == (pos.get("tile_x", tile[0]), pos.get("tile_y", tile[1]))
            and tile in {(s.x, s.y) for s in spot.effective_slots()})


def current_identity(actor, now):
    if actor.action_type != "JOIN_ACTIVITY" or (actor.action_ends_at_ms or 0) <= now:
        return {"activity_id": None, "activity_role": None}
    return {"activity_id": actor.action_payload.get("activity_id"),
            "activity_role": actor.action_payload.get("activity_role")}


def participating(snapshot, cfg, actor, now):
    return bool(actor and actor.action_id and actor.action_type == "JOIN_ACTIVITY"
                and actor.activity_id == cfg["activity_id"] and actor.action_ends_at_ms > now
                and cfg["starts_at_ms"] <= now < cfg["ends_at_ms"]
                and (not cfg.get("activity_type") or at_spot(snapshot, cfg, actor)))


def activity_view(snapshot, activity, actors, now):
    cfg = {**config_for(snapshot, activity.activity_id), "activity_id": activity.activity_id,
           "name": activity.name, "location_id": activity.location_id,
           "starts_at_ms": activity.starts_at_ms, "ends_at_ms": activity.ends_at_ms}
    state = activity.state or {}
    first = state.get("first_started_at_ms")
    kind = cfg.get("activity_type")
    status = activity.status
    present = sorted(a.agent_id for a in actors if participating(snapshot, cfg, a, now))
    host = cfg.get("host_agent_id")
    if kind and status != "cancelled":
        if now >= activity.ends_at_ms or status == "finished":
            status = "not_held" if host and first is None else "ended"
        elif now < activity.starts_at_ms:
            status = "not_started"
        elif not host:
            status = "open"
        elif host in present:
            status = "active"
        else:
            status = "waiting_host" if first is None else "interrupted"
    if kind and status not in ("active", "open"):
        present = []
    return dict(**cfg, status=status, first_started_at_ms=first,
                active_host_agent_id=host if host in present else None,
                listener_agent_ids=[a for a in present if a != host],
                participant_count=len(activity.participants), speech_count=state.get("speech_count", 0))


def opportunities(activity, clock):
    first = (activity.state or {}).get("first_started_at_ms")
    if first is None:
        return {}
    return {n: first + clock.duration(25 * (n - 1)) for n in range(2, 5)
            if first + clock.duration(25 * (n - 1)) + clock.duration(10) <= activity.ends_at_ms}


def due_slot(activity, clock, now):
    used = (activity.state or {}).get("consumed", 0)
    if now + clock.duration(10) > activity.ends_at_ms:
        return None
    return max((n for n, t in opportunities(activity, clock).items() if t <= now and n > used), default=None)


def recovery_slot(activity, clock, now):
    return next((n for n, t in opportunities(activity, clock).items()
                 if n > activity.state.get("consumed", 0) and t > now), None)
