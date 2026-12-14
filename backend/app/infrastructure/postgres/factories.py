"""A-owned composition exports; B connects these in the shared bootstrap."""
from app.application.command_processor import CommandProcessor
from app.application.simulation_facade import SimulationFacade
from app.infrastructure.postgres.repositories import (
    PostgresCommandInbox, PostgresReadService, PostgresUnitOfWork, RuntimeCommandCodec,
)


def build_processor(resources):
    return CommandProcessor(
        lambda: PostgresUnitOfWork(resources.sessions),
        RuntimeCommandCodec(),
        snapshot_interval=resources.settings.snapshot_event_interval,
    )


def build_facade(resources):
    return SimulationFacade(
        PostgresCommandInbox(resources.sessions),
        PostgresReadService(resources.sessions),
        replay=build_replay_service(resources),
    )


def build_replay_service(resources):
    from app.application.replay_service import ReplayService
    from app.infrastructure.postgres.replay import PostgresReplayStore
    return ReplayService.from_source(PostgresReplayStore(resources.sessions))


def build_archive_service(resources):
    from app.infrastructure.postgres.archive import build_run_archive_service
    return build_run_archive_service(resources.sessions)


def build_experiment_service(resources):
    from app.infrastructure.postgres.experiments import build_experiment_service as build
    return build(resources.sessions)


def build_run_creation_service(resources):
    from app.infrastructure.postgres.runs import build_run_creation_service as build
    return build(resources.sessions)


def build_rule_context_reader(resources):
    from app.infrastructure.postgres.rule_context import PostgresRuleContextReader
    return PostgresRuleContextReader(resources.sessions)
