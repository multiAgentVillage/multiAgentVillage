"""A-owned composition exports; B connects these in the shared bootstrap."""
from app.application.command_processor import CommandProcessor
from app.application.simulation_facade import SimulationFacade
from app.infrastructure.postgres.repositories import (
    PostgresCommandInbox, PostgresReadService, PostgresUnitOfWork, RuntimeCommandCodec,
)


def build_processor(resources):
    return CommandProcessor(lambda: PostgresUnitOfWork(resources.sessions), RuntimeCommandCodec())


def build_facade(resources):
    return SimulationFacade(PostgresCommandInbox(resources.sessions), PostgresReadService(resources.sessions))


def build_experiment_service(resources):
    from app.infrastructure.postgres.experiments import build_experiment_service as build
    return build(resources.sessions)


def build_run_creation_service(resources):
    from app.infrastructure.postgres.runs import build_run_creation_service as build
    return build(resources.sessions)


def build_rule_context_reader(resources):
    from app.infrastructure.postgres.rule_context import PostgresRuleContextReader
    return PostgresRuleContextReader(resources.sessions)
