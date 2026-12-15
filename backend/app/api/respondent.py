from __future__ import annotations

from typing import Any, Dict, List

from fastapi import APIRouter, Depends, File, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.api.deps import get_orchestrator
from app.core.config import settings
from app.core.errors import ErrorCode, InterviewAppError
from app.schemas.interview import (
    BonusDecisionRequest,
    CampaignRecord,
    ConsentSubmitRequest,
    RespondentProfileInput,
    RewardClaimRequest,
    SessionResumeRequest,
    SessionStartRequest,
    SessionStartResponse,
    SessionView,
    SpotCardDeleteRequest,
    SpotCompleteRequest,
    SpotEvaluateRequest,
    SpotFollowupSubmitRequest,
    SpotMapTapAddRequest,
    SpotParseRequest,
    SpotPinAssignRequest,
    SpotThemeSelectRequest,
    TurnFlagCreateRequest,
    TurnFlagRecord,
    TurnSubmitRequest,
    TurnSubmitResponse,
)
from app.services.interview_orchestrator import InterviewOrchestrator
from app.services.sheets_export_service import sheets_export_service

router = APIRouter(tags=["Respondent Interview v2"])

_MAX_AUDIO_BYTES = 12 * 1024 * 1024  # 12MB


@router.get("/public-config")
def get_public_frontend_config() -> Dict[str, Any]:
    # サーバー用キー（GOOGLE_MAPS_API_KEY）は公開しない。地図表示用の制限付きキーだけを返す
    gmaps_key = (settings.GOOGLE_MAPS_BROWSER_API_KEY or "").strip()
    return {
        "google_maps_api_key": gmaps_key,
        "map_engine": "google" if gmaps_key else "osm_leaflet",
    }


