"""Read-only operator export for Stage 10A. No prompts, raw model responses or credentials."""
import argparse
import asyncio
from collections import Counter
import json
from math import ceil

from sqlalchemy import select, text

from app.bootstrap import build_resources
from app.config import Settings
from app.diagnostics import report as diagnostics
from app.domain.campus_clock import clock_for
from app.infrastructure.postgres.models import (
    CognitiveEntry, DecisionJob, EventRecord, Memory, ModelCall, Run,
)
from app.stage10a_pair import IDS, storage_pair


def distribution(samples):
    values = sorted(x for x in samples if x is not None)
    return {f"p{p}": values[ceil(len(values)*p/100)-1] if values else None for p in (50, 95)}


async def report(session, rid, *, evidence=False):
    run = await session.get(Run, rid)
    if not run:
        raise ValueError("Run not found")
    cfg = run.config_snapshot
    clock = clock_for(cfg)
    if not clock or cfg.get("model_access"):
        raise ValueError("Requires a server-model campus clock run")
    names = {a["agent_id"]: a["name"] for a in cfg["agents"]}
    beds = {a["agent_id"]: a["initial_location_id"] for a in cfg["agents"]}
    windows = {a["activity_id"]: a for a in cfg["activities"]}
    day_ms = clock.duration(1440)
    agents = {}

    def person(aid, ms):
        day = 1 + ms * clock.time_multiplier // 86400000
        return agents.setdefault(str(day), {}).setdefault(aid, dict(name=names[aid], counts=Counter(),
            meals={}, sleep=[], planning_cycles=[], interruptions=[], repeated_moves=0))

    for aid in names:
        for d in range(max(1, ceil(run.sim_time_ms/day_ms))):
            person(aid, d*day_ms)

    events, speeches, actions, versions, memories, calls = [], [], [], [], [], []
    joins = {k: {} for k in windows}
    last_move = {}
    ends = {}
    fields = ("agent_id", "action", "action_id", "type", "activity_kind", "activity_id", "activity_role",
              "activity_transition", "location_id", "target", "from_agent_id", "to_agent_id", "conversation_id",
              "turn", "content", "message", "summary", "reason", "experience", "public_speech",
              "recipient_agent_ids", "perceived_agent_ids", "source", "memory_refs", "started_at_ms",
              "ends_at_ms", "description", "to_location_id", "from_location_id", "activity_description",
              "schedule_delta", "plan_version", "wake_reasons", "continue_current", "routine_step",
              "conversation_ended", "end_reason", "partner_agent_id", "location_note")
    stream = await session.stream_scalars(select(EventRecord).where(
        EventRecord.run_id == rid, EventRecord.seq <= run.last_seq).order_by(EventRecord.seq)
        .execution_options(yield_per=300))
    async for event in stream:
        p, ms, kind = event.payload, event.sim_time_ms, event.type
        aid = p.get("agent_id")
        if evidence:
            events.append(dict(seq=event.seq, id=event.event_id, cause=event.causation_id, ms=ms, type=kind,
                               data={k: p[k] for k in fields if k in p}))
        if speech := p.get("public_speech"):
            speeches.append(dict(seq=event.seq, ms=ms, **speech))
        if kind == "MessageDelivered":
            person(p["from_agent_id"], ms)["counts"]["spoken"] += 1
            person(p["to_agent_id"], ms)["counts"]["received"] += 1
        if aid not in names:
            continue
        who = person(aid, ms)
        if kind == "DecisionRecorded":
            who["counts"][p["source"]+"_decisions"] += 1
            if p["action"] == "MOVE":
                if last_move.get(aid) == p.get("target"):
                    who["repeated_moves"] += 1
                last_move[aid] = p.get("target")
            else:
                last_move.pop(aid, None)
        if kind == "ActionStarted":
            actions.append((aid, ms, p, event.seq))
            if p.get("type") == "JOIN_ACTIVITY" and p.get("activity_id") in joins:
                joins[p["activity_id"]].setdefault(aid, ms)
        if kind in ("ActionCompleted", "ActionInterrupted", "AgentArrived"):
            ends[aid, p.get("action_id")] = (kind, ms)
            if kind == "ActionInterrupted":
                who["interruptions"].append(event.seq)

    # An in-progress action is right-censored, not inferred complete from its planned deadline.
    for aid, ms, p, seq in actions:
        who = person(aid, ms)
        end, stop = ends.get((aid, p["action_id"]), ("open", run.sim_time_ms))
        activity, loc = p.get("activity_kind"), p.get("location_id")
        if activity == "sleep":
            who["sleep"].append(dict(seq=seq, start=clock.format(ms), end=clock.format(stop),
                at_bed=loc == beds[aid], result=end))
        if end != "ActionCompleted" or activity not in ("wash", "meal"):
            continue
        if activity == "wash":
            who["counts"]["wash_completed"] += 1
        else:
            time = clock.now(ms).strftime("%H:%M")
            key = next((k for k, (lo, hi) in (cfg.get("meal_hours") or {}).items()
                        if lo <= time < hi), "outside")
            meal = who["meals"].setdefault(key, dict(counter=[], table=[], other=[]))
            place = {"canteen-counter":"counter", "canteen-dining-tables":"table"}.get(loc, "other")
            meal[place].append(seq)

    tasks = {}
    q = select(DecisionJob.job_id, DecisionJob.agent_id, DecisionJob.status, DecisionJob.attempts,
               DecisionJob.input_context["campus_calls"], DecisionJob.input_context["wake_reasons"],
               DecisionJob.input_context["source_event_type"], DecisionJob.input_context["context"]["sim_time_ms"],
               DecisionJob.created_at, DecisionJob.completed_at, DecisionJob.source_event_id,
               DecisionJob.result["proposal_command_id"].astext).where(DecisionJob.run_id == rid)
    jobs = []
    for jid, aid, status, attempts, meta, reasons, trigger, ms, start, stop, source, command in await session.execute(q):
        tasks[jid] = (aid, meta or {}, ms)
        jobs.append(dict(job=jid, agent=aid, status=status, attempts=attempts, trigger=trigger,
                         source_event=source, command=command, wake=reasons, ms=ms,
                         queue_to_finish_ms=round((stop-start).total_seconds()*1000)
                         if stop else None))
    for call in await session.scalars(select(ModelCall).where(ModelCall.run_id == rid)
                                      .order_by(ModelCall.started_at, ModelCall.call_id)):
        aid, meta, ms = tasks[call.job_id]
        info = meta.get(call.call_id, {})
        ms = info.get("sim_ms", ms)
        phase = ("compact" if info.get("compact") else "plan" if info.get("plan") else
                 "speech" if "host-speech" in (call.prompt_version or "") else "decision")
        if ms is not None:
            who = person(aid, ms)
            who["counts"][phase+"_calls"] += 1
            if phase == "plan":
                who["planning_cycles"].append(dict(cycle=info.get("cycle"), at=clock.format(ms),
                    items=info.get("items"), ok=call.request_status == "succeeded" and not call.error_code))
        calls.append(dict(id=call.call_id, job=call.job_id, agent=aid, ms=ms, phase=phase,
                          model=call.model_name, version=call.model_version, prompt_version=call.prompt_version,
                          status=call.request_status, error=call.error_code, attempt=call.attempt,
                          latency_ms=call.latency_ms, input=call.input_tokens, output=call.output_tokens))
    for entry in await session.scalars(select(CognitiveEntry).where(
            CognitiveEntry.run_id == rid, CognitiveEntry.kind.notin_(("turn", "compact", "rating")))
            .order_by(CognitiveEntry.seq, CognitiveEntry.item_id)):
        who = person(entry.agent_id, entry.sim_time_ms)
        who["counts"][entry.kind+"_"+entry.data.get("status", "recorded")] += 1
        if evidence:
            versions.append(dict(agent=entry.agent_id, item=entry.item_id, seq=entry.seq, event=entry.event_id,
                kind=entry.kind, ms=entry.sim_time_ms, due=entry.due_ms,
                **{k:v for k,v in entry.data.items() if k in ("text","status","peer","place","at_ms","refs","ref")}))
    if evidence:
        for mid, aid, source, ms, body, topics, importance in await session.execute(select(
                Memory.memory_id, Memory.agent_id, Memory.source_event_id, Memory.sim_time_ms,
                Memory.content, Memory.topics, Memory.importance).where(Memory.run_id == rid)
                .order_by(Memory.sim_time_ms, Memory.memory_id)):
            memories.append(dict(id=mid, agent=aid, event=source, ms=ms, text=body, topics=topics,
                                 final_importance=importance))
    for people in agents.values():
        for who in people.values():
            for meal in who["meals"].values():
                meal["counter_then_table"] = any(c < t for c in meal["counter"] for t in meal["table"])
    activities = {key: dict(name=w["name"], scheduled=clock.format(w["starts_at_ms"]),
        host=w.get("host_agent_id"), first_join_offset_minutes={
            aid: clock.minutes(t-w["starts_at_ms"]) for aid,t in joins[key].items()},
        speech_seqs=[s["seq"] for s in speeches if s["activity_id"] == key]) for key,w in windows.items()}
    accounting = dict(used=run.model_requests_used, reserved=run.model_requests_reserved,
        limit=run.max_model_requests, calls=len(calls), known_input=sum(c["input"] or 0 for c in calls),
        known_output=sum(c["output"] or 0 for c in calls),
        unknown_usage=sum(c["input"] is None or c["output"] is None for c in calls),
        phases=Counter(c["phase"] for c in calls), request_status=Counter(c["status"] for c in calls),
        latency_ms={phase:distribution(c["latency_ms"] for c in calls if c["phase"] == phase)
                    for phase in sorted({c["phase"] for c in calls})})
    group = IDS.index(run.experiment_id) if run.experiment_id in IDS else None
    result = dict(schema=1, run_id=rid, experiment_id=run.experiment_id, status=run.status,
        matches_template=cfg == storage_pair()[group] if group is not None else None,
        sim_time_ms=run.sim_time_ms, campus_time=clock.format(run.sim_time_ms), seq=run.last_seq,
        target_ms=clock.duration(2880), cognition=cfg.get("cognition"), accounting=accounting,
        days=agents, activities=activities, diagnostics=await diagnostics(session, rid))
    if evidence:
        result.update(config=cfg, events=events, memories=memories, revisions=versions, jobs=jobs, calls=calls)
    return result


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id")
    parser.add_argument("--evidence", action="store_true", help="include private simulation evidence for local analysis")
    args = parser.parse_args()
    resources = build_resources(Settings())
    try:
        async with resources.sessions() as s:
            await s.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            data = await report(s, args.run_id, evidence=args.evidence)
        print(json.dumps(data, ensure_ascii=False, indent=None if args.evidence else 2))
    finally:
        await resources.close()


if __name__ == "__main__":
    asyncio.run(main())
