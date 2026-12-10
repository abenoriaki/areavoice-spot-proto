"""Vercel Cron から呼ばれる定期処理（12/9）.

10分ごと：
1. スプレッドシートへの書き出し（完了＝COMPLETED、最後の操作から24時間たった途中＝INCOMPLETE）
2. 完了したセッションだけを本体（エリアボイス）の Intake API へ送る（未完了は送らない）
"""

from __future__ import annotations

import hmac
import os
from typing import Any, Dict, Optional

from fastapi import APIRouter, Header

from app.core.config import settings
from app.core.errors import ErrorCode, InterviewAppError
from app.services.interview_orchestrator import orchestrator
from app.services.sheets_export_service import sheets_export_service

router = APIRouter(prefix="/cron", tags=["cron"])


def _require_cron_secret(authorization: Optional[str]) -> None:
    expected = (settings.CRON_SECRET or "").strip()
    if not expected:
        if settings.is_production_like() or os.getenv("VERCEL"):
            raise InterviewAppError(ErrorCode.UNAUTHORIZED_QA_ACCESS, "CRON_SECRET が未設定です。", status_code=403)
        return
    provided = (authorization or "").strip()
    if provided.lower().startswith("bearer "):
        provided = provided[7:].strip()
    if not provided or not hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8")):
        raise InterviewAppError(ErrorCode.UNAUTHORIZED_QA_ACCESS, "定期処理の認証に失敗しました。", status_code=401)


@router.get("/run")
async def run_scheduled_jobs(authorization: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    _require_cron_secret(authorization)
    sheets = await sheets_export_service.run_pending(limit=20)

    repo = orchestrator.repo
    targets = list(dict.fromkeys(repo.list_outbox_ready_for_dispatch(limit=3) + repo.list_completed_sessions_without_outbox(limit=3)))
    intake: Dict[str, int] = {}
    for sid in targets[:4]:
        try:
            rec = await orchestrator.intake_service.dispatch_outbox_session(sid)
            key = rec.sync_status
        except Exception:  # noqa: BLE001
            key = "ERROR"
        intake[key] = intake.get(key, 0) + 1
    return {"ok": True, "sheets": sheets, "intake": intake}
