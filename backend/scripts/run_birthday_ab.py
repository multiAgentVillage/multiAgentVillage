"""Operator CLI to launch, monitor, gracefully stop, and export Birthday A/B control runs via live API."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time
import urllib.error
import urllib.request
from uuid import uuid4

TEMPLATE_IDS = {
    "a": "stage10a-birthday-a-v2",
    "b": "stage10a-birthday-b-v2",
}
PARTY_LOCATIONS = {"canteen-coffee-lounge", "canteen-coffee-bar"}


def api_json(base_url: str, method: str, path: str, body: dict | None = None) -> dict:
    url = base_url.rstrip("/") + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{method} {path} -> HTTP {exc.code}: {detail}") from exc


def ensure_no_running(base_url: str) -> None:
    runs = api_json(base_url, "GET", "/runs").get("items", [])
    active = [r["run_id"] for r in runs if r.get("status") == "RUNNING"]
    if active:
        raise RuntimeError(f"Aborting: active RUNNING runs detected: {active}")


def submit_command(base_url: str, run_id: str, command_type: str, payload: dict | None = None) -> dict:
    return api_json(base_url, "POST", f"/runs/{run_id}/commands", {
        "request_id": f"req-{uuid4().hex[:12]}",
        "type": command_type,
        "schema_version": 1,
        "payload": payload or {},
    })


def wait_for_status(base_url: str, run_id: str, expected: tuple[str, ...], *, timeout_seconds: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout_seconds
    while True:
        state = api_json(base_url, "GET", f"/runs/{run_id}/state")
        if state.get("status") in expected:
            return state
        if time.monotonic() >= deadline:
            raise RuntimeError(f"Timed out waiting for {run_id} status in {expected}, got {state.get('status')}")
        time.sleep(0.5)


def run_one(
    *,
    base_url: str,
    group: str,
    target_campus_time: str,
    poll_seconds: float,
    out_dir: Path | None,
    export_cmd_prefix: list[str] | None,
) -> str:
    ensure_no_running(base_url)
    exp_id = TEMPLATE_IDS[group]
    run_id = f"bday-{group}-{uuid4().hex[:12]}"
    print(f"[{group.upper()}] Creating run {run_id} from template {exp_id}...", flush=True)
    api_json(base_url, "POST", "/runs", {"experiment_id": exp_id, "run_id": run_id})
    submit_command(base_url, run_id, "ValidateConfig")
    wait_for_status(base_url, run_id, ("READY", "RUNNING", "FAILED"))
    submit_command(base_url, run_id, "StartRun")
    wait_for_status(base_url, run_id, ("RUNNING", "FINISHED", "FAILED"))
    print(f"[{group.upper()}] Started {run_id}. Polling until campus_time >= {target_campus_time}...", flush=True)

    try:
        while True:
            state = api_json(base_url, "GET", f"/runs/{run_id}/state")
            campus_time = state.get("campus_time") or ""
            status = state.get("status")
            budget = state.get("budget") or {}
            used = budget.get("used", 0)
            reserved = budget.get("reserved", 0)
            limit = budget.get("max", 0)
            at_coffee = [
                a["name"] for a in state.get("agents", [])
                if a.get("location_id") in PARTY_LOCATIONS
            ]
            print(
                f"[{group.upper()}] {campus_time} | status={status} | seq={state.get('last_seq')} "
                f"| budget={used}+{reserved}/{limit} | coffee_corner({len(at_coffee)})={','.join(at_coffee)}",
                flush=True,
            )
            if status in ("FINISHED", "FAILED"):
                break
            if campus_time and campus_time >= target_campus_time:
                print(f"[{group.upper()}] Target {target_campus_time} reached; stopping {run_id}...", flush=True)
                submit_command(base_url, run_id, "StopRun")
                for _ in range(45):
                    time.sleep(1.0)
                    final = api_json(base_url, "GET", f"/runs/{run_id}/state")
                    if final.get("status") in ("FINISHED", "FAILED") and (final.get("budget") or {}).get("reserved", 0) == 0:
                        print(f"[{group.upper()}] Stopped cleanly at {final.get('campus_time')} seq={final.get('last_seq')}.", flush=True)
                        break
                break
            time.sleep(poll_seconds)
    except KeyboardInterrupt:
        print(f"\n[{group.upper()}] Interrupted! Pausing {run_id}...", flush=True)
        submit_command(base_url, run_id, "PauseRun")
        raise

    if out_dir is not None:
        target = out_dir / f"{group}-{run_id}"
        target.mkdir(parents=True, exist_ok=True)
        prefix = export_cmd_prefix or [sys.executable]
        exports = [
            ("birthday-metrics.json", ["-m", "app.stage10a_birthday", "analyze", run_id]),
            ("summary.json", ["-m", "app.stage10a_report", run_id]),
            ("diagnostics.json", ["-m", "app.diagnostics", "report", run_id]),
            ("evidence.json", ["-m", "app.stage10a_report", run_id, "--evidence"]),
        ]
        for filename, mod_args in exports:
            out_path = target / filename
            print(f"[{group.upper()}] Exporting {out_path}...", flush=True)
            proc = subprocess.run([*prefix, *mod_args], check=True, capture_output=True, text=True)
            out_path.write_text(proc.stdout, encoding="utf-8")
    return run_id


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--group", choices=("a", "b", "both"), default="both",
                        help="Run A (single-turn), B (multi-turn), or both sequentially")
    parser.add_argument("--api-url", default="http://127.0.0.1:8000",
                        help="API base URL (inside api container: http://127.0.0.1:8000; on host: http://127.0.0.1:58000)")
    parser.add_argument("--target-campus-time", default="2026-09-08T21:30",
                        help="Campus timestamp YYYY-MM-DDTHH:mm at which to gracefully stop each run")
    parser.add_argument("--poll-seconds", type=float, default=15.0)
    parser.add_argument("--out-dir", type=Path, default=None,
                        help="Optional directory to export birthday-metrics/summary/diagnostics/evidence JSONs")
    args = parser.parse_args()

    groups = ("a", "b") if args.group == "both" else (args.group,)
    results = {}
    for g in groups:
        results[g] = run_one(
            base_url=args.api_url,
            group=g,
            target_campus_time=args.target_campus_time,
            poll_seconds=args.poll_seconds,
            out_dir=args.out_dir,
            export_cmd_prefix=None,
        )
    print(json.dumps({"completed_runs": results}, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
