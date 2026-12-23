"""One-click launcher: enable DeepSeek on remote Docker stack, tunnel frontend to local browser, and auto-protect quota on Ctrl+C."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import select
import socketserver
import sys
import time
import webbrowser

import paramiko

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ENV_FILE = REPO_ROOT / ".env.deepseek.local"
REMOTE_DIR = "/home/ubuntu/campus-stage3-20261129"
LOCAL_PORT = 55173
REMOTE_FRONTEND_PORT = 55173


def load_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        values[key.strip()] = val.strip()
    return values


def require_config(env_file: Path, *, require_server_key: bool = True) -> dict[str, str]:
    file_vals = load_env_file(env_file)
    keys = ["REMOTE_HOST", "REMOTE_PORT", "REMOTE_USER", "REMOTE_PASS"]
    if require_server_key:
        keys.append("DEEPSEEK_API_KEY")
    cfg: dict[str, str] = {}
    for key in keys:
        val = os.environ.get(key) or file_vals.get(key, "")
        if not val:
            raise SystemExit(
                f"[ERROR] Missing {key}. Please populate {env_file} or set environment variable {key}."
            )
        cfg[key] = val
    if not require_server_key:
        cfg["DEEPSEEK_API_KEY"] = os.environ.get("DEEPSEEK_API_KEY") or file_vals.get("DEEPSEEK_API_KEY", "")
    cfg["DEEPSEEK_BASE_URL"] = (
        os.environ.get("DEEPSEEK_BASE_URL")
        or file_vals.get("DEEPSEEK_BASE_URL")
        or "https://api.deepseek.com/v1"
    )
    cfg["DEEPSEEK_MODEL"] = (
        os.environ.get("DEEPSEEK_MODEL")
        or file_vals.get("DEEPSEEK_MODEL")
        or "deepseek-chat"
    )
    cfg["REMOTE_DIR"] = os.environ.get("REMOTE_DIR") or file_vals.get("REMOTE_DIR") or REMOTE_DIR
    cfg["LOCAL_PORT"] = os.environ.get("LOCAL_PORT") or file_vals.get("LOCAL_PORT") or str(LOCAL_PORT)
    return cfg


def ssh_run(client: paramiko.SSHClient, cmd: str, *, timeout: int = 120) -> tuple[int, str, str]:
    _, stdout, stderr = client.exec_command(cmd, timeout=timeout)
    out = stdout.read().decode("utf-8", errors="replace")
    err = stderr.read().decode("utf-8", errors="replace")
    rc = stdout.channel.recv_exit_status()
    return rc, out, err


def update_remote_env(client: paramiko.SSHClient, remote_dir: str, updates: dict[str, str]) -> None:
    env_path = f"{remote_dir}/.env"
    sftp = client.open_sftp()
    try:
        with sftp.file(env_path, "r") as fp:
            lines = fp.read().decode("utf-8").splitlines()
        out_lines: list[str] = []
        seen: set[str] = set()
        for line in lines:
            if "=" in line and not line.strip().startswith("#"):
                key = line.split("=", 1)[0].strip()
                if key in updates:
                    out_lines.append(f"{key}={updates[key]}")
                    seen.add(key)
                    continue
            out_lines.append(line)
        for key, val in updates.items():
            if key not in seen:
                out_lines.append(f"{key}={val}")
        with sftp.file(env_path, "w") as fp:
            fp.write("\n".join(out_lines) + "\n")
    finally:
        sftp.close()


def pause_all_running_remote(client: paramiko.SSHClient) -> None:
    cmd = (
        "python3 -c \""
        "import json, urllib.request, uuid; "
        "runs = json.loads(urllib.request.urlopen('http://127.0.0.1:58000/runs', timeout=5).read())['items']; "
        "[urllib.request.urlopen(urllib.request.Request("
        "f'http://127.0.0.1:58000/runs/{r[\\\"run_id\\\"]}/commands', "
        "data=json.dumps({'request_id': f'auto-pause-{uuid.uuid4().hex}', 'type': 'PauseRun', 'schema_version': 1, 'payload': {}}).encode(), "
        "headers={'Content-Type': 'application/json'}, method='POST'), timeout=5) "
        "for r in runs if r.get('status') == 'RUNNING']"
        "\""
    )
    ssh_run(client, cmd, timeout=20)


class _ForwardHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        transport = self.server.ssh_transport  # type: ignore[attr-defined]
        try:
            chan = transport.open_channel(
                "direct-tcpip",
                ("127.0.0.1", REMOTE_FRONTEND_PORT),
                self.request.getpeername(),
            )
        except Exception:
            return
        if chan is None:
            return
        try:
            while True:
                ready, _, _ = select.select([self.request, chan], [], [], 30)
                if not ready:
                    continue
                if self.request in ready:
                    data = self.request.recv(16384)
                    if not data:
                        break
                    chan.sendall(data)
                if chan in ready:
                    data = chan.recv(16384)
                    if not data:
                        break
                    self.request.sendall(data)
        except OSError:
            pass
        finally:
            chan.close()
            self.request.close()


class _ThreadedTunnelServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    daemon_threads = True
    allow_reuse_address = True


def main() -> None:
    parser = argparse.ArgumentParser(description="Start remote DeepSeek stack and open local browser.")
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV_FILE, help="Local secrets env file")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open browser window")
    parser.add_argument("--byok-only", action="store_true", help="Open admin SSH tunnel for browser personal API keys without enabling server LLM_ENABLED")
    parser.add_argument("--keep-llm-on-exit", action="store_true", help="Do not disable LLM_ENABLED on Ctrl+C")
    parser.add_argument("--check-only", action="store_true", help="Validate config only without connecting")
    args = parser.parse_args()

    cfg = require_config(args.env_file, require_server_key=not args.byok_only)
    local_port = int(cfg["LOCAL_PORT"])
    remote_dir = cfg["REMOTE_DIR"]

    if args.check_only:
        mode = "byok-only" if args.byok_only else f"server-llm({cfg['DEEPSEEK_MODEL']})"
        print(
            f"[OK] Config validated: host={cfg['REMOTE_HOST']}:{cfg['REMOTE_PORT']} "
            f"user={cfg['REMOTE_USER']} mode={mode} local_port={local_port}"
        )
        return

    print(f"[1/4] Connecting to {cfg['REMOTE_USER']}@{cfg['REMOTE_HOST']}:{cfg['REMOTE_PORT']} ...")
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(
        cfg["REMOTE_HOST"],
        port=int(cfg["REMOTE_PORT"]),
        username=cfg["REMOTE_USER"],
        password=cfg["REMOTE_PASS"],
        timeout=20,
    )
    server: _ThreadedTunnelServer | None = None
    try:
        if args.byok_only:
            print("[2/4] BYOK-only mode: preserving remote LLM_ENABLED=false (personal keys entered in browser) ...")
            print("[3/4] Checking remote stack health and BYOK readiness ...")
            rc, out, err = ssh_run(
                client,
                "curl -sf http://127.0.0.1:58000/health/ready >/dev/null && "
                "curl -sf http://127.0.0.1:55173/healthz >/dev/null && "
                "curl -sf http://127.0.0.1:55173/api/model-presets",
                timeout=30,
            )
            if out:
                print(out.strip())
            if rc != 0:
                if err:
                    print(err.strip(), file=sys.stderr)
                raise SystemExit(f"[ERROR] Remote health check failed with exit code {rc}")
        else:
            print(f"[2/4] Enabling DeepSeek ({cfg['DEEPSEEK_MODEL']}) in remote {remote_dir}/.env ...")
            update_remote_env(
                client,
                remote_dir,
                {
                    "LLM_ENABLED": "true",
                    "LLM_PROVIDER": "openai_compatible",
                    "LLM_BASE_URL": cfg["DEEPSEEK_BASE_URL"],
                    "LLM_API_KEY": cfg["DEEPSEEK_API_KEY"],
                    "LLM_MODEL": cfg["DEEPSEEK_MODEL"],
                    "LLM_TIMEOUT_SECONDS": "20.0",
                    "LLM_MAX_RETRIES": "1",
                    "LLM_MAX_CONCURRENCY": "8",
                    "DECISION_JOB_LEASE_SECONDS": "60",
                },
            )

            print("[3/4] Starting remote 6-service Docker stack ...")
            rc, out, err = ssh_run(
                client,
                f"cd {remote_dir} && sudo -n docker compose up -d --no-build && "
                "for i in $(seq 1 20); do "
                "  curl -sf http://127.0.0.1:58000/health/ready >/dev/null && "
                "  curl -sf http://127.0.0.1:55173/healthz >/dev/null && break; "
                "  sleep 1; "
                "done && sudo -n docker compose ps",
                timeout=120,
            )
            if out:
                print(out.strip())
            if rc != 0:
                if err:
                    print(err.strip(), file=sys.stderr)
                raise SystemExit(f"[ERROR] Remote docker compose failed with exit code {rc}")

        transport = client.get_transport()
        assert transport is not None
        transport.set_keepalive(15)
        server = _ThreadedTunnelServer(("127.0.0.1", local_port), _ForwardHandler)
        server.ssh_transport = transport  # type: ignore[attr-defined]

        url = f"http://127.0.0.1:{local_port}"
        print(f"\n[4/4] Ready! Local browser URL: {url}")
        if args.byok_only:
            print("      - Secure context active via SSH loopback tunnel (server LLM stays OFF).")
            print("      - Open '新建实验' / '实验管理' -> switch to '个人额度' -> enter your own API Key.")
            print("      - Press Ctrl+C here when finished (will auto-pause any RUNNING runs).\n")
        else:
            print("      - Click '打开 v3 智能体混合预设' -> '保存实验' -> '创建运行' -> '校验配置' -> '启动运行'")
            print("      - Press Ctrl+C here when finished (will auto-pause RUNNING runs & turn off LLM_ENABLED).\n")
        if not args.no_browser:
            time.sleep(0.3)
            webbrowser.open(url)

        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[EXIT] Ctrl+C received; shutting down tunnel ...")
    finally:
        if server is not None:
            server.server_close()
        if args.byok_only:
            try:
                print("[SAFEGUARD] Pausing any RUNNING simulations (server LLM remains disabled) ...")
                pause_all_running_remote(client)
                print("[SAFEGUARD] Done.")
            except Exception as exc:
                print(f"[WARN] Could not pause running simulations cleanly: {exc}", file=sys.stderr)
        elif not args.keep_llm_on_exit:
            try:
                print("[SAFEGUARD] Pausing any RUNNING simulations and setting remote LLM_ENABLED=false ...")
                pause_all_running_remote(client)
                update_remote_env(client, remote_dir, {"LLM_ENABLED": "false"})
                ssh_run(client, f"cd {remote_dir} && sudo -n docker compose up -d --no-build", timeout=60)
                _, stats_out, _ = ssh_run(
                    client,
                    f"cd {remote_dir} && sudo -n docker compose exec -T postgres psql -U campus -d campus -c "
                    "\"SELECT run_id, status, model_requests_used, model_requests_reserved, max_model_requests "
                    "FROM runs ORDER BY created_at DESC LIMIT 5;\"",
                    timeout=30,
                )
                if stats_out:
                    print(stats_out.strip())
                print("[SAFEGUARD] Done. Remote LLM calling is safely disabled.")
            except Exception as exc:
                print(f"[WARN] Could not complete exit safeguard cleanly: {exc}", file=sys.stderr)
        client.close()


if __name__ == "__main__":
    main()
