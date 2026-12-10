from __future__ import annotations

import hmac
import os
from typing import Optional

from fastapi import Header

from app.core.config import settings
from app.core.errors import ErrorCode, InterviewAppError
from app.services.interview_orchestrator import InterviewOrchestrator, orchestrator


def get_orchestrator() -> InterviewOrchestrator:
    return orchestrator


def require_qa_admin(
    x_qa_admin_token: Optional[str] = Header(default=None, alias="X-QA-Admin-Token"),
) -> None:
    expected = (settings.QA_ADMIN_TOKEN or "").strip()
    env_lower = (settings.ENVIRONMENT or "development").strip().lower()

    if not expected:
        if env_lower in ("development", "dev", "local", "test") and not os.getenv("VERCEL"):
            return
        raise InterviewAppError(
            ErrorCode.UNAUTHORIZED_QA_ACCESS,
            "クラウド環境では QA_ADMIN_TOKEN の設定が必須です。",
            status_code=403,
        )

    provided = (x_qa_admin_token or "").strip()
    if not provided or not hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8")):
        raise InterviewAppError(
            ErrorCode.UNAUTHORIZED_QA_ACCESS,
            "QA管理トークンが無効です。",
            status_code=401,
        )
