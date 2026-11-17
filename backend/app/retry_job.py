"""Maintenance command: python -m app.retry_job --job-id JOB_ID

Contract section 6: only a failed job whose epoch is still valid, whose run is
not terminal, that has no unfinished sibling and no submitted proposal may be
reset to pending with zeroed attempts. Completed/expired jobs and jobs that
already produced a proposal are refused; receipts and old events are never
cleared. This retries technical execution failures only; domain rejections use
the observer's restricted re-evaluation instead.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys

from sqlalchemy.ext.asyncio import create_async_engine

from app.config import Settings
from app.infrastructure.postgres.rule_jobs import PostgresDecisionJobStore


async def run(job_id: str) -> int:
    settings = Settings()
    engine = create_async_engine(settings.sqlalchemy_url, pool_pre_ping=True)
    sessions = None
    try:
        from sqlalchemy.ext.asyncio import async_sessionmaker
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        outcome = await PostgresDecisionJobStore(sessions).reset_failed(job_id)
        print(json.dumps({
            "job_id": job_id, "allowed": outcome.allowed, "reason": outcome.reason,
        }, ensure_ascii=False, indent=2))
        return 0 if outcome.allowed else 1
    finally:
        await engine.dispose()


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # JSON output must stay UTF-8 in pipes
    parser = argparse.ArgumentParser(prog="app.retry_job", description="重置失败的规则决策任务")
    parser.add_argument("--job-id", required=True, help="decision_jobs.job_id")
    args = parser.parse_args()
    try:
        sys.exit(asyncio.run(run(args.job_id)))
    except Exception as error:  # database unavailable and similar technical failures
        print(json.dumps({"job_id": args.job_id, "allowed": False, "reason": f"维护命令执行失败：{error}"}, ensure_ascii=False))
        sys.exit(2)


if __name__ == "__main__":
    main()
