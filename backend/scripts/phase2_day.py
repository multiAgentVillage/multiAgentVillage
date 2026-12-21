"""Dedicated, opt-in Phase 2 experiment runner. Never invoked by regression tests."""
import argparse
import asyncio
import os
from pathlib import Path

from app.bootstrap import build_resources
from app.cognition.host_speech import SYSTEM, parse_speech
from app.config import Settings
from app.domain.campus_clock import clock_for
from app.domain.configuration import default_v3_config, validate_config
from app.infrastructure.providers.model import OpenAICompatibleProviderAdapter
from app.ports.model_gateway import InvalidModelOutput, ModelUnavailable
from scripts.phase1_day import run

BATCH = ("control", "competition-1", "competition-2")
SPECIAL = "knowledge"
ROOT = Path(__file__).resolve().parents[2] / "data" / "phase2"


class Campaign:
    """One fixed Run per slot. A durable exclusive claim precedes each network attempt."""

    def __init__(self, slot, root=ROOT):
        if slot not in (*BATCH, SPECIAL):
            raise ValueError("unknown experiment slot")
        self.slot = slot
        self.run_id = "phase2-test-" + slot
        self.directory = root / ("special" if slot == SPECIAL else "days")
        self.limit = 200 if slot == SPECIAL else 2000
        self.seconds = 120 if slot == SPECIAL else 1440
        self.index = 0
        self.last_http = 0
        self.backlog = 0
        self.resume = False

    def spent(self):
        return len(list(self.directory.glob(f"{self.run_id}-[0-9][0-9][0-9][0-9]")))

    def config(self):
        config = default_v3_config("tsinghua17_hybrid")
        clock = clock_for(config)
        if self.slot == "control":
            config["activities"][-1].update(clock.window(960, 1020))
        if self.slot == SPECIAL:
            # The protocol fixtures and the scene share this ledger.
            config["budget"]["max_model_requests"] = self.limit - self.spent()
            locations = {
                "shen-zhixing": "auditorium-stage", "chen-yu": "auditorium-hearth",
                "li-mu": "auditorium-seats", "lin-xia": "dorm-301-beds",
                "gu-ze": "auditorium-hearth", "wang-yue": "auditorium-seats", "zhao-hang": "dorm-301-beds",
            }
            config["agents"] = [dict(a, initial_location_id=locations[a["agent_id"]], relationships={})
                                for a in config["agents"] if a["agent_id"] in locations]
            config["agents"][0]["initial_memories"].append(
                "准备讲解实验代号青梧47、松影26、北窗计划，逐段介绍。")
            config["activities"] = [dict(config["activities"][0], **clock.window(365, 455))]
        return validate_config(config)

    def halt(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        (self.directory / "HALTED").touch()

    def unsafe(self, metrics, gateway):
        burst = gateway.http_requests - self.last_http
        self.last_http = gateway.http_requests
        self.backlog = self.backlog + 1 if metrics.decisions.pending_jobs >= 15 else 0
        return (gateway.blocked or burst > 300 or self.backlog >= 2 or metrics.decisions.failed_jobs
                or metrics.budget.used + metrics.budget.reserved > self.limit
                or (metrics.model_calls.total >= 30 and not metrics.model_calls.succeeded))

    def claim(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        while self.index < self.limit and not (self.directory / "HALTED").exists():
            self.index += 1
            try:
                with (self.directory / f"{self.run_id}-{self.index:04d}").open("xb") as marker:
                    marker.write(self.run_id.encode())
                    marker.flush()
                    os.fsync(marker.fileno())
                return
            except FileExistsError:
                continue
        raise ModelUnavailable("batch budget exhausted or halted", retryable=False, error_code="request_guard")

    def gateway(self, settings):
        campaign = self

        class GuardedAdapter(OpenAICompatibleProviderAdapter):
            consecutive_invalid = 0

            async def generate(self, request):
                if request.system_prompt != SYSTEM:
                    return await super().generate(request)
                response = None
                try:
                    response = await super().generate(request)
                    parse_speech(response.text)
                except InvalidModelOutput:
                    self.consecutive_invalid += 1
                    if self.consecutive_invalid >= 2:
                        self.blocked = True
                        campaign.halt()
                    if response is None:
                        raise
                    # Let DecisionService audit the original response and token counts.
                else:
                    self.consecutive_invalid = 0
                return response

            async def _post(self, body):
                try:
                    campaign.claim()
                    return await super()._post(body)
                except (ModelUnavailable, OSError) as error:
                    if isinstance(error, OSError) or not error.retryable:
                        self.blocked = True
                    raise
                finally:
                    if self.blocked:
                        campaign.halt()

        return GuardedAdapter(base_url=settings.llm_base_url, model=settings.llm_model,
                              api_key=settings.llm_api_key.get_secret_value(), max_http_requests=self.limit - self.spent())

    async def report(self, sessions):
        from scripts.phase2_report import export
        await export(sessions, self.run_id, self.directory / (self.run_id + ".html"))


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("slot", choices=(*BATCH, SPECIAL))
    parser.add_argument("--authorized", choices=["days", "special"], required=True)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    campaign = Campaign(args.slot)
    campaign.resume = args.resume
    if campaign.spent() >= campaign.limit or (args.resume and args.slot != "control"):
        raise SystemExit("exhausted ledger or invalid resume slot")
    if campaign.directory.name != args.authorized or (campaign.directory / "HALTED").exists():
        raise SystemExit("wrong authorization scope or halted batch")
    settings = Settings(_env_file=None, llm_enabled=True, embedding_enabled=False, llm_max_retries=1,
                        decision_job_lease_seconds=60, llm_timeout_seconds=20,
                        llm_base_url="https://api.deepseek.com", llm_model="deepseek-flash",
                        event_stream="phase2:test:events")
    if settings.sqlalchemy_url.database != "campus_test_" + args.slot.replace("-", "") or not settings.llm_api_key.get_secret_value():
        raise SystemExit("requires isolated test services and authorized backend credentials")
    resources = build_resources(settings)
    try:
        await run(resources, True, campaign=campaign)
    except BaseException:
        campaign.halt()
        raise
    finally:
        await resources.close()


if __name__ == "__main__":
    asyncio.run(main())
