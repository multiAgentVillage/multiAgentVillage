"""ASGI entry point and the display consumer group, one API process for W1."""
import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.experiments.api import router as experiments_router
from app.api.health import router
from app.maps.api import router as maps_router
from app.simulation.api import router as runs_router
from app.realtime.workbench_api import router as workbench_router
from app.bootstrap import (
    build_experiment_service, build_facade, build_queries, build_run_creation_service,
)
from app.platform.runtime import build_resources
from app.config import Settings


def create_app(settings: Settings | None = None, *, start_consumers: bool = True) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        resources = build_resources(settings)
        app.state.resources = resources
        app.state.experiments = build_experiment_service(resources)
        app.state.run_creation = build_run_creation_service(resources)
        app.state.facade = build_facade(resources)
        app.state.queries = build_queries(resources)
        from app.realtime.realtime import ConnectionManager
        app.state.connections = ConnectionManager()
        stop = asyncio.Event()
        consumer_task = None
        if start_consumers:
            from app.platform.consumers import run_display
            consumer_task = asyncio.create_task(run_display(resources, app.state.connections, stop))
        try:
            yield
        finally:
            stop.set()
            if consumer_task:
                try:
                    await asyncio.wait_for(consumer_task, timeout=10)
                except TimeoutError:
                    consumer_task.cancel()
                    await asyncio.gather(consumer_task, return_exceptions=True)
            await resources.close()

    app = FastAPI(
        title="Campus Emergence API", version="0.4.0",
        description="Campus experiments, simulation controls, and authoritative events.",
        lifespan=lifespan,
    )
    app.include_router(router)
    app.include_router(maps_router)
    app.include_router(experiments_router)
    app.include_router(runs_router)
    app.include_router(workbench_router)

    from app.replay.replay_service import ReplayAgentNotFound
    from app.experiments.configuration import ConfigurationError, ExperimentNotFound
    from app.maps.maps import MapNotFoundError
    from app.kernel.errors import RequestConflict
    from app.simulation.errors import RunNotFound, RunRunningDeleteForbidden
    from app.realtime.workbench_store import ResourceNotFound

    @app.exception_handler(RequestConflict)
    async def conflict(request, exc):
        return JSONResponse(status_code=409, content={"detail": "同一请求标识已对应不同内容，请使用新的请求标识"})

    @app.exception_handler(RunRunningDeleteForbidden)
    async def delete_running_forbidden(request, exc):
        detail = str(exc) or "运行中的仿真禁止删除，请先暂停或停止后再删除"
        return JSONResponse(status_code=409, content={"detail": detail})

    @app.exception_handler(RunNotFound)
    @app.exception_handler(ResourceNotFound)
    @app.exception_handler(ReplayAgentNotFound)
    @app.exception_handler(ExperimentNotFound)
    @app.exception_handler(MapNotFoundError)
    async def missing(request, exc):
        return JSONResponse(status_code=404, content={"detail": "请求的实验、运行、命令、角色或地图不存在"})

    @app.exception_handler(ConfigurationError)
    async def invalid_configuration(request, exc):
        return JSONResponse(status_code=422, content={"detail": exc.detail})

    @app.exception_handler(SQLAlchemyError)
    async def database_unavailable(request, exc):
        logging.getLogger(__name__).warning("database operation failed", exc_info=True)
        return JSONResponse(status_code=503, content={"detail": "数据库暂时不可用，请保留原请求后重试"})
    return app


app = create_app()
