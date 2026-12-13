"""Stage 4 (5B) 25-agent steady-state soak test & DoD report runner.

Supports both `hybrid` (real DeepSeek / OpenAI-compatible LLM) and `rule` modes,
continuously polling `/runs/{id}/state` and `/runs/{id}/metrics`, injecting broadcast
and targeted notices mid-run, auto-pausing on Ctrl+C, and asserting Stage 4 DoD criteria.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sys
import time
import urllib.error
import urllib.request
from uuid import uuid4


def _http_json(
    base_url: str,
    method: str,
    path: str,
    payload: dict | None = None,
    *,
    timeout: float = 15.0,
) -> tuple[int, dict, float]:
    url = f"{base_url.rstrip('/')}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    started = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            elapsed_ms = (time.monotonic() - started) * 1000.0
            body = json.loads(resp.read().decode("utf-8"))
            return resp.status, body, elapsed_ms
    except urllib.error.HTTPError as exc:
        elapsed_ms = (time.monotonic() - started) * 1000.0
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw)
        except Exception:
            body = {"detail": raw}
        return exc.code, body, elapsed_ms


def _submit_cmd(base_url: str, run_id: str, kind: str, payload: dict | None = None) -> dict:
    status, body, _ = _http_json(
        base_url,
        "POST",
        f"/runs/{run_id}/commands",
        {
            "request_id": f"soak-{uuid4().hex}",
            "type": kind,
            "schema_version": 1,
            "payload": payload or {},
        },
    )
    if status not in (200, 202):
        raise RuntimeError(f"Command {kind} failed HTTP {status}: {body}")
    return body


def _wait_for_status(base_url: str, run_id: str, expected: str, timeout_s: float = 20.0) -> dict:
    deadline = time.monotonic() + timeout_s
    last = {}
    while time.monotonic() < deadline:
        code, last, _ = _http_json(base_url, "GET", f"/runs/{run_id}/state")
        if code == 200 and last.get("status") == expected:
            return last
        time.sleep(0.4)
    raise RuntimeError(f"Timed out waiting for run {run_id} status={expected}; last={last.get('status')}")


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return round(ordered[idx], 1)


BROADCAST_LOOKBACK_EVENTS = 100


def count_unprovoked_broadcast_bg_model_decisions(
    window_events: list[dict],
    *,
    broadcast_sent_seq: int,
    bg_agent_ids: set[str],
) -> tuple[int, set[str]]:
    """Count background model decisions after broadcast not preceded by a MessageDelivered to that agent."""
    earliest_talk_seq: dict[str, int] = {}
    for ev in window_events:
        if ev.get("type") != "MessageDelivered":
            continue
        target_id = ev.get("payload", {}).get("to_agent_id")
        if target_id in bg_agent_ids:
            ev_seq = int(ev.get("seq", 0))
            if target_id not in earliest_talk_seq or ev_seq < earliest_talk_seq[target_id]:
                earliest_talk_seq[target_id] = ev_seq

    excluded_bg_agents: set[str] = set()
    unprovoked = 0
    for ev in window_events:
        ev_seq = int(ev.get("seq", 0))
        if ev_seq <= broadcast_sent_seq or ev.get("type") != "DecisionRecorded":
            continue
        payload = ev.get("payload", {})
        agent_id = payload.get("agent_id")
        if payload.get("source") != "model" or agent_id not in bg_agent_ids:
            continue
        talk_seq = earliest_talk_seq.get(agent_id)
        if talk_seq is not None and talk_seq < ev_seq:
            excluded_bg_agents.add(agent_id)
            continue
        unprovoked += 1
    return unprovoked, excluded_bg_agents


def _fetch_all_events(base_url: str, run_id: str, after_seq: int = 0) -> list[dict]:
    events: list[dict] = []
    cursor = after_seq
    while True:
        code, page, _ = _http_json(base_url, "GET", f"/runs/{run_id}/events?after_seq={cursor}&limit=200")
        if code != 200:
            raise RuntimeError(f"GET /events failed HTTP {code}: {page}")
        batch = page.get("items") or []
        events.extend(batch)
        next_seq = int(page.get("next_seq", cursor))
        if not page.get("has_more") or next_seq <= cursor:
            break
        cursor = next_seq
    return events


def run_soak(args: argparse.Namespace) -> int:
    base_url = args.base_url.rstrip("/")
    print(f"[SOAK] Checking readiness at {base_url}/health/ready ...")
    code, ready, _ = _http_json(base_url, "GET", "/health/ready")
    if code != 200:
        raise SystemExit(f"[ERROR] Service not ready (HTTP {code}): {ready}")

    print(f"[SOAK] Loading preset={args.preset} (mode={args.mode}, max_model_requests={args.max_model_requests}) ...")
    code, tpl, _ = _http_json(base_url, "GET", f"/templates/campus-v3?preset={args.preset}")
    if code != 200:
        raise SystemExit(f"[ERROR] Failed to load template HTTP {code}: {tpl}")

    cfg = tpl["config"]
    cfg["simulation_mode"] = args.mode
    if args.max_model_requests is not None:
        cfg["budget"]["max_model_requests"] = args.max_model_requests

    tag = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    exp_id = f"soak-{args.mode}-{tag}-{uuid4().hex[:6]}"
    run_id = f"run-soak-{args.mode}-{tag}-{uuid4().hex[:6]}"
    exp_name = f"Stage4 Soak ({args.preset}/{args.mode}) {tag}"

    code, exp_body, _ = _http_json(
        base_url, "POST", "/experiments",
        {"experiment_id": exp_id, "name": exp_name, "config": cfg},
    )
    if code not in (200, 201):
        raise SystemExit(f"[ERROR] Create experiment failed HTTP {code}: {exp_body}")

    code, run_body, _ = _http_json(
        base_url, "POST", "/runs",
        {"run_id": run_id, "experiment_id": exp_id},
    )
    if code not in (200, 201):
        raise SystemExit(f"[ERROR] Create run failed HTTP {code}: {run_body}")

    saved_cfg = exp_body["config"]
    bg_agents = [a["agent_id"] for a in saved_cfg["agents"] if a.get("tier") == "background"]
    bg_set = set(bg_agents)
    target_bg = bg_agents[0] if bg_agents else None

    _submit_cmd(base_url, run_id, "ValidateConfig")
    deadline = time.monotonic() + 20.0
    cur_status = "DRAFT"
    while time.monotonic() < deadline:
        code, st, _ = _http_json(base_url, "GET", f"/runs/{run_id}/state")
        if code == 200:
            cur_status = str(st.get("status", ""))
            if cur_status in ("READY", "PAUSED", "RUNNING"):
                break
        time.sleep(0.3)
    if cur_status == "READY":
        _submit_cmd(base_url, run_id, "StartRun")
    elif cur_status == "PAUSED":
        _submit_cmd(base_url, run_id, "ResumeRun")
    elif cur_status != "RUNNING":
        raise RuntimeError(f"Unexpected status after ValidateConfig for {run_id}: {cur_status}")
    _wait_for_status(base_url, run_id, "RUNNING")

    print(f"[SOAK] Run {run_id} RUNNING (agents={len(cfg['agents'])}, duration={args.duration_seconds}s) ...")

    wall_start = time.monotonic()
    samples: list[dict] = []
    state_latencies_ms: list[float] = []
    metrics_latencies_ms: list[float] = []
    peak_moving = 0
    peak_conversations = 0
    peak_outbox = 0
    peak_pending = 0
    peak_lag = 0
    broadcast_sent_seq: int | None = None
    targeted_sent_seq: int | None = None
    broadcast_checked = False
    targeted_checked = False
    broadcast_bg_llm_calls = 0
    targeted_bg_escalated = False
    interrupted = False

    try:
        while True:
            elapsed_wall = time.monotonic() - wall_start
            s_code, state, s_ms = _http_json(base_url, "GET", f"/runs/{run_id}/state")
            m_code, metrics, m_ms = _http_json(base_url, "GET", f"/runs/{run_id}/metrics")
            if s_code != 200 or m_code != 200:
                raise RuntimeError(f"Poll failure state={s_code} metrics={m_code}")
            state_latencies_ms.append(s_ms)
            metrics_latencies_ms.append(m_ms)

            streams = metrics.get("streams") or []
            cur_pending = max((int(g.get("pending") or 0) for g in streams), default=0)
            cur_lag = max((int(g.get("lag") or 0) for g in streams), default=0)
            peak_moving = max(peak_moving, int(metrics.get("moving_agents") or 0))
            peak_conversations = max(peak_conversations, int(metrics.get("active_conversations") or 0))
            peak_outbox = max(peak_outbox, int(metrics.get("outbox_unpublished") or 0))
            peak_pending = max(peak_pending, cur_pending)
            peak_lag = max(peak_lag, cur_lag)

            sample = {
                "wall_s": round(elapsed_wall, 1),
                "sim_time_ms": state["sim_time_ms"],
                "last_seq": state["last_seq"],
                "state_ms": round(s_ms, 1),
                "metrics_ms": round(m_ms, 1),
                "moving": metrics["moving_agents"],
                "convs": metrics["active_conversations"],
                "budget": metrics["budget"],
                "model_calls": {
                    "succeeded": metrics["model_calls"]["succeeded"],
                    "failed": metrics["model_calls"]["failed"],
                    "timed_out": metrics["model_calls"]["timed_out"],
                    "invalid_output": metrics["model_calls"]["invalid_output"],
                    "avg_ms": metrics["model_calls"]["avg_latency_ms"],
                    "p95_ms": metrics["model_calls"]["p95_latency_ms"],
                },
                "decisions": {
                    "model": metrics["decisions"]["model_decisions"],
                    "rule": metrics["decisions"]["rule_decisions"],
                    "fallbacks": metrics["decisions"]["rule_fallbacks"],
                    "running": metrics["decisions"]["running_jobs"],
                    "failed": metrics["decisions"]["failed_jobs"],
                },
                "outbox": metrics["outbox_unpublished"],
                "streams": streams,
            }
            samples.append(sample)
            stream_summary = " ".join(f"{g['name']}:{g['pending']}/{g.get('lag', 0)}" for g in streams) or "none"
            print(
                f"[t={elapsed_wall:6.1f}s] sim={state['sim_time_ms']/1000:6.1f}s seq={state['last_seq']:4d} "
                f"move={metrics['moving_agents']:2d} conv={metrics['active_conversations']} "
                f"budget={metrics['budget']['used']}/{metrics['budget']['max']}(r={metrics['budget']['reserved']}) "
                f"dec(m/r/fb)={metrics['decisions']['model_decisions']}/{metrics['decisions']['rule_decisions']}/{metrics['decisions']['rule_fallbacks']} "
                f"outbox={metrics['outbox_unpublished']} streams=[{stream_summary}] state={s_ms:.0f}ms",
                flush=True,
            )

            # Mid-run broadcast & targeted notice injection checks
            if not args.skip_notices:
                if broadcast_sent_seq is None and elapsed_wall >= min(45.0, args.duration_seconds * 0.2):
                    broadcast_sent_seq = int(state["last_seq"])
                    _submit_cmd(base_url, run_id, "PublishNotice", {
                        "content": "校园全体广播：今日图书馆延长开放至 22:00，欢迎自习与交流。",
                        "recipient_agent_ids": [],
                    })
                    print(f"[SOAK] Sent broadcast notice at seq>={broadcast_sent_seq}", flush=True)
                elif (
                    broadcast_sent_seq is not None
                    and not broadcast_checked
                    and elapsed_wall >= min(75.0, args.duration_seconds * 0.45)
                ):
                    window_events = _fetch_all_events(
                        base_url,
                        run_id,
                        after_seq=max(0, broadcast_sent_seq - BROADCAST_LOOKBACK_EVENTS),
                    )
                    broadcast_bg_llm_calls, talked_bg_agents = count_unprovoked_broadcast_bg_model_decisions(
                        window_events,
                        broadcast_sent_seq=broadcast_sent_seq,
                        bg_agent_ids=bg_set,
                    )
                    broadcast_checked = True
                    print(
                        f"[SOAK] Broadcast check: unprovoked background model decisions after broadcast = {broadcast_bg_llm_calls} "
                        f"(excluded {len(talked_bg_agents)} TALK-addressed bg agents)",
                        flush=True,
                    )

                if (
                    args.mode == "hybrid"
                    and target_bg is not None
                    and targeted_sent_seq is None
                    and broadcast_checked
                    and elapsed_wall >= min(95.0, args.duration_seconds * 0.55)
                ):
                    targeted_sent_seq = int(state["last_seq"])
                    _submit_cmd(base_url, run_id, "PublishNotice", {
                        "content": "定向通知：请协助确认研讨室圆桌的投影设备是否开启。",
                        "recipient_agent_ids": [target_bg],
                    })
                    print(f"[SOAK] Sent targeted notice to background agent {target_bg} at seq>={targeted_sent_seq}", flush=True)

            if elapsed_wall >= args.duration_seconds:
                break
            time.sleep(min(args.sample_interval, max(0.5, args.duration_seconds - elapsed_wall)))
    except KeyboardInterrupt:
        interrupted = True
        print("\n[SOAK] Interrupted by user; pausing/stopping run safely ...", flush=True)

    # Stop (or Pause if requested) to settle all queues cleanly
    final_cmd = "PauseRun" if args.pause_at_end else "StopRun"
    expected_final = "PAUSED" if args.pause_at_end else "FINISHED"
    _submit_cmd(base_url, run_id, final_cmd)
    _wait_for_status(base_url, run_id, expected_final, timeout_s=30.0)

    # Wait up to 35s for outbox, reserved budget, and Redis streams pending/lag to drain to 0
    settle_deadline = time.monotonic() + 35.0
    final_metrics = {}
    while time.monotonic() < settle_deadline:
        _, final_metrics, _ = _http_json(base_url, "GET", f"/runs/{run_id}/metrics")
        streams = final_metrics.get("streams") or []
        drained_streams = all(int(g.get("pending") or 0) == 0 and int(g.get("lag") or 0) == 0 for g in streams)
        if (
            int(final_metrics.get("outbox_unpublished") or 0) == 0
            and int(final_metrics["budget"]["reserved"]) == 0
            and drained_streams
        ):
            break
        time.sleep(1.0)

    _, final_state, _ = _http_json(base_url, "GET", f"/runs/{run_id}/state")
    all_events = _fetch_all_events(base_url, run_id, after_seq=0)

    # Evaluate targeted notice escalation if sent
    if targeted_sent_seq is not None and target_bg is not None:
        after_targeted = [ev for ev in all_events if ev["seq"] > targeted_sent_seq]
        targeted_bg_escalated = any(
            ev["type"] == "DecisionRecorded"
            and ev["payload"].get("agent_id") == target_bg
            and ev["payload"].get("source") == "model"
            for ev in after_targeted
        )
        targeted_checked = True

    msg_events = [ev for ev in all_events if ev["type"] == "MessageDelivered"]
    unique_conversations = {
        ev["payload"].get("conversation_id")
        for ev in msg_events
        if isinstance(ev["payload"].get("conversation_id"), str)
    }
    move_events = [
        ev for ev in all_events
        if ev["type"] == "ActionStarted" and ev["payload"].get("type") == "MOVE"
    ]
    arrived_events = [ev for ev in all_events if ev["type"] == "AgentArrived"]

    state_p95 = _percentile(state_latencies_ms, 95)
    state_p50 = _percentile(state_latencies_ms, 50)
    final_streams = final_metrics.get("streams") or []
    final_pending = max((int(g.get("pending") or 0) for g in final_streams), default=0)
    final_lag = max((int(g.get("lag") or 0) for g in final_streams), default=0)

    checks = {
        "not_interrupted": not interrupted,
        "agent_count_25": final_metrics.get("agent_count") == 25,
        "sim_time_progressed": final_state["sim_time_ms"] >= int(args.duration_seconds * 1000 * 0.75),
        "outbox_drained": int(final_metrics.get("outbox_unpublished") or 0) == 0,
        "redis_pending_zero": final_pending == 0,
        "redis_lag_zero": final_lag == 0,
        "budget_reserved_zero": int(final_metrics["budget"]["reserved"]) == 0,
        "budget_within_max": int(final_metrics["budget"]["used"]) <= int(final_metrics["budget"]["max"]),
        "state_p95_under_250ms": (state_p95 is not None and state_p95 < 250.0),
        "movements_active": len(move_events) >= 20 and len(arrived_events) >= 15,
    }
    if args.mode == "hybrid":
        checks["multi_conversations"] = len(unique_conversations) >= 3 and len(msg_events) >= 6
        if broadcast_checked:
            checks["broadcast_no_bg_avalanche"] = broadcast_bg_llm_calls == 0
        if targeted_checked and final_metrics["budget"]["used"] < final_metrics["budget"]["max"]:
            checks["targeted_bg_escalated"] = targeted_bg_escalated
    else:
        checks["rule_mode_zero_llm"] = int(final_metrics["budget"]["used"]) == 0

    passed = all(checks.values())
    report = {
        "passed": passed,
        "run_id": run_id,
        "experiment_id": exp_id,
        "mode": args.mode,
        "preset": args.preset,
        "duration_target_s": args.duration_seconds,
        "wall_elapsed_s": round(time.monotonic() - wall_start, 1),
        "final_sim_time_ms": final_state["sim_time_ms"],
        "total_events": len(all_events),
        "move_started_count": len(move_events),
        "agent_arrived_count": len(arrived_events),
        "message_delivered_count": len(msg_events),
        "unique_conversations": len(unique_conversations),
        "peak_moving_agents": peak_moving,
        "peak_active_conversations": peak_conversations,
        "peak_outbox_unpublished": peak_outbox,
        "peak_redis_pending": peak_pending,
        "peak_redis_lag": peak_lag,
        "state_latency_ms": {"p50": state_p50, "p95": state_p95, "max": round(max(state_latencies_ms), 1)},
        "metrics_latency_ms": {
            "p50": _percentile(metrics_latencies_ms, 50),
            "p95": _percentile(metrics_latencies_ms, 95),
        },
        "broadcast_bg_llm_calls": broadcast_bg_llm_calls,
        "targeted_bg_agent": target_bg,
        "targeted_bg_escalated": targeted_bg_escalated,
        "final_metrics": final_metrics,
        "checks": checks,
        "samples": samples,
    }

    if args.report_path:
        out_path = Path(args.report_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[SOAK] Report written to {out_path}")

    print("\n=== STAGE 4 SOAK TEST SUMMARY ===")
    print(json.dumps({k: v for k, v in report.items() if k != "samples"}, ensure_ascii=False, indent=2))
    return 0 if passed else 1


def main() -> None:
    parser = argparse.ArgumentParser(description="Stage 4 25-agent steady-state soak test runner.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="API base URL")
    parser.add_argument("--preset", default="town25", choices=("demo8", "demo8_hybrid", "town25"))
    parser.add_argument("--mode", default="hybrid", choices=("hybrid", "rule"))
    parser.add_argument("--duration-seconds", type=float, default=660.0, help="Continuous run duration in seconds")
    parser.add_argument("--max-model-requests", type=int, default=1100, help="Budget cap for the run")
    parser.add_argument("--sample-interval", type=float, default=10.0, help="Polling interval in seconds")
    parser.add_argument("--skip-notices", action="store_true", help="Skip mid-run broadcast/targeted notice checks")
    parser.add_argument("--pause-at-end", action="store_true", help="Pause instead of Stop at the end")
    parser.add_argument("--report-path", default="", help="Optional JSON report output path")
    args = parser.parse_args()
    sys.exit(run_soak(args))


if __name__ == "__main__":
    main()
