"""FastAPI application entry point."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from redis.asyncio import Redis
from sqlalchemy import select

from .api import BUILTIN_TEMPLATES, router
from .config import Settings
from .db import create_database
from .models import PromptTemplate, ReviewJob, new_id
from .pipeline.worker import (
    CookieVault,
    JobWorker,
    ProgressStore,
    recover_interrupted_jobs,
)
from .render_client import RenderClient
from .storage import create_storage

logger = logging.getLogger("backend")
FRONTEND_DIST = Path(__file__).resolve().parents[1] / "frontend" / "dist"


def create_app(settings: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = settings or Settings.from_env()
        current = app.state.settings
        app.state.engine, app.state.sessions = create_database(
            current.database_url
        )
        app.state.storage = create_storage(current)
        app.state.render_client = RenderClient(current)
        app.state.cookies = CookieVault(current.cookie_ttl_s)
        redis_client = None
        try:
            redis_client = Redis.from_url(
                current.redis_url,
                socket_connect_timeout=1,
                socket_timeout=1,
                decode_responses=True,
            )
            await redis_client.ping()
        except Exception:
            if redis_client is not None:
                await redis_client.aclose()
            redis_client = None
        app.state.redis = redis_client
        app.state.progress = ProgressStore(redis_client)
        with app.state.sessions() as session:
            for name, content in BUILTIN_TEMPLATES.items():
                existing = session.scalar(
                    select(PromptTemplate).where(PromptTemplate.name == name)
                )
                if existing is None:
                    session.add(
                        PromptTemplate(
                            id=new_id(),
                            name=name,
                            content=content,
                            is_builtin=True,
                        )
                    )
            session.commit()
        interrupted = recover_interrupted_jobs(app.state.sessions)
        if interrupted:
            logger.warning(
                "Marked %s interrupted review jobs as failed", interrupted
            )
        app.state.queue = asyncio.Queue()
        app.state.worker = JobWorker(
            app.state.queue,
            app.state.sessions,
            current,
            app.state.storage,
            app.state.cookies,
            app.state.progress,
        )
        app.state.worker_task = asyncio.create_task(app.state.worker.run())
        with app.state.sessions() as session:
            queued = session.scalars(
                select(ReviewJob.id).where(ReviewJob.status == "queued")
            ).all()
        for job_id in queued:
            app.state.queue.put_nowait(job_id)
        try:
            yield
        finally:
            app.state.worker_task.cancel()
            try:
                await app.state.worker_task
            except asyncio.CancelledError:
                pass
            if app.state.redis is not None:
                await app.state.redis.aclose()
            app.state.engine.dispose()

    app = FastAPI(
        lifespan=lifespan,
        title="课件审核主服务",
        docs_url=None,
        redoc_url=None,
    )
    app.include_router(router)

    if (FRONTEND_DIST / "assets").is_dir():
        app.mount(
            "/assets",
            StaticFiles(directory=FRONTEND_DIST / "assets"),
            name="frontend-assets",
        )

    @app.get("/", include_in_schema=False)
    @app.get("/{spa_path:path}", include_in_schema=False)
    async def frontend(spa_path: str = "") -> FileResponse:
        if spa_path.split("/", 1)[0] in {"api", "assets"}:
            raise HTTPException(status_code=404, detail="资源不存在")
        index = FRONTEND_DIST / "index.html"
        if not index.is_file():
            raise HTTPException(status_code=503, detail="前端尚未构建")
        return FileResponse(index, media_type="text/html")

    @app.exception_handler(RequestValidationError)
    async def validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse({"detail": "请求参数无效"}, status_code=422)

    @app.exception_handler(Exception)
    async def unexpected_error(
        request: Request, exc: Exception
    ) -> JSONResponse:
        logger.error("Unhandled request error")
        return JSONResponse({"detail": "服务内部错误"}, status_code=500)

    return app


app = create_app()
