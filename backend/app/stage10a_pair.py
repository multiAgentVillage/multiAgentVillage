"""Operator command for two editable templates. Does not create, start or edit a Run."""
import argparse
import asyncio
from copy import deepcopy
import json
import random

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.bootstrap import build_resources
from app.config import Settings
from app.domain.campus_clock import clock_for
from app.domain.configuration import default_v3_config, validate_config
from app.domain.maps import assign_initial_agent_positions, load_map_manifest
from app.domain.routine import routine
from app.infrastructure.postgres.experiments import _profile_values, creation_intent_hash
from app.infrastructure.postgres.models import AgentProfile, Experiment

IDS = ("stage10a-48h-a-v2", "stage10a-48h-b-v2")
TITLES = ("A · 清华园 48h v2 · 单轮对照", "B · 清华园 48h v2 · 多轮认知")
# Only the speakers start out knowing the two complementary observations.
HOOKS = {
    "shen-zhixing": ("我在庭院采光调研笔记里记过：青枫院西窗装的是斜纹格栅，南窗装的是直纹格栅。",
                     "第一天上午讲座聊聊青枫院的窗户设计，次日上午继续和大家交流校园老建筑的采光巧思。"),
    "lu-mingyuan": ("我在采光模拟实验里测到：斜纹格栅在傍晚能明显减弱西晒眩光，直纹格栅则没有这个效果；我还不清楚校园里哪栋院子用了斜纹格栅。",
                    "第一天下午研讨会分享斜纹与直纹格栅的傍晚采光对比结果，次日和大家交流实际观察到的例子。"),
    "sun-ke": ("我最近在写一篇关于校园建筑采光的随笔，很想听听建筑系和工科老师各自的观察。",
               "尽量参加大礼堂早场讲座与清华学堂午后研讨，整理两边的收获，有空也和校报同学聊聊。"),
    "li-mu": ("校报校园风物专栏还差一篇建筑采光特稿，我平时常找王悦搭档配图和定图注。",
              "第一天下午在咖啡角找王悦约个次日午饭碰面看图稿的时间地点；第二天顺便找孙可聊聊采光选题。"),
    "wang-yue": ("我最近拍和画了不少秋日校园光影速写，很想给校报专栏配图。",
                 "第一天下午去咖啡角和李沐聊配图合作，合适的话就定下碰面一起整理图稿。"),
    "chen-yu": ("我在老馆整理一份校园建筑采光案例笔记，想找有兴趣的同学交流补充。",
                "上午在老馆研习间整理案例，下午去清华学堂参加研讨会和大家聊聊。"),
    "lin-xia": ("秋日荷塘光影很有诗意，我想在诗会上和大家分享写生感受与新诗。",
                "两晚都在荷塘主持诗会，和大家一起读诗、聊写生灵感和校园秋色。"),
}


def pair():
    base = default_v3_config("tsinghua17_hybrid")
    base.pop("cognition")
    base["name"] = "清华园 · 两日采光观察与校报协作"
    base["budget"]["max_model_requests"] = 4000
    clock = clock_for(base)
    for actor in base["agents"]:
        if hook := HOOKS.get(actor["agent_id"]):
            actor["initial_memories"].append(hook[0])
            actor["goals"].append(hook[1])
    events = base["activities"]
    windows = {
        "tsinghua-lecture": (540, 630, "大礼堂·校园建筑与采光", "聊聊青枫院等校园老建筑的窗户与采光设计。", "延伸聊聊大家眼中校园建筑的光影细节。"),
        "lotus-poetry-salon": (1140, 1215, "荷塘·秋日诗会与写生", "围绕秋日荷塘光影读诗、分享写生与随感。", "继续共读秋日小诗，聊聊最近打动自己的校园画面。"),
        "xuetang-ai-seminar": (840, 915, "清华学堂·采光实验研讨", "分享斜纹与直纹遮光格栅的傍晚采光对比实验。", "结合大家这两天的观察，继续交流建筑遮光思路。"),
        "zijing-coffee-chat": (960, 1020, "紫荆咖啡角·校报茶话会", "轻松交流校园新鲜事、采风故事与配图灵感。", "聊聊这两天收集到的选题灵感和后续合作想法。"),
    }
    base["activities"] = [
        dict(activity, activity_id=f"d{day+1}-{activity['activity_id']}",
             name=f"第{day+1}日·{name}", description=topics[day],
             **clock.window(1440*day + start, 1440*day + end))
        for day in range(2)
        for activity in events
        for start, end, name, *topics in [windows[activity["activity_id"]]]
    ]
    return validate_config(base), validate_config({**base, "cognition": {"version": 1, "budget_days": 2}})


