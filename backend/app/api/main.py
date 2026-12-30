"""ASGI entry point and the display consumer group, one API process for W1."""
import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.api.experiments import router as experiments_router
from app.api.health import router
from app.api.model_session import Vault, router as personal_router
from app.api.maps import router as maps_router
from app.api.workbench import router as workbench_router
from app.api.web_auth import WebAuth, authorize, router as auth_router
from app.bootstrap import build_resources
from app.config import Settings


def create_app(settings: Settings | None = None, *, start_consumers: bool = True) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        resources = build_resources(settings)
        app.state.resources = resources
        vault = app.state.vault = Vault(settings)
        cleaner = asyncio.create_task(vault.cleanup(resources))
        from app.infrastructure.realtime import ConnectionManager
        app.state.connections = ConnectionManager()
        stop = asyncio.Event()
        consumer_task = None
        if start_consumers:
            from app.workers.consumers import run_display
            consumer_task = asyncio.create_task(run_display(resources, app.state.connections, stop))
        try:
            yield
        finally:
            stop.set()
            app.state.web_auth.active.clear()
            cleaner.cancel()
            await asyncio.gather(cleaner, return_exceptions=True)
            await vault.client.aclose()
            vault.sessions.clear()
            vault.bindings.clear()
            if consumer_task:
                try:
                    await asyncio.wait_for(consumer_task, timeout=10)
                except TimeoutError:
                    consumer_task.cancel()
                    await asyncio.gather(consumer_task, return_exceptions=True)
            await resources.close()

    app = FastAPI(
        title="Campus Emergence API", version="0.4.1",
        description="Campus experiments, simulation controls, and authoritative events.",
        lifespan=lifespan, dependencies=[Depends(authorize)],
    )
    app.state.web_auth = WebAuth(settings)
    app.include_router(auth_router)
    app.include_router(router)
    app.include_router(personal_router)
    app.include_router(maps_router)
    app.include_router(experiments_router)
    app.include_router(workbench_router)

    from app.application.replay_service import ReplayAgentNotFound
    from app.application.runs import RequestLimitExceeded
    from app.domain.configuration import ConfigurationError
    from app.domain.maps import MapNotFoundError
    from app.infrastructure.postgres.experiments import ExperimentNotFound
    from app.infrastructure.postgres.repositories import (
        RequestConflict, RunNotFound, RunRunningDeleteForbidden,
    )
    from app.infrastructure.postgres.workbench import ResourceNotFound

    @app.exception_handler(RequestConflict)
    async def conflict(request, exc):
        return JSONResponse(status_code=409, content={"detail": "同一请求标识已对应不同内容，请使用新的请求标识"})

    @app.exception_handler(RequestLimitExceeded)
    async def restricted_budget(request, exc):
        return JSONResponse(status_code=403, content={"detail": str(exc)})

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

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        # Keep field locations for the editor, never reflect untrusted request bodies.
        return JSONResponse(status_code=422, content={"detail": [
            {k: e[k] for k in ("loc", "msg", "type")} for e in exc.errors()
        ]})

    @app.exception_handler(ConfigurationError)
    async def invalid_configuration(request, exc):
        return JSONResponse(status_code=422, content={"detail": exc.detail})

    @app.exception_handler(SQLAlchemyError)
    async def database_unavailable(request, exc):
        logging.getLogger(__name__).warning("database operation failed", exc_info=True)
        return JSONResponse(status_code=503, content={"detail": "数据库暂时不可用，请保留原请求后重试"})
    return app


app = create_app()