@router.get("/campaigns", response_model=List[CampaignRecord])
def list_open_campaigns(
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> List[CampaignRecord]:
    return [orch.with_accepting_flag(c) for c in orch.repo.list_campaigns() if c.status == "OPEN"]


@router.get("/campaigns/{slug_or_id}", response_model=CampaignRecord)
def get_public_campaign(
    slug_or_id: str,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> CampaignRecord:
    camp = orch.repo.get_campaign(slug_or_id)
    if camp is None:
        raise InterviewAppError(
            ErrorCode.CAMPAIGN_NOT_OPEN,
            "指定されたキャンペーンが見つかりません。",
            status_code=404,
        )
    return orch.with_accepting_flag(camp)


@router.post("/sessions/start", response_model=SessionStartResponse)
def start_interview_session(
    req: SessionStartRequest,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> SessionStartResponse:
    return orch.start_session(req)


@router.post("/sessions/resume", response_model=SessionView)
async def resume_interview_session(
    req: SessionResumeRequest,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> SessionView:
    return await orch.resume_session(req.resume_token)


@router.get("/sessions/{session_id}", response_model=SessionView)
def get_interview_session(
    session_id: str,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> SessionView:
    return orch.build_session_view(session_id)


@router.post("/sessions/{session_id}/consent", response_model=SessionView)
def submit_session_consent(
    session_id: str,
    req: ConsentSubmitRequest,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> SessionView:
    return orch.submit_consent(session_id, req)


@router.post("/sessions/{session_id}/profile", response_model=SessionView)
async def submit_session_profile(
    session_id: str,
    req: RespondentProfileInput,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> SessionView:
    view = orch.submit_profile(session_id, req)
    last_ai = next((t for t in reversed(view.turns) if t.role == "INTERVIEWER"), None)
    if last_ai:
        orch.gateway.prewarm_mascot_speech_background(last_ai.scrubbed_text)
    return view


@router.post("/sessions/{session_id}/turns", response_model=TurnSubmitResponse)
async def submit_session_turn(
    session_id: str,
    req: TurnSubmitRequest,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> TurnSubmitResponse:
    return await orch.submit_turn(session_id, req)


@router.post("/sessions/{session_id}/retry-ai", response_model=SessionView)
async def retry_dangling_ai_turn(
    session_id: str,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> SessionView:
    await orch.ensure_no_dangling_respondent_turn(session_id)
    return orch.build_session_view(session_id)


@router.post("/sessions/{session_id}/bonus", response_model=SessionView)
async def submit_bonus_decision(
    session_id: str,
    req: BonusDecisionRequest,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> SessionView:
    return await orch.decide_bonus(session_id, req.accept_bonus)


_ENDED_STATES = {"COMPLETED", "REWARD_CLAIMED", "INTAKE_SYNCED"}


def _ensure_session_not_ended(orch: InterviewOrchestrator, session_id: str) -> None:
    """終わったインタビューでは、文字起こし・読み上げ・場所名の候補（AIの従量課金）を使わせない（12/9 監査）."""
    srow = orch.repo.get_session_raw(session_id)
    if str(srow.get("state")) in _ENDED_STATES:
        raise InterviewAppError(
            ErrorCode.SESSION_STATE_CONFLICT,
            "このインタビューはすでに終了しています。",
            status_code=409,
        )


@router.post("/sessions/{session_id}/transcribe")
async def transcribe_respondent_audio(
    session_id: str,
    file: UploadFile = File(...),
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    _ensure_session_not_ended(orch, session_id)
    audio_bytes = await file.read(_MAX_AUDIO_BYTES + 1)
    if len(audio_bytes) > _MAX_AUDIO_BYTES:
        raise InterviewAppError(
            ErrorCode.VALIDATION_ERROR,
            "音声ファイルサイズが大きすぎます（12MB以内でお試しください）。",
            status_code=413,
            retryable=True,
        )
    text, provider = await orch.transcribe_voice(
        session_id=session_id,
        audio_bytes=audio_bytes,
        filename=file.filename or "voice.webm",
        mime_type=file.content_type or "audio/webm",
    )
    return {"text": text, "provider": provider}


class MascotTtsRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=600)
    pitch_preset: str = Field(default="kotori", max_length=20)


@router.post("/sessions/{session_id}/tts")
async def synthesize_interviewer_mascot_tts(
    session_id: str,
    req: MascotTtsRequest,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> Response:
    """質問文を小鳥マスコットの可愛いAIボイス（フォルマント調整済WAV）として返す."""
    _ensure_session_not_ended(orch, session_id)
    wav_bytes = await orch.gateway.synthesize_mascot_speech_wav(
        req.text, pitch_preset=req.pitch_preset
    )
    if not wav_bytes:
        return Response(status_code=204)
    return Response(
        content=wav_bytes,
        media_type="audio/wav",
        headers={"Cache-Control": "private, max-age=3600"},
    )


@router.post("/sessions/{session_id}/spot-name-suggestions")
async def suggest_spot_names(
    session_id: str,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    """地図ピン画面を開いたとき、直前の回答で挙がったお店・場所の名前を返す（名前欄の初期値に使う）."""
    _ensure_session_not_ended(orch, session_id)
    turns = orch.repo.list_turns(session_id)
    question = ""
    answers: List[str] = []
    for t in reversed(turns):
        role = str(getattr(t.role, "value", t.role))
        text = (t.scrubbed_text or "").strip()
        if role == "INTERVIEWER" and not question:
            question = text
        elif role == "RESPONDENT" and text and not text.startswith("📍"):
            answers.insert(0, text)
            if len(answers) >= 3:
                break
    names = await orch.gateway.extract_spot_names(question, answers)
    return {"names": names}


@router.post("/sessions/{session_id}/reward-claim", response_model=SessionView)
async def submit_reward_claim(
    session_id: str,
    req: RewardClaimRequest,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> SessionView:
    view = orch.claim_reward(session_id, req)
    if not view.is_employee_simulation:
        try:
            await sheets_export_service.export_session(session_id)
        except Exception:
            pass
    return view


@router.post("/sessions/{session_id}/spot/parse", response_model=SessionView)
async def parse_spot_mentions(
    session_id: str,
    req: SpotParseRequest,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> SessionView:
    return await orch.spot_service.parse_and_add_spots(session_id, req, orch.build_session_view)


@router.post("/sessions/{session_id}/spot/map-tap", response_model=SessionView)
def add_spot_by_map_tap(
    session_id: str,
    req: SpotMapTapAddRequest,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> SessionView:
    return orch.spot_service.add_spot_from_map_tap(session_id, req, orch.build_session_view)


@router.post("/sessions/{session_id}/spot/pin", response_model=SessionView)
def assign_spot_card_pin(
    session_id: str,
    req: SpotPinAssignRequest,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> SessionView:
    return orch.spot_service.assign_pin_to_card(session_id, req, orch.build_session_view)


@router.post("/sessions/{session_id}/spot/delete-card", response_model=SessionView)
def delete_spot_draft_card(
    session_id: str,
    req: SpotCardDeleteRequest,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> SessionView:
    return orch.spot_service.delete_draft_card(session_id, req, orch.build_session_view)


@router.post("/sessions/{session_id}/spot/theme", response_model=SessionView)
def switch_spot_theme(
    session_id: str,
    req: SpotThemeSelectRequest,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> SessionView:
    return orch.spot_service.select_theme(session_id, req, orch.build_session_view)


@router.post("/sessions/{session_id}/spot/evaluate", response_model=SessionView)
async def evaluate_spot_or_item_card(
    session_id: str,
    req: SpotEvaluateRequest,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> SessionView:
    return await orch.spot_service.evaluate_spot_card(session_id, req, orch.build_session_view)


@router.post("/sessions/{session_id}/spot/followup", response_model=SessionView)
async def answer_spot_followup_question(
    session_id: str,
    req: SpotFollowupSubmitRequest,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> SessionView:
    return await orch.spot_service.submit_spot_followup(session_id, req, orch.build_session_view)


@router.post("/sessions/{session_id}/spot/complete", response_model=SessionView)
async def complete_spot_survey_session(
    session_id: str,
    req: SpotCompleteRequest,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> SessionView:
    return await orch.spot_service.complete_spot_session(
        session_id,
        req,
        orch.build_session_view,
        orch.enqueue_session_outbox,
    )


@router.post("/sessions/{session_id}/sim-feedback", response_model=TurnFlagRecord)
def submit_employee_sim_feedback(
    session_id: str,
    req: TurnFlagCreateRequest,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> TurnFlagRecord:
    """社員共有テストモード (is_employee_simulation=true) の画面内から直接質問へフィードバックを記録する."""
    srow = orch.repo.get_session_raw(session_id)
    if not bool(srow.get("is_employee_simulation")):
        raise InterviewAppError(
            ErrorCode.UNAUTHORIZED_QA_ACCESS,
            "この機能は社員テストモードのセッションでのみ利用できます。",
            status_code=403,
        )
    return orch.repo.add_turn_flag(
        session_id=session_id,
        turn_id=req.turn_id,
        reviewer_name=req.reviewer_name,
        issue_tags=list(req.issue_tags),
        severity=req.severity,
        comment_text=req.comment_text,
    )


class TestMemoRequest(BaseModel):
    comment_text: str = Field(..., min_length=1, max_length=1000)
    topic_code: str = Field(default="", max_length=60)
    topic_label: str = Field(default="", max_length=80)


@router.post("/sessions/{session_id}/test-memo", response_model=TurnFlagRecord)
def submit_test_memo(
    session_id: str,
    req: TestMemoRequest,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> TurnFlagRecord:
    """社内テスト用メモ。回答画面の「メモ」ボタンから、気づいたことをセッションの直近のやりとりに紐づけて残す.

    保存先は QA 用のフラグ（管理画面のセッション詳細・フラグCSVで読める）。回答データ（シート・本体連携）には入らない。
    """
    orch.repo.get_session_raw(session_id)  # セッションが無ければ SESSION_NOT_FOUND
    turns = orch.repo.list_turns(session_id)
    if not turns:
        raise InterviewAppError(
            ErrorCode.SESSION_STATE_CONFLICT,
            "メモは、最初の質問が表示されてから残せます。",
            status_code=409,
        )
    latest = turns[-1]
    prefix = f"[{req.topic_label or req.topic_code}] " if (req.topic_label or req.topic_code) else ""
    return orch.repo.add_turn_flag(
        session_id=session_id,
        turn_id=latest.turn_id,
        reviewer_name="社内テストメモ",
        issue_tags=[],
        severity="MINOR",
        comment_text=(prefix + req.comment_text.strip())[:1000],
    )
