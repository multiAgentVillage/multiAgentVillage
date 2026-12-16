"""Composition root: concrete infrastructure is assembled behind application ports."""
from app.platform.runtime import Resources


def build_facade(resources: Resources):
    from app.simulation.facade import SimulationFacade
    from app.simulation.repositories import PostgresCommandInbox, PostgresReadService
    return SimulationFacade(
        PostgresCommandInbox(resources.sessions),
        PostgresReadService(resources.sessions),
    )


def build_queries(resources: Resources):
    from app.cognition.decision_reads import DecisionReadService
    from app.realtime.workbench_store import PostgresWorkbenchQueries
    sessions = resources.sessions
    return PostgresWorkbenchQueries(
        sessions,
        DecisionReadService(sessions),
        redis=resources.redis,
        event_stream=resources.settings.event_stream,
    )


def build_processor(resources: Resources):
    from app.simulation.command_processor import CommandProcessor
    from app.simulation.repositories import PostgresUnitOfWork, RuntimeCommandCodec
    return CommandProcessor(lambda: PostgresUnitOfWork(resources.sessions), RuntimeCommandCodec())


def build_replay_service(resources: Resources):
    from app.replay.replay_service import ReplayService
    from app.replay.replay_store import PostgresReplayStore
    from app.simulation.snapshots_store import PostgresSnapshotStore
    return ReplayService.from_source(PostgresReplayStore(
        resources.sessions,
        snapshot_store_factory=lambda s: PostgresSnapshotStore(s),
    ))


def build_archive_service(resources: Resources):
    from app.simulation.archive_store import build_run_archive_service
    return build_run_archive_service(resources.sessions)


def build_experiment_service(resources: Resources):
    from app.experiments.store import build_experiment_service as build
    return build(resources.sessions)


def build_run_creation_service(resources: Resources):
    from app.simulation.runs_store import build_run_creation_service as build
    return build(resources.sessions)
