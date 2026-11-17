"""Maintenance CLI surface: python -m app.retry_job --job-id JOB_ID.

The refusal conditions themselves are covered by real-PostgreSQL tests in
test_rule_persistence.py; here we only pin the CLI contract.
"""
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).parents[1]


def test_retry_job_cli_requires_job_id():
    result = subprocess.run(
        [sys.executable, "-m", "app.retry_job"], cwd=BACKEND,
        capture_output=True, text=True,
    )
    assert result.returncode == 2
    assert "job-id" in result.stderr


def test_retry_job_module_exports_entry_point():
    import app.retry_job
    assert callable(app.retry_job.main)
    assert callable(app.retry_job.run)


async def test_retry_outcome_shape_matches_contract():
    from app.ports.jobs import RetryOutcome
    outcome = RetryOutcome(allowed=False, reason="任务epoch已过期", job_id="job-1")
    assert outcome.allowed is False
    assert outcome.reason == "任务epoch已过期"
