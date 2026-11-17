"""Cognition entry point: stream consumption, rule jobs and sim-time wake."""
import asyncio

from app.bootstrap import build_cognition_loops
from app.workers.base import run_process


async def main() -> None:
    # The loops factory receives the live Resources instance, so the B-owned
    # rule services and A's contract adapters are wired after readiness checks.
    await run_process("cognition", build_cognition_loops)


if __name__ == "__main__":
    asyncio.run(main())
