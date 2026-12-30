"""Provision the two browser accounts locally. This script never prints passwords."""
import argparse
from getpass import getpass
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.web_password import hash_password


def configure(path: Path, origin: str, admin: str, teacher: str) -> None:
    if admin == teacher or not all(12 <= len(p) <= 256 for p in (admin, teacher)):
        raise ValueError("请为两个账号分别设置不同的 12 至 256 位密码。")
    if not origin.isascii() or any(c.isspace() for c in origin) or any(c in origin for c in "#$'\""):
        raise ValueError("请使用完整的工作台源地址，例如 http://127.0.0.1:5173")
    source = path if path.exists() else ROOT / ".env.example"
    lines = source.read_text(encoding="utf-8-sig").splitlines()
    updates = {
        "WEB_AUTH_ENABLED": "true", "WEB_AUTH_ORIGIN": origin,
        "WEB_ADMIN_HASH": hash_password(admin), "WEB_TEACHER_HASH": hash_password(teacher),
    }
    keep = [line for line in lines if line.partition("=")[0].strip().removeprefix("export ") not in updates]
    keep.extend(f"{k}={v}" for k, v in updates.items())
    with tempfile.NamedTemporaryFile("w", dir=path.parent, prefix=".env.", delete=False, encoding="utf8") as f:
        f.write("\n".join(keep) + "\n")
    os.replace(f.name, path)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--origin", required=True, help="Exact HTTPS or loopback origin, without a path")
    args = cli.parse_args()
    passwords = []
    for account in ("admin", "teacher"):
        value = getpass(f"{account} 新密码（至少 12 位）: ")
        if not value or value != getpass("再次输入: "):
            sys.exit("两次输入不同，配置未修改。")
        passwords.append(value)
    try:
        configure(ROOT / ".env", args.origin, *passwords)
    except ValueError as exc:
        sys.exit(str(exc))
    print("已更新根目录 .env。重新创建 API 容器后生效，原网页登录会话将失效。")
