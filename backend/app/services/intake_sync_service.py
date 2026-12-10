from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

import httpx

from app.core.config import settings
from app.core.errors import ErrorCode, InterviewAppError
from app.schemas.interview import (
    CampaignRecord,
    ExtractedEpisodeRecord,
    OutboxRecord,
    RespondentProfileInput,
    SessionState,
    TurnRecord,
)
from app.services.export_rows import build_answer_records, build_context_attributes, core_respondent_id
from app.services.repository import InterviewRepository, repository, utc_now_iso

logger = logging.getLogger("areavoice.interview.intake_sync")


def build_target_intake_url(campaign: CampaignRecord) -> str:
    base = (settings.AREAVOICE_CORE_BASE_URL or "http://127.0.0.1:8000").rstrip("/")
    tpl = settings.AREAVOICE_CORE_INTAKE_PATH_TEMPLATE or "/api/v1/pipeline/survey/intake"
    path = tpl.replace("{campaign_id}", campaign.campaign_id).replace("{project_id}", campaign.project_id)
    if not path.startswith("/"):
        path = f"/{path}"
    return f"{base}{path}"


def build_anonymous_intake_payload(
    session_raw: Dict[str, Any],
    campaign: CampaignRecord,
    profile: Optional[RespondentProfileInput],
    turns: List[TurnRecord],
    episodes: List[ExtractedEpisodeRecord],
) -> Dict[str, Any]:
    """本体の SurveySessionIntakeRequest と同じ形の匿名化済みペイロード（12/9 本体の受け口に合わせて変更）.

    - messages は「質問（ASSISTANT）→回答（RESPONDENT）」の組。地図ピンだけの回答・質問と関係のない回答は送らない。
    - 本体は RESPONDENT の発言ごとに生活者ボイス（statement）を自動作成する（auto_create_statements=True）。
    - 氏名・連絡先・謝礼情報は含めない（pii_vault_payload は送らない）。
    """
    records = build_answer_records(turns, episodes, campaign.area_brief, include_closing=False)
    messages: List[Dict[str, Any]] = []
    for rec in records:
        q_code = f"AV2_{rec['topic_code']}"
        place_id = rec["place_id"] if (settings.INTAKE_SEND_PLACE_IDS and rec["place_id"]) else None
        if rec["question_text"]:
            messages.append(
                {"role": "ASSISTANT", "question_code": q_code, "place_id": None, "content_text": rec["question_text"]}
            )
        messages.append(
            {"role": "RESPONDENT", "question_code": q_code, "place_id": place_id, "content_text": rec["answer_text"]}
        )
    return {
        "campaign_id": campaign.campaign_id,
        "project_id": (settings.AREAVOICE_CORE_PROJECT_ID or campaign.project_id).strip(),
        "respondent_id": core_respondent_id(str(session_raw["anonymous_respondent_id"])),
        "context_attributes": build_context_attributes(profile, session_raw),
        "messages": messages,
        "auto_create_statements": True,
    }


def is_disqualified_session(session_raw: Dict[str, Any]) -> bool:
    """エリア外・無効回答の連続で打ち切ったセッション（失格）かどうか（12/9 監査）."""
    wm = session_raw.get("working_memory_json")
    if isinstance(wm, str):
        try:
            import json

            wm = json.loads(wm or "{}")
        except ValueError:
            wm = {}
    if not isinstance(wm, dict):
        return False
    return bool(wm.get("disqualified_out_of_area") or wm.get("disqualified_by_invalid"))


