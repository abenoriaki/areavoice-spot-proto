"""Google スプレッドシートへの書き出し（Google Apps Script の Web アプリへ送る）— 12/9.

- 1行＝回答者の1回の回答。先頭8列は本体 Calibration Studio の標準列（export_rows.SHEET_COLUMNS）。
- 同じ session_id の行はGAS側で一度消してから書き直す（「未完了」で書き出した後に完了した場合も二重にならない）。
- 完了したセッションは「COMPLETED」、最後の操作から24時間たった途中のセッションは「INCOMPLETE」として書き出す。
- 氏名・連絡先・謝礼情報・音声は送らない。社員テストは書き出さない。
"""

from __future__ import annotations

import datetime
import logging
from typing import Any, Dict, List, Optional

import httpx

from app.core.config import settings
from app.services.export_rows import SHEET_COLUMNS, build_answer_records, build_sheet_rows
from app.services.repository import InterviewRepository, repository

logger = logging.getLogger("areavoice.interview.sheets_export")

COMPLETED_STATES = {"COMPLETED", "REWARD_CLAIMED", "INTAKE_SYNCED"}


class SheetsExportService:
    def __init__(
        self,
        repo: Optional[InterviewRepository] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.repo = repo or repository
        self._transport = transport

    def build_payload_for_session(self, session_id: str) -> Dict[str, Any]:
        srow = self.repo.get_session_raw(session_id)
        camp = self.repo.get_campaign(str(srow["campaign_id"]))
        profile = self.repo.get_profile(session_id)
        turns = self.repo.list_turns(session_id)
        episodes = self.repo.list_episodes(session_id)
        status = "COMPLETED" if str(srow.get("state")) in COMPLETED_STATES else "INCOMPLETE"
        records = build_answer_records(turns, episodes, camp.area_brief if camp else None)
        rows = build_sheet_rows(srow, profile, records, status)
        return {
            "session_id": str(srow["session_id"]),
            "completion_status": status,
            "respondent_turn_count": int(srow.get("respondent_turn_count") or 0),
            "columns": list(SHEET_COLUMNS),
            "rows": [[row.get(c, "") for c in SHEET_COLUMNS] for row in rows],
        }

    async def export_session(self, session_id: str) -> str:
        """1セッションを書き出す。戻り値：COMPLETED / INCOMPLETE / SKIPPED / FAILED."""
        payload = self.build_payload_for_session(session_id)
        status = payload["completion_status"]
        turn_count = payload.pop("respondent_turn_count")
        if not settings.SHEETS_WEBHOOK_URL:
            return "SKIPPED"
        body: Dict[str, Any] = {"secret": settings.SHEETS_WEBHOOK_SECRET, **payload}
        if (settings.SHEETS_TARGET_TAB or "").strip():
            body["sheet_name"] = settings.SHEETS_TARGET_TAB.strip()
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(settings.SHEETS_TIMEOUT_SECONDS, connect=5.0),
                transport=self._transport,
                follow_redirects=True,  # GAS の Web アプリは結果を別URLへリダイレクトして返す
            ) as client:
                resp = await client.post(settings.SHEETS_WEBHOOK_URL, json=body)
            ok = resp.status_code == 200 and bool((resp.json() or {}).get("ok"))
            if not ok:
                code = f"HTTP_{resp.status_code}"
                try:
                    code = str((resp.json() or {}).get("error") or code)[:60]
                except Exception:
                    pass
                self.repo.record_sheet_export(session_id, None, 0, error_code=code)
                logger.warning("Sheets export failed session=%s code=%s", session_id, code)
                return "FAILED"
        except (httpx.HTTPError, ValueError) as exc:
            self.repo.record_sheet_export(session_id, None, 0, error_code=f"NETWORK_{type(exc).__name__.upper()}"[:60])
            logger.warning("Sheets export network error session=%s err=%s", session_id, type(exc).__name__)
            return "FAILED"
        self.repo.record_sheet_export(session_id, status, turn_count)
        return status

    async def run_pending(self, limit: int = 20) -> Dict[str, int]:
        hours = max(float(settings.INCOMPLETE_EXPORT_AFTER_HOURS or 24.0), 0.0)
        cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=hours)
        cutoff_iso = cutoff.isoformat().replace("+00:00", "Z")
        result = {"COMPLETED": 0, "INCOMPLETE": 0, "SKIPPED": 0, "FAILED": 0}
        for row in self.repo.list_sessions_needing_sheet_export(cutoff_iso, limit=limit):
            outcome = await self.export_session(str(row["session_id"]))
            result[outcome] = result.get(outcome, 0) + 1
            if outcome == "SKIPPED":
                break  # 書き出し先が未設定
        return result


sheets_export_service = SheetsExportService()
