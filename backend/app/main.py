from __future__ import annotations

from contextlib import asynccontextmanager
import logging
from pathlib import Path
from typing import AsyncIterator
import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.cron import router as cron_router
from app.api.qa_admin import router as qa_admin_router
from app.api.respondent import router as respondent_router
from app.core.config import settings
from app.core.errors import ErrorCode, InterviewAppError
from app.services.repository import repository

logger = logging.getLogger("areavoice.interview.main")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    settings.validate_preview_isolation()
    settings.validate_production_safety()
    repository.ensure_default_campaigns()
    yield


def create_app() -> FastAPI:
    application = FastAPI(
        title=settings.PROJECT_NAME,
        version=settings.VERSION,
        lifespan=lifespan,
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins_list(),
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Correlation-Id"],
    )

    @application.middleware("http")
    async def correlation_id_middleware(request: Request, call_next):
        corr_id = (request.headers.get("X-Correlation-Id") or "").strip() or f"req-{uuid.uuid4().hex[:12]}"
        request.state.correlation_id = corr_id
        response = await call_next(request)
        response.headers["X-Correlation-Id"] = corr_id
        return response

    @application.exception_handler(InterviewAppError)
    async def handle_interview_app_error(request: Request, exc: InterviewAppError) -> JSONResponse:
        corr_id = getattr(request.state, "correlation_id", f"req-{uuid.uuid4().hex[:12]}")
        return JSONResponse(
            status_code=exc.status_code,
            content=exc.to_payload(correlation_id=corr_id),
            headers={"X-Correlation-Id": corr_id},
        )

    @application.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        corr_id = getattr(request.state, "correlation_id", f"req-{uuid.uuid4().hex[:12]}")
        err = InterviewAppError(
            error_code=ErrorCode.VALIDATION_ERROR,
            user_message="入力内容の形式を確認してください。",
            status_code=422,
            retryable=False,
            safe_diagnostic={"field_count": len(exc.errors())},
        )
        return JSONResponse(
            status_code=422,
            content=err.to_payload(correlation_id=corr_id),
            headers={"X-Correlation-Id": corr_id},
        )

    @application.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        corr_id = getattr(request.state, "correlation_id", f"req-{uuid.uuid4().hex[:12]}")
        logger.exception("Unhandled error corr_id=%s type=%s", corr_id, type(exc).__name__)
        return JSONResponse(
            status_code=500,
            content={
                "error_code": ErrorCode.PROVIDER_UNAVAILABLE.value,
                "user_message": "一時的な通信エラーが発生しました。少し時間をおいて再試行してください（入力済みの内容は保護されます）。",
                "retryable": True,
                "answer_preserved": True,
                "correlation_id": corr_id,
                "safe_diagnostic": {"exception_type": type(exc).__name__},
            },
            headers={"X-Correlation-Id": corr_id},
        )

    @application.get("/health")
    @application.get(f"{settings.API_V2_PREFIX}/health")
    def health_check():
        return {
            "status": "ok",
            "service": settings.PROJECT_NAME,
            "version": settings.VERSION,
            "db_backend": repository.backend_mode,
        }

    application.include_router(respondent_router, prefix=settings.API_V2_PREFIX)
    application.include_router(qa_admin_router, prefix=settings.API_V2_PREFIX)
    application.include_router(cron_router, prefix=settings.API_V2_PREFIX)

    dist_dir = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    index_html = dist_dir / "index.html"
    if index_html.is_file():
        assets_dir = dist_dir / "assets"
        if assets_dir.is_dir():
            application.mount("/assets", StaticFiles(directory=str(assets_dir)), name="frontend-assets")

        @application.get("/", include_in_schema=False)
        @application.get("/qa", include_in_schema=False)
        def serve_spa_index() -> FileResponse:
            return FileResponse(str(index_html))

    return application


app = create_app()