class IntakeSyncService:
    """Transactional Outbox パターンによる Area Voice 本体への疎結合・冪等同期サービス."""

    def __init__(
        self,
        repo: Optional[InterviewRepository] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.repo = repo or repository
        self._transport = transport

    def enqueue_completed_session(
        self,
        session_raw: Dict[str, Any],
        campaign: CampaignRecord,
        profile: Optional[RespondentProfileInput],
        turns: List[TurnRecord],
        episodes: List[ExtractedEpisodeRecord],
    ) -> Optional[OutboxRecord]:
        """実回答セッションのみ Outbox に起票する（社員QAシミュレーションは本番集計混入防止のため除外）."""
        if bool(session_raw.get("is_employee_simulation")) or is_disqualified_session(session_raw):
            return None

        session_id = str(session_raw["session_id"])
        idem_key = f"av2-intake-{session_id}"
        target_url = build_target_intake_url(campaign)
        payload = build_anonymous_intake_payload(
            session_raw=session_raw,
            campaign=campaign,
            profile=profile,
            turns=turns,
            episodes=episodes,
        )
        return self.repo.upsert_outbox(
            session_id=session_id,
            idempotency_key=idem_key,
            target_endpoint=target_url,
            payload=payload,
        )

    async def dispatch_outbox_session(self, session_id: str) -> OutboxRecord:
        """Outbox レコードを Area Voice 本体へ送信試行する（失敗時も例外で落とさず再送可能状態を維持）."""
        srow_check = self.repo.get_session_raw(session_id)
        if bool(srow_check.get("is_employee_simulation")) or is_disqualified_session(srow_check):
            raise InterviewAppError(
                ErrorCode.SESSION_STATE_CONFLICT,
                "社員テスト・失格（エリア外・無効回答）のセッションは本体へ送りません。",
                status_code=409,
            )
        pair = self.repo.get_outbox_with_payload(session_id)
        if pair is None:
            srow = srow_check
            camp = self.repo.get_campaign(str(srow["campaign_id"]))
            assert camp is not None
            prof = self.repo.get_profile(session_id)
            turns = self.repo.list_turns(session_id)
            eps = self.repo.list_episodes(session_id)
            created = self.repo.upsert_outbox(
                session_id=session_id,
                idempotency_key=f"av2-intake-{session_id}",
                target_endpoint=build_target_intake_url(camp),
                payload=build_anonymous_intake_payload(srow, camp, prof, turns, eps),
            )
            pair = (created, build_anonymous_intake_payload(srow, camp, prof, turns, eps))

        outbox, payload = pair
        if outbox.sync_status == "SUCCEEDED":
            return outbox

        attempt = outbox.attempt_count + 1
        auth = None
        if settings.AREAVOICE_CORE_BASIC_AUTH_USER:
            auth = httpx.BasicAuth(
                settings.AREAVOICE_CORE_BASIC_AUTH_USER,
                settings.AREAVOICE_CORE_BASIC_AUTH_PASSWORD,
            )

        try:
            async with httpx.AsyncClient(
                # 本体は発言ごとに分析キューへ登録するため時間がかかる。短すぎると本体側だけ登録されて再送で二重になる
                timeout=httpx.Timeout(settings.INTAKE_HTTP_TIMEOUT_SECONDS, connect=5.0),
                transport=self._transport,
                auth=auth,
            ) as client:
                resp = await client.post(
                    outbox.target_endpoint,
                    headers={
                        "Content-Type": "application/json",
                        "Idempotency-Key": outbox.idempotency_key,
                        "X-Tenant-Id": str(settings.AREAVOICE_DEFAULT_TENANT_ID),
                    },
                    json=payload,
                )
        except httpx.HTTPError as exc:
            logger.warning("Intake outbox network error session=%s err=%s", session_id, type(exc).__name__)
            return self.repo.update_outbox_status(
                session_id=session_id,
                sync_status="FAILED_RETRYABLE",
                attempt_count=attempt,
                last_error_code=f"NETWORK_{type(exc).__name__.upper()}",
            )

        if 200 <= resp.status_code < 300:
            remote_id: Optional[str] = None
            try:
                body = resp.json()
                if isinstance(body, dict):
                    remote_id = str(body.get("session_id") or body.get("intake_id") or "") or None
            except Exception:
                remote_id = None

            updated = self.repo.update_outbox_status(
                session_id=session_id,
                sync_status="SUCCEEDED",
                attempt_count=attempt,
                remote_session_id=remote_id,
                last_http_status=resp.status_code,
                last_error_code=None,
                synced_at=utc_now_iso(),
            )
            srow = self.repo.get_session_raw(session_id)
            if srow["state"] == SessionState.COMPLETED.value:
                self.repo.update_session_fields(session_id, {"state": SessionState.INTAKE_SYNCED.value})
            return updated

        sync_st = "DEAD_LETTER" if resp.status_code in (400, 422) and attempt >= 3 else "FAILED_RETRYABLE"
        return self.repo.update_outbox_status(
            session_id=session_id,
            sync_status=sync_st,
            attempt_count=attempt,
            last_http_status=resp.status_code,
            last_error_code=f"HTTP_{resp.status_code}",
        )


intake_sync_service = IntakeSyncService()
