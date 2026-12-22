"""Small live-only control projection from the same consistent sample as RunView."""
from math import hypot

from app.application.workbench import PlayerView
from app.domain.campus_clock import sleeping
from app.domain.player import player_id
from app.domain.world_objects.visibility import perceived_objects, reachable


def player_view(config, agents, objects, now: int) -> PlayerView | None:
    aid = player_id(config)
    if not aid:
        return None
    by_id = {a.agent_id: a for a in agents}
    me = by_id.get(aid)
    if not me:
        return None
    pos = me.position or {}
    arena = pos.get("arena_id")
    tile = (pos["tile_x"], pos["tile_y"]) if "tile_x" in pos and "tile_y" in pos else None
    radius = (config.get("perception") or {}).get("vision_radius_tiles", 6)
    conv = (me.state or {}).get("active_conversation") or {}
    partner = by_id.get(conv.get("partner_agent_id"))
    speaking = me.action_type == "TALK" or bool(partner and partner.action_type == "TALK")
    if not speaking and now >= conv.get("locked_until_ms", 0):
        conv = {}
    nearby = []
    if arena and tile and me.action_type not in ("MOVE", "TALK"):
        for other in agents:
            loc = other.position or {}
            if (other.agent_id == aid or sleeping(other) or other.action_type in ("MOVE", "TALK")
                    or (other.action_payload or {}).get("activity_role") == "host"):
                continue
            chat = (other.state or {}).get("active_conversation") or {}
            if now < chat.get("locked_until_ms", 0) and chat.get("partner_agent_id") != aid:
                continue
            if loc.get("arena_id") != arena or "tile_x" not in loc or "tile_y" not in loc:
                continue
            distance = hypot(tile[0] - loc["tile_x"], tile[1] - loc["tile_y"])
            if distance <= radius:
                nearby.append((distance, other.agent_id))
    visible = perceived_objects(objects, aid, arena, tile, radius, map_id=config["map_id"])
    return PlayerView(
        agent_id=aid, nearby=tuple(key for _, key in sorted(nearby)),
        pickup=tuple(obj.object_id for obj in visible if not obj.holder_id and reachable(obj, arena, tile)),
        conversation_id=conv.get("conversation_id"), last_speaker_id=conv.get("last_speaker_id"),
        locked_until_ms=conv.get("locked_until_ms"), speaking=speaking, ended=conv.get("ended", False),
        busy=bool(me.action_id), message_limit=(config.get("dialogue") or {}).get("max_message_chars", 160),
    )
