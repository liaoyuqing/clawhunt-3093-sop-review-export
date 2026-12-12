"""FastAPI 应用装配。

`create_app(settings)` 全部依赖注入，测试可以直接构造一个只跑 SQLite + 本地存储的实例。
"""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.exports import router as exports_router
from app.config import Settings, load_settings
from app.db import build_engine, build_session_factory
from app.errors import DomainError
from app.export.limiter import build_limiter
from app.export.queue import build_queue
from app.export.service import ExportService
from app.export.storage import build_storage
from app.models import Base

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    engine = build_engine(settings)
    if settings.database_url.startswith("sqlite"):
        # 生产（PostgreSQL）由 Alembic 迁移建表，SQLite 只用于开发/测试
        Base.metadata.create_all(engine)
    session_factory = build_session_factory(engine)

    storage = build_storage(settings)
    holder: dict[str, ExportService] = {}

    class _Runner:
        def __call__(self, export_id: str) -> None:
            holder["service"].run(export_id)

    queue = build_queue(settings, _Runner())
    limiter = build_limiter(settings)
    service = ExportService(
        settings=settings,
        session_factory=session_factory,
        storage=storage,
        queue=queue,
        limiter=limiter,
    )
    holder["service"] = service

    app = FastAPI(
        title="SOP 复盘数据包导出",
        version="1.0.0",
        description="S6-SOPR-007：异步导出 SOP 复盘数据包（xlsx / csv zip）。",
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.storage = storage
    app.state.queue = queue
    app.state.limiter = limiter
    app.state.export_service = service

    @app.exception_handler(DomainError)
    async def _domain_error_handler(_request: Request, exc: DomainError) -> JSONResponse:
        headers = {}
        retry_after = exc.details.get("retry_after_seconds") if exc.details else None
        if exc.status_code == 429 and retry_after:
            headers["Retry-After"] = str(retry_after)
        return JSONResponse(status_code=exc.status_code, content=exc.to_payload(), headers=headers)

    @app.get("/healthz", tags=["运维"])
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(exports_router)
    return app


# uvicorn app.main:app
app = create_app()
