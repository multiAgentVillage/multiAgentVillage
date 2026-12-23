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

IDS = ("stage10a-48h-a-v1", "stage10a-48h-b-v1")
TITLES = ("A · 清华园 48h · 单轮对照", "B · 清华园 48h · 多轮认知")
# Only the speakers start out knowing the two complementary observations.
HOOKS = {
    "shen-zhixing": ("我在虚构的庭院遮光研究里记录过，青枫院西窗装的是斜纹格栅，南窗装的是直纹格栅。",
                      "第一天上午讲座分享青枫院的材料记录，次日上午听听大家的解释。"),
    "lu-mingyuan": ("我的模拟测试里，斜纹格栅在傍晚会压低眩光，直纹格栅没有这一现象。我不知道哪处用了哪种。",
                     "第一天下午研讨时介绍格栅测试和局限，次日向参与者征求反例。"),
    "sun-ke": ("我最近在追踪校园建筑中的采光问题，资料零散，想找到讲者和原始出处。",
               "尽量参加大礼堂早场与学堂午后场，比较不同讲者的说法，再向校报记者解释哪些是推测。"),
    "li-mu": ("校报建筑专栏还差一篇有出处的采访，我通常会请王悦核对图片说明。",
              "第一天在咖啡角找王悦商量次日午餐碰面校稿，时间地点由双方商定。第二天想采访孙可。"),
    "wang-yue": ("我的速写和相片需要一位搭档核对标题，我对校报约稿有兴趣。",
                 "第一天下午到咖啡角和李沐谈配图。根据实际交流决定是否接下校稿和再次合作。"),
    "chen-yu": ("我在整理一张采光对照表，数据与访谈需要分开标注。",
                "上午在老馆研习间制表，也想找同学核对；下午去清华学堂讨论。"),
    "lin-xia": ("诗会有同学想听一段关于光影的文字，我还在收集不同人的观察。",
                "首日晚间荷塘诗会征集见闻，次日请大家区分亲历和转述。"),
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
        "tsinghua-lecture": (540, 630, "大礼堂·校园建筑与采光", "介绍青枫院的现场材料记录。", "交流现场记录的不同解释。"),
        "lotus-poetry-salon": (1140, 1215, "荷塘·光影诗会与写生", "交流光影见闻与写生。", "讨论亲历和转述如何影响创作。"),
        "xuetang-ai-seminar": (840, 915, "清华学堂·采光模拟研讨", "介绍遮光构件的模拟测试与局限。", "复核昨日讨论的假设，征求反例。"),
        "zijing-coffee-chat": (960, 1020, "紫荆咖啡角·校报茶话会", "自由交流校园观察与配图选题。", "核对采访来源并商量后续合作。"),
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
    rng = random.Random("stage10a-48h-v1")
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