def routine_signature(config, actor, aid):
    """Observable rule timing, study and leisure destinations for matched sampling."""
    clock = clock_for(config)
    bed = actor["initial_location_id"]
    places = {p["location_id"] for p in config["locations"]}

    def choice(minute, available):
        return routine(clock, clock.duration(minute), config["seed"], aid, bed, bed,
                       available, None, None, None, None)

    return (choice(120, set()).until_sim_time_ms, choice(120, places).target, choice(780, places).target)


def storage_pair():
    # AgentProfile IDs are globally unique. Use ordered, reproducible pairs with
    # matching rule behavior. Ordering also determines the slot in shared rooms.
    a, b = pair()
    rng = random.Random("stage10a-48h-v2")
    maps = [{}, {}]
    for index, actor in enumerate(a["agents"]):
        def draw():
            return f"agent-{index:02x}{rng.getrandbits(120):030x}"

        left = draw()
        signature = routine_signature(a, actor, left)
        for _ in range(10000):
            right = draw()
            if routine_signature(b, actor, right) == signature:
                break
        else:
            raise ValueError("No matching rule schedule found")
        maps[0][actor["agent_id"]] = left
        maps[1][actor["agent_id"]] = right
    for cfg, ids in zip((a, b), maps):
        for agent in cfg["agents"]:
            agent["agent_id"] = ids[agent["agent_id"]]
            agent["relationships"] = {ids.get(k, k): v for k, v in agent["relationships"].items()}
        for activity in cfg["activities"]:
            if activity.get("host_agent_id"):
                activity["host_agent_id"] = ids[activity["host_agent_id"]]
    verify_pair(a, b)
    return a, b


def comparable(config):
    data = deepcopy(config)
    data.pop("cognition", None)
    mapping = {a["agent_id"]: a["name"] for a in data["agents"]}
    manifest = load_map_manifest(data["map_id"])
    positions = assign_initial_agent_positions(manifest, data["agents"])
    for agent in data["agents"]:
        aid = agent.pop("agent_id")
        agent["slot"] = positions[aid]
        agent["routine"] = routine_signature(config, agent, aid)
        agent["relationships"] = {mapping.get(k, k): v for k, v in agent["relationships"].items()}
    for activity in data["activities"]:
        if activity.get("host_agent_id"):
            activity["host_agent_id"] = mapping[activity["host_agent_id"]]
    return data


def verify_pair(a, b):
    if ("cognition" in a or b.get("cognition") != {"version": 1, "budget_days": 2}
            or comparable(a) != comparable(b)):
        raise ValueError("A/B conditions differ")


async def install(sessions):
    """All or nothing. Preserve edits instead of overwriting a non-matching template."""
    configs = storage_pair()
    result = {}
    async with sessions.begin() as session:
        for eid, title, config in zip(IDS, TITLES, configs):
            intent = creation_intent_hash(eid, title, config)
            created = await session.scalar(insert(Experiment).values(
                experiment_id=eid, name=title, config=config, creation_intent_hash=intent
            ).on_conflict_do_nothing(index_elements=[Experiment.experiment_id]).returning(Experiment.experiment_id))
            record = await session.get(Experiment, eid, with_for_update=True)
            if record.config != config or record.name != title or record.creation_intent_hash != intent:
                raise ValueError(f"Template {eid} already edited, no changes made")
            if created:
                session.add_all(AgentProfile(**_profile_values(eid, a)) for a in config["agents"])
                await session.flush()
            profiles = (await session.scalars(select(AgentProfile).where(AgentProfile.experiment_id == eid))).all()
            expected = {a["agent_id"]: _profile_values(eid, a) for a in config["agents"]}
            if len(profiles) != len(expected) or any(
                    any(getattr(p, k) != v for k, v in expected[p.agent_id].items()) for p in profiles):
                raise ValueError(f"Profile mismatch in {eid}")
            result[eid] = "created" if created else "unchanged"
    return result


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preview", "install"))
    if parser.parse_args().action == "preview":
        return dict(zip(IDS, pair()))
    resources = build_resources(Settings())
    try:
        return await install(resources.sessions)
    finally:
        await resources.close()


if __name__ == "__main__":
    print(json.dumps(asyncio.run(main()), ensure_ascii=False, indent=2))
