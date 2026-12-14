from __future__ import annotations

import datetime

import json
import logging
import re
from typing import Any, Dict, Optional, Tuple

from app.core.config import settings
from app.core.errors import ErrorCode, InterviewAppError
from app.schemas.interview import (
    CampaignRecord,
    ChapterProgressItem,
    ConsentSubmitRequest,
    InputModality,
    InterviewPolicy,
    LLMTelemetry,
    PlannerDecision,
    RespondentProfileInput,
    RewardClaimRequest,
    RewardSummary,
    SessionStartRequest,
    SessionStartResponse,
    SessionState,
    SessionView,
    SessionWorkingMemory,
    SlotFocus,
    TopicCode,
    TurnAnalysisResult,
    TurnRecord,
    TurnState,
    TurnSubmitRequest,
    TurnSubmitResponse,
)
from app.services.episode_extractor import extract_episodes_for_session
from app.services.external_place_lookup import (
    resolve_external_place_supplements,
    resolve_map_pins_context,
)
from app.services.intake_sync_service import IntakeSyncService, intake_sync_service
from app.services.llm_gateway import MultiLLMGateway, llm_gateway
from app.services.pii_guard import (
    classify_invalid_utterance,
    detect_prompt_injection,
    sanitize_residence_zone,
    scrub_respondent_pii,
)
from app.services.planner_and_prompts import (
    analyze_turn_into_memory,
    apply_llm_turn_analysis,
    build_chapter_progress,
    build_deterministic_question,
    build_interviewer_prompts,
    build_opening_question,
    build_turn_analysis_prompts,
    build_v5_theme_dialogue_prompts,
    describe_v5_big_theme,
    enforce_interviewer_output_guardrails,
    get_core_topic_sequence,
    get_topic_label_ja,
    is_senior_respondent,
    parse_and_apply_v5_theme_dialogue,
    plan_next_step,
    replace_ambiguous_pronouns_with_concrete_places,
    V6_OFFTRACK_MARK,
    detect_interviewer_side_question,
    undo_substantive_count,
    v6_append_answer_guide,
    v6_entrance_hint_items,
    v6_faq_answer,
    V6_CLOSING_HINT_ITEMS,
    V6_GENERIC_HINT_ITEMS,
)
from app.services.pii_guard import wrap_untrusted_respondent_text
from app.services.repository import InterviewRepository, repository, utc_now_iso
from app.services.reward_service import evaluate_transparent_reward
from app.services.spot_eval_service import (
    SpotEvalService,
    init_spot_survey_state,
    resolve_zone_map_center,
)

logger = logging.getLogger("areavoice.interview.orchestrator")

_SIMPLE_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_BONUS_DECLINE_WORDS = ("終わ", "終了", "完了", "いいえ", "結構です", "大丈夫です", "ここまで", "やめておく")
_BONUS_ACCEPT_SHORT_WORDS = ("はい", "お願いします", "続けます", "やります", "進みます", "ok", "ＯＫ", "いいですよ")


def _parse_working_memory(raw_val: Any) -> SessionWorkingMemory:
    if isinstance(raw_val, SessionWorkingMemory):
        return raw_val
    if isinstance(raw_val, str):
        data = json.loads(raw_val) if raw_val.strip() else {}
    elif isinstance(raw_val, dict):
        data = raw_val
    else:
        data = {}
    return SessionWorkingMemory.model_validate(data)


def _parse_reward_summary(raw_val: Any, policy: InterviewPolicy) -> RewardSummary:
    if isinstance(raw_val, RewardSummary):
        return raw_val
    if isinstance(raw_val, str):
        data = json.loads(raw_val) if raw_val.strip() else {}
    elif isinstance(raw_val, dict):
        data = raw_val
    else:
        data = {}
    if not data:
        return RewardSummary(
            base_amount_yen=policy.base_reward_yen,
            bonus_amount_yen=policy.bonus_reward_yen,
        )
    return RewardSummary.model_validate(data)


CAMPAIGN_FULL_MESSAGE_JA = (
    "たくさんのご応募ありがとうございます。予定の人数に達したため、インタビューの受付を終了しました。"
    "申し訳ございません。"
)


class InterviewOrchestrator:
    """インタビュー進行の単一オーケストレーター（Save-First冪等保証・自己修復・完全非フリーズ進行）."""

    def __init__(
        self,
        repo: Optional[InterviewRepository] = None,
        gateway: Optional[MultiLLMGateway] = None,
        intake_service: Optional[IntakeSyncService] = None,
    ) -> None:
        self.repo = repo or repository
        self.gateway = gateway or llm_gateway
        self.intake_service = intake_service or intake_sync_service
        self.spot_service = SpotEvalService(self.repo, self.gateway)

    def enqueue_session_outbox(self, session_id: str) -> None:
        srow, camp = self._load_session_and_campaign(session_id)
        if bool(srow.get("is_employee_simulation")):
            return
        profile = self.repo.get_profile(session_id)
        turns = self.repo.list_turns(session_id)
        episodes = self.repo.list_episodes(session_id)
        self.intake_service.enqueue_completed_session(
            session_raw=srow,
            campaign=camp,
            profile=profile,
            turns=turns,
            episodes=episodes,
        )

    def _load_session_and_campaign(self, session_id: str) -> Tuple[Dict[str, Any], CampaignRecord]:
        srow = self.repo.get_session_raw(session_id)
        camp = self.repo.get_campaign(str(srow["campaign_id"]))
        if camp is None:
            raise InterviewAppError(
                ErrorCode.CAMPAIGN_NOT_OPEN,
                "対象キャンペーン情報が見つかりません。",
                status_code=404,
            )
        return srow, camp

    def build_session_view(self, session_id: str) -> SessionView:
        srow, camp = self._load_session_and_campaign(session_id)
        profile = self.repo.get_profile(session_id)
        turns = self.repo.list_turns(session_id)
        episodes = self.repo.list_episodes(session_id)
        s_state = SessionState(srow["state"])
        t_state = TurnState(srow["turn_state"])
        memory = _parse_working_memory(srow.get("working_memory_json"))
        if profile is not None and memory.spot_survey_state is not None:
            profile = profile.model_copy(
                update={
                    "attended_local_school_in_past": memory.spot_survey_state.attended_local_school_in_past,
                    "past_local_schools": list(memory.spot_survey_state.past_local_schools or []),
                }
            )
        existing_reward = _parse_reward_summary(srow.get("reward_summary_json"), camp.interview_policy)
        bonus_accepted = bool(srow.get("bonus_accepted"))

        reward_summary = evaluate_transparent_reward(
            policy=camp.interview_policy,
            memory=memory,
            bonus_accepted=bonus_accepted,
            session_state=s_state,
            existing_reward=existing_reward,
            profile=profile,
            target_school_districts=camp.area_brief.target_school_districts,
        )
        active_topic_str = str(srow["active_topic_code"])
        chapters = build_chapter_progress(
            profile=profile,
            working_memory=memory,
            active_topic_code=active_topic_str,
            bonus_accepted=bonus_accepted,
            session_state=s_state,
            policy=camp.interview_policy,
        )
        total_chap_cnt = max(1, len(chapters))
        est_total_q = max(15, total_chap_cnt * 4)
        fu_cnt_view = int(srow.get("topic_followup_count") or 0)
        if s_state in (
            SessionState.COMPLETED,
            SessionState.REWARD_CLAIMED,
            SessionState.INTAKE_SYNCED,
        ):
            cur_q_idx = est_total_q
            prog_pct = 100
        elif s_state == SessionState.WRAPPING_UP:
            cur_q_idx = est_total_q
            prog_pct = 96
        else:
            done_chap_cnt = len(
                [c for c in chapters if c.status in ("COMPLETED", "SKIPPED")]
            )
            try:
                act_t_enum = TopicCode(active_topic_str)
                _, _, target_t_cur, _, _ = describe_v5_big_theme(
                    act_t_enum, profile, camp.interview_policy, camp.area_brief
                )
            except ValueError:
                target_t_cur = 3
            within_chap_ratio = min(0.88, (fu_cnt_view + 1) / max(1, target_t_cur + 1))
            chap_ratio = (done_chap_cnt + within_chap_ratio) / total_chap_cnt
            resp_cnt_view = int(srow.get("respondent_turn_count") or 0)
            turn_ratio = min(0.92, (resp_cnt_view + 1) / est_total_q)
            eff_ratio = max(chap_ratio * 0.85 + turn_ratio * 0.15, chap_ratio)
            prog_pct = max(5, min(95, round(eff_ratio * 100)))
            cur_q_idx = min(est_total_q, max(resp_cnt_view + 1, 1))

        if memory.spot_survey_state is not None:
            sp = memory.spot_survey_state
            chapters = [
                ChapterProgressItem(
                    topic_code=th.topic_code,
                    label_ja=th.short_label,
                    is_bonus=False,
                    status=(
                        "COMPLETED"
                        if s_state in (SessionState.COMPLETED, SessionState.REWARD_CLAIMED, SessionState.INTAKE_SYNCED)
                        else (
                            "ACTIVE"
                            if th.topic_code == sp.active_topic_code
                            else (
                                "COMPLETED"
                                if any(e.topic_code == th.topic_code for e in sp.entries)
                                else "PENDING"
                            )
                        )
                    ),
                )
                for th in sp.themes
            ]
            if s_state in (SessionState.COMPLETED, SessionState.REWARD_CLAIMED, SessionState.INTAKE_SYNCED):
                prog_pct = 100
            else:
                prog_pct = min(100, round((sp.earned_points / max(1, sp.target_points)) * 100))
            cur_q_idx = sp.earned_points
            est_total_q = sp.target_points
            active_topic_str = sp.active_topic_code

        zone_lat, zone_lng = resolve_zone_map_center(profile, camp.area_brief)

        last_ai_turn = next((t for t in reversed(turns) if t.role == "INTERVIEWER"), None)
        active_snap = memory.topic_snapshots.get(active_topic_str)
        in_chat_phase = s_state in (SessionState.INTERVIEWING, SessionState.BONUS_INTERVIEWING)
        ui_chips = list(memory.ui_choice_chips) if (in_chat_phase and memory.ui_choice_chips) else []
        disambig_cands = (
            list(active_snap.ambiguous_candidates)
            if (
                in_chat_phase
                and not ui_chips
                and last_ai_turn is not None
                and last_ai_turn.slot_focus == SlotFocus.WHERE_ANCHOR.value
                and active_snap is not None
                and active_snap.ambiguous_candidates
            )
            else []
        )
        suggest_pin = bool(
            in_chat_phase
            and (
                memory.ai_suggest_map_pin
                or memory.input_ui_mode == "MAP_PIN"
                or (
                    last_ai_turn is not None
                    and last_ai_turn.slot_focus
                    in (
                        SlotFocus.WHERE_ANCHOR.value,
                        SlotFocus.SAFETY_SECURITY.value,
                    )
                )
            )
        )

        return SessionView(
            session_id=str(srow["session_id"]),
            campaign_id=camp.campaign_id,
            project_id=camp.project_id,
            area_name=camp.area_name,
            campaign_title=camp.title,
            anonymous_respondent_id=str(srow["anonymous_respondent_id"]),
            is_employee_simulation=bool(srow.get("is_employee_simulation")),
            persona_code=srow.get("persona_code"),
            state=s_state,
            turn_state=t_state,
            respondent_turn_count=int(srow.get("respondent_turn_count") or 0),
            active_topic_code=active_topic_str,
            topic_followup_count=fu_cnt_view,
            bonus_accepted=bonus_accepted,
            progress_percent=prog_pct,
            current_question_index=cur_q_idx,
            estimated_total_questions=est_total_q,
            chapters=chapters,
            profile=profile,
            turns=turns,
            reward_summary=reward_summary,
            area_zones=list(camp.area_brief.zones),
            area_stations=list(camp.area_brief.stations),
            target_school_districts=list(camp.area_brief.target_school_districts),
            nearby_school_districts=list(camp.area_brief.nearby_school_districts),
            elementary_school_options=list(camp.area_brief.elementary_school_options),
            junior_high_school_options=list(camp.area_brief.junior_high_school_options),
            map_center_lat=zone_lat,
            map_center_lng=zone_lng,
            map_default_zoom=camp.area_brief.default_zoom,
            area_places=list(camp.area_brief.known_places),
            disambiguation_candidates=disambig_cands,
            ui_choice_chips=ui_chips,
            suggest_map_pin=suggest_pin,
            input_ui_mode=(memory.input_ui_mode if in_chat_phase else "TEXT_OR_VOICE"),
            answer_hint=(
                memory.answer_hint
                if (in_chat_phase or s_state == SessionState.WRAPPING_UP)
                else ""
            ),
            working_memory=memory,
            spot_survey=memory.spot_survey_state,
            episodes=episodes,
            last_error_code=srow.get("last_error_code"),
            started_at=str(srow["started_at"]),
            completed_at=str(srow["completed_at"]) if srow.get("completed_at") else None,
            last_active_at=str(srow["last_active_at"]),
        )

    def is_accepting_responses(self, camp: CampaignRecord) -> bool:
        """受付人数の上限（最後まで回答した人数）に達していなければ True。途中の人は上限後も最後まで回答できる."""
        limit = int(getattr(camp.interview_policy, "max_completed_respondents", 0) or 0)
        if limit <= 0:
            return True
        return self.repo.count_completed_sessions(camp.campaign_id) < limit

    def with_accepting_flag(self, camp: CampaignRecord) -> CampaignRecord:
        # 画面に出す「完了に必要なポイント数」は、実際の完了判定（SPOT_MIN_COMPLETE_POINTS）に合わせる
        spot_min = max(5, int(settings.SPOT_MIN_COMPLETE_POINTS or 30))
        policy = camp.interview_policy.model_copy(update={"min_substantive_turns_for_base": spot_min})
        return camp.model_copy(
            update={
                "accepting_responses": camp.status == "OPEN" and self.is_accepting_responses(camp),
                "interview_policy": policy,
            }
        )

    def start_session(self, req: SessionStartRequest) -> SessionStartResponse:
        lookup_key = (req.campaign_id or req.public_slug or "CAMP-KAMATA-SPOT-V1").strip()
        camp = self.repo.get_campaign(lookup_key)
        if camp is None:
            raise InterviewAppError(
                ErrorCode.CAMPAIGN_NOT_OPEN,
                "指定されたインタビューキャンペーンが見つかりません。",
                status_code=404,
            )
        if camp.status != "OPEN" and not req.is_employee_simulation:
            raise InterviewAppError(
                ErrorCode.CAMPAIGN_NOT_OPEN,
                "現在このインタビューキャンペーンは受付期間外です。",
                status_code=403,
            )
        if req.is_employee_simulation and not settings.ALLOW_EMPLOYEE_SIMULATION:
            raise InterviewAppError(
                ErrorCode.CAMPAIGN_NOT_OPEN,
                "この環境では社員テストは使えません。",
                status_code=403,
            )
        if not req.is_employee_simulation and not self.is_accepting_responses(camp):
            raise InterviewAppError(
                ErrorCode.CAMPAIGN_NOT_OPEN,
                CAMPAIGN_FULL_MESSAGE_JA,
                status_code=403,
            )

        srow, raw_token = self.repo.create_session(
            campaign=camp,
            is_employee_simulation=req.is_employee_simulation,
            persona_code=req.persona_code,
        )
        session_id = str(srow["session_id"])
        self.repo.save_profile(
            session_id,
            RespondentProfileInput(recruitment_channel=(req.recruitment_channel or "DIRECT")[:40]),
        )
        return SessionStartResponse(
            session_id=session_id,
            resume_token=raw_token,
            session=self.build_session_view(session_id),
        )

    async def resume_session(self, raw_resume_token: str) -> SessionView:
        srow = self.repo.get_session_by_resume_token(raw_resume_token)
        session_id = str(srow["session_id"])
        ttl_days = int(settings.RESUME_TOKEN_TTL_DAYS or 0)
        if ttl_days > 0 and str(srow.get("state")) not in ("COMPLETED", "REWARD_CLAIMED", "INTAKE_SYNCED"):
            last_raw = srow.get("last_active_at")
            try:
                last_dt = (
                    last_raw
                    if isinstance(last_raw, datetime.datetime)
                    else datetime.datetime.fromisoformat(str(last_raw).replace("Z", "+00:00"))
                )
                if last_dt.tzinfo is None:
                    last_dt = last_dt.replace(tzinfo=datetime.timezone.utc)
                expired = datetime.datetime.now(datetime.timezone.utc) - last_dt > datetime.timedelta(days=ttl_days)
            except (TypeError, ValueError):
                expired = False
            if expired:
                raise InterviewAppError(
                    ErrorCode.INVALID_RESUME_TOKEN,
                    "続きのリンクの有効期限が切れました。お手数ですが、新しくインタビューを開始してください。",
                    status_code=404,
                )
        # 前回通信切断等で回答保存直後 (ANSWER_COMMITTED) に止まっていた場合は自動修復して次質問を補完する
        await self.ensure_no_dangling_respondent_turn(session_id)
        return self.build_session_view(session_id)

    def submit_consent(self, session_id: str, req: ConsentSubmitRequest) -> SessionView:
        if not (req.agreed_participation and req.agreed_ai_processing and req.agreed_anonymous_quote):
            raise InterviewAppError(
                ErrorCode.VALIDATION_ERROR,
                "インタビューを開始するには、すべての同意項目にチェックを入れてください。",
                status_code=400,
            )

        srow, _ = self._load_session_and_campaign(session_id)
        current_state = SessionState(srow["state"])
        if current_state == SessionState.CREATED:
            self.repo.update_session_fields(
                session_id,
                {
                    "state": SessionState.PROFILING.value,
                    "consent_version": req.consent_version,
                    "consented_at": utc_now_iso(),
                },
            )
        return self.build_session_view(session_id)

    def submit_profile(self, session_id: str, profile_in: RespondentProfileInput) -> SessionView:
        srow, camp = self._load_session_and_campaign(session_id)
        current_state = SessionState(srow["state"])
        if current_state == SessionState.CREATED:
            raise InterviewAppError(
                ErrorCode.SESSION_STATE_CONFLICT,
                "先に利用同意ステップを完了してください。",
                status_code=409,
            )

        clean_elem_schools = [
            sanitize_residence_zone(s, max_len=40)
            for s in (profile_in.elementary_schools or [])
            if sanitize_residence_zone(s, max_len=40)
        ]
        clean_jh_schools = [
            sanitize_residence_zone(s, max_len=40)
            for s in (profile_in.junior_high_schools or [])
            if sanitize_residence_zone(s, max_len=40)
        ]
        clean_past_schools = [
            sanitize_residence_zone(s, max_len=40)
            for s in (profile_in.past_local_schools or [])
            if sanitize_residence_zone(s, max_len=40)
        ]
        raw_school_dist = profile_in.school_district.strip()
        if not raw_school_dist and (clean_elem_schools or clean_jh_schools or clean_past_schools):
            raw_school_dist = "・".join(dict.fromkeys([*clean_elem_schools, *clean_jh_schools, *clean_past_schools]))

        sanitized = profile_in.model_copy(
            update={
                "residence_zone": sanitize_residence_zone(profile_in.residence_zone),
                "elementary_schools": clean_elem_schools,
                "junior_high_schools": clean_jh_schools,
                "past_local_schools": clean_past_schools,
                "school_district": sanitize_residence_zone(raw_school_dist, max_len=160),
            }
        )
        self.repo.save_profile(session_id, sanitized)

        if current_state in (SessionState.CONSENTED, SessionState.PROFILING):
            memory = _parse_working_memory(srow.get("working_memory_json"))
            spot_state = init_spot_survey_state(sanitized, seed=session_id)
            memory.spot_survey_state = spot_state
            first_topic_code = spot_state.active_topic_code
            try:
                first_topic = TopicCode(first_topic_code)
            except ValueError:
                first_topic = TopicCode.SHOPPING_ERRANDS
            opening_q = spot_state.themes[0].prompt_ja if spot_state.themes else "ご近所のお店やスポットを教えてください。"
            memory.active_question_id = ""
            memory.input_ui_mode = "MULTI_SPOT_CARDS"
            memory.ui_choice_chips = []
            memory.answer_hint = spot_state.themes[0].sub_hint_ja if spot_state.themes else ""
            self.gateway.prewarm_mascot_speech_background(opening_q)
            existing_reward = _parse_reward_summary(srow.get("reward_summary_json"), camp.interview_policy)
            reward = evaluate_transparent_reward(
                policy=camp.interview_policy,
                memory=memory,
                bonus_accepted=False,
                session_state=SessionState.INTERVIEWING,
                existing_reward=existing_reward,
                profile=sanitized,
                target_school_districts=camp.area_brief.target_school_districts,
            )
            decision = PlannerDecision(
                action="ADVANCE_NEXT_TOPIC",
                target_topic=first_topic,
                slot_focus=SlotFocus.INITIAL_TOPIC,
                rationale_ja="プロフィール入力完了に伴うスポット評価アンケート開始",
                used_deterministic_guard=True,
            )
            telemetry = LLMTelemetry(
                provider="deterministic_opening",
                model="spot-eval-v1",
                latency_ms=0,
            )
            self.repo.append_interviewer_turn(
                session_id=session_id,
                client_turn_id="sys-opening-q1",
                topic_code=first_topic.value,
                slot_focus=SlotFocus.INITIAL_TOPIC.value,
                question_text=opening_q,
                planner_decision=decision,
                telemetry=telemetry,
                new_session_state=SessionState.INTERVIEWING,
                new_turn_state=TurnState.AWAITING_RESPONDENT,
                active_topic_code=first_topic.value,
                topic_followup_count=0,
                working_memory=memory,
                reward_summary=reward,
            )

        return self.build_session_view(session_id)

    async def ensure_no_dangling_respondent_turn(self, session_id: str) -> Optional[TurnRecord]:
        """直近ターンが RESPONDENT のまま止まっている場合に、重複なく次 INTERVIEWER ターンを生成補完する."""
        srow, camp = self._load_session_and_campaign(session_id)
        s_state = SessionState(srow["state"])
        if s_state in (
            SessionState.CREATED,
            SessionState.CONSENTED,
            SessionState.PROFILING,
            SessionState.COMPLETED,
            SessionState.REWARD_CLAIMED,
            SessionState.INTAKE_SYNCED,
        ):
            return None

        turns = self.repo.list_turns(session_id)
        if not turns or turns[-1].role != "RESPONDENT":
            return None

        last_r_turn = turns[-1]
        return await self._generate_and_append_next_step(
            session_id=session_id,
            camp=camp,
            r_turn=last_r_turn,
            quick_action=None,
            detected_ambiguity=None,
        )

    async def submit_turn(self, session_id: str, req: TurnSubmitRequest) -> TurnSubmitResponse:
        srow, camp = self._load_session_and_campaign(session_id)
        turns_before = self.repo.list_turns(session_id)

        # 0. 最終完了ターンを含め、同一 client_turn_id が既に処理済なら100%冪等リプレイで即時返却
        for idx, existing_t in enumerate(turns_before):
            if existing_t.client_turn_id == req.client_turn_id and existing_t.role == "RESPONDENT":
                next_ai = next(
                    (t for t in turns_before[idx + 1 :] if t.role == "INTERVIEWER"),
                    None,
                )
                if next_ai is not None:
                    return TurnSubmitResponse(
                        idempotent_replay=True,
                        respondent_turn=existing_t,
                        interviewer_turn=next_ai,
                        session=self.build_session_view(session_id),
                    )
                # 回答は保存済みだがAI応答生成前に切断していたケース → AI生成のみ再開!
                recovered_ai = await self._generate_and_append_next_step(
                    session_id=session_id,
                    camp=camp,
                    r_turn=existing_t,
                    quick_action=req.quick_action,
                    detected_ambiguity=None,
                )
                return TurnSubmitResponse(
                    idempotent_replay=True,
                    respondent_turn=existing_t,
                    interviewer_turn=recovered_ai,
                    session=self.build_session_view(session_id),
                )

        current_state = SessionState(srow["state"])
        if current_state in (
            SessionState.COMPLETED,
            SessionState.REWARD_CLAIMED,
            SessionState.INTAKE_SYNCED,
        ):
            raise InterviewAppError(
                ErrorCode.SESSION_STATE_CONFLICT,
                "このインタビューはすでに完了しています。",
                status_code=409,
            )
        if current_state in (
            SessionState.CREATED,
            SessionState.CONSENTED,
            SessionState.PROFILING,
        ):
            raise InterviewAppError(
                ErrorCode.SESSION_STATE_CONFLICT,
                "先に同意およびプロフィールの登録を完了してください。",
                status_code=409,
            )

        raw_text = req.answer_text.strip()
        if not raw_text and req.map_pins:
            pin_summary = "、".join(
                p.label or f"({p.lat:.5f}, {p.lng:.5f})" for p in req.map_pins
            )
            raw_text = f"📍地図で{len(req.map_pins)}か所の場所を指定しました（{pin_summary}）"
        scrubbed_text, pii_masked = scrub_respondent_pii(raw_text)
        inj_flags = detect_prompt_injection(raw_text)
        memory = _parse_working_memory(srow.get("working_memory_json"))
        active_topic = str(srow["active_topic_code"])

        # 直前の回答者発話を取得（同一短文コピペ連打検知用）
        prev_resp_text = next(
            (t.raw_text for t in reversed(turns_before) if t.role == "RESPONDENT"),
            None,
        )

        # 無音・意味不明連打・回答拒否・イタズラ発話の多層ガード（Stage 1: 決定論0ms検知）
        invalid_kind = (
            classify_invalid_utterance(raw_text, inj_flags, previous_respondent_text=prev_resp_text)
            if (req.quick_action is None and not req.map_pins)
            else None
        )
        if invalid_kind is not None:
            invalid_mem = memory.model_copy(deep=True)
            invalid_mem.spam_or_empty_streak += 1
            invalid_mem.total_invalid_turns += 1
            should_terminate = (
                invalid_mem.spam_or_empty_streak >= 3
                or invalid_mem.total_invalid_turns >= 3
                or (invalid_kind == "PRANK_OR_ABUSIVE" and invalid_mem.total_invalid_turns >= 2)
            )
            if should_terminate:
                invalid_mem.disqualified_by_invalid = True

            r_turn, maybe_existing_ai, is_new = self.repo.commit_respondent_turn_idempotent(
                session_id=session_id,
                client_turn_id=req.client_turn_id,
                topic_code=active_topic,
                input_modality=req.input_modality,
                raw_text=raw_text,
                scrubbed_text=scrubbed_text,
                pii_masked=pii_masked,
                prompt_injection_flags=inj_flags,
                updated_memory=invalid_mem,
            )
            if not is_new and maybe_existing_ai is not None:
                return TurnSubmitResponse(
                    idempotent_replay=True,
                    respondent_turn=r_turn,
                    interviewer_turn=maybe_existing_ai,
                    session=self.build_session_view(session_id),
                )

            ai_guard_turn = await self._handle_invalid_turn_response(
                session_id=session_id,
                camp=camp,
                r_turn=r_turn,
                invalid_kind=invalid_kind,
                invalid_mem=invalid_mem,
                should_terminate=should_terminate,
            )
            return TurnSubmitResponse(
                idempotent_replay=False,
                respondent_turn=r_turn,
                interviewer_turn=ai_guard_turn,
                session=self.build_session_view(session_id),
            )

        # BONUS_OFFERED 状態でボタンではなくチャット送信された場合のデッドロック防止処理
        bonus_chat_decline = False
        bonus_chat_short_accept = False
        if current_state == SessionState.BONUS_OFFERED:
            lower_txt = scrubbed_text.lower()
            if req.quick_action == "FINISH_NOW" or any(w in lower_txt for w in _BONUS_DECLINE_WORDS):
                bonus_chat_decline = True
            else:
                self.repo.update_session_fields(
                    session_id,
                    {
                        "bonus_accepted": True,
                        "state": SessionState.BONUS_INTERVIEWING.value,
                        "active_topic_code": TopicCode.VARIATION_GAP.value,
                    },
                )
                active_topic = TopicCode.VARIATION_GAP.value
                if len(scrubbed_text) <= 12 and any(w in lower_txt for w in _BONUS_ACCEPT_SHORT_WORDS):
                    bonus_chat_short_accept = True

        if bonus_chat_decline or bonus_chat_short_accept:
            updated_memory = memory
            ambiguity = None
        else:
            updated_memory, ambiguity = analyze_turn_into_memory(
                topic_code=active_topic,
                scrubbed_text=scrubbed_text,
                memory=memory,
                area_brief=camp.area_brief,
                quick_action=req.quick_action,
                map_pin=req.map_pin,
                map_pins=req.map_pins,
            )

        # Phase 1: Save-First で回答者ターンを即座にコミット（以後どのような障害が起きても回答は絶対ロストしない）
        r_turn, maybe_existing_ai, is_new = self.repo.commit_respondent_turn_idempotent(
            session_id=session_id,
            client_turn_id=req.client_turn_id,
            topic_code=active_topic,
            input_modality=req.input_modality,
            raw_text=raw_text,
            scrubbed_text=scrubbed_text,
            pii_masked=pii_masked,
            prompt_injection_flags=inj_flags,
            updated_memory=updated_memory,
            map_pin=req.map_pin,
            map_pins=req.map_pins,
        )
        if not is_new and maybe_existing_ai is not None:
            return TurnSubmitResponse(
                idempotent_replay=True,
                respondent_turn=r_turn,
                interviewer_turn=maybe_existing_ai,
                session=self.build_session_view(session_id),
            )

        # BONUS_OFFERED でチャットから辞退された場合は即完了へ
        if bonus_chat_decline:
            closing_turn = await self._finalize_session(
                session_id=session_id,
                camp=camp,
                client_ai_id=f"ai-close-{r_turn.turn_id}",
            )
            return TurnSubmitResponse(
                idempotent_replay=False,
                respondent_turn=r_turn,
                interviewer_turn=closing_turn,
                session=self.build_session_view(session_id),
            )

        # BONUS_OFFERED で「お願いします」等の短文受諾だった場合は VARIATION_GAP 初回質問を出題
        if bonus_chat_short_accept:
            ai_turn = await self._emit_bonus_initial_question(
                session_id=session_id,
                camp=camp,
                client_ai_id=f"ai-bonus-{r_turn.turn_id}",
            )
            return TurnSubmitResponse(
                idempotent_replay=False,
                respondent_turn=r_turn,
                interviewer_turn=ai_turn,
                session=self.build_session_view(session_id),
            )

        # Phase 2: Planner & Multi-LLM (または完了処理)
        ai_turn = await self._generate_and_append_next_step(
            session_id=session_id,
            camp=camp,
            r_turn=r_turn,
            quick_action=req.quick_action,
            detected_ambiguity=ambiguity,
        )
        return TurnSubmitResponse(
            idempotent_replay=False,
            respondent_turn=r_turn,
            interviewer_turn=ai_turn,
            session=self.build_session_view(session_id),
        )

    async def _generate_and_append_next_step(
        self,
        session_id: str,
        camp: CampaignRecord,
        r_turn: TurnRecord,
        quick_action: Optional[str],
        detected_ambiguity: Optional[str],
    ) -> TurnRecord:
        srow = self.repo.get_session_raw(session_id)
        s_state = SessionState(srow["state"])
        resp_count = int(srow.get("respondent_turn_count") or 0)
        bonus_accepted = bool(srow.get("bonus_accepted"))
        followup_count = int(srow.get("topic_followup_count") or 0)
        active_topic_str = str(srow["active_topic_code"])
        memory = _parse_working_memory(srow.get("working_memory_json"))
        profile = self.repo.get_profile(session_id)

        hard_ceiling = (
            camp.interview_policy.hard_max_turns + camp.interview_policy.bonus_additional_turns + 1
        )

        # 明示終了ボタン・WRAPPING_UP後の最終回答・絶対上限到達は確実にセッション完了へ遷移させる
        if (
            quick_action == "FINISH_NOW"
            or s_state == SessionState.WRAPPING_UP
            or resp_count >= hard_ceiling
        ):
            is_bonus_topic = active_topic_str in (
                TopicCode.VARIATION_GAP.value,
                TopicCode.NEWCOMER_ADVICE.value,
            )
            if (
                quick_action != "FINISH_NOW"
                and active_topic_str != TopicCode.CLOSING.value
                and active_topic_str not in memory.covered_topics
            ) or (
                quick_action == "FINISH_NOW"
                and not is_bonus_topic
                and active_topic_str != TopicCode.CLOSING.value
                and active_topic_str not in memory.covered_topics
            ):
                memory.covered_topics.append(active_topic_str)
                self.repo.update_session_fields(
                    session_id,
                    {"working_memory_json": memory.model_dump(mode="json")},
                )
            return await self._finalize_session(
                session_id=session_id,
                camp=camp,
                client_ai_id=f"ai-close-{r_turn.turn_id}",
                closing_comment=(
                    r_turn.scrubbed_text
                    if (s_state == SessionState.WRAPPING_UP and quick_action != "FINISH_NOW")
                    else None
                ),
            )

        # 直前のAI質問を確認し、場所質問以外（使い分け・理由・時間帯等）に対してテキスト無しの地図ピンだけが送られた場合は、勝手に次の話題へ飛ばさず一言回答を促す
        all_turns_now = self.repo.list_turns(session_id)
        prev_ai_turn: Optional[TurnRecord] = None
        for idx_t, t_item in enumerate(all_turns_now):
            if t_item.turn_id == r_turn.turn_id:
                prev_ai_turn = next(
                    (x for x in reversed(all_turns_now[:idx_t]) if x.role == "INTERVIEWER"),
                    None,
                )
                break

        already_reasked = bool(
            prev_ai_turn
            and prev_ai_turn.planner_decision
            and "未回答確認" in (prev_ai_turn.planner_decision.rationale_ja or "")
        )
        is_auto_pin_only = r_turn.raw_text.startswith("📍地図で")
        prev_q_text = prev_ai_turn.scrubbed_text if prev_ai_turn else ""

        # 非場所質問（習い事傾向・時間帯・実体験確認など、またはオフライン決定論モード時の理由質問）へ文字ゼロの地図ピンだけが送られた場合は、勝手に次パートへ飛ばさず穏やかに一言回答を促す
        non_place_pin_only = (
            is_auto_pin_only
            and not quick_action
            and not already_reasked
            and prev_ai_turn is not None
            and (
                prev_ai_turn.slot_focus
                in (
                    SlotFocus.SCHOOL_TREND_DETAIL.value,
                    SlotFocus.WHEN_CONDITION.value,
                    SlotFocus.EXPERIENCE_PROVENANCE.value,
                )
                or (
                    not self.gateway._ordered_live_providers()
                    and prev_ai_turn.slot_focus
                    not in (
                        SlotFocus.WHERE_ANCHOR.value,
                        SlotFocus.INITIAL_TOPIC.value,
                        SlotFocus.SAFETY_SECURITY.value,
                    )
                    and not any(
                        cue in prev_q_text
                        for cue in ("場所", "どこ", "どのあたり", "どの辺り", "地図", "ピン", "道", "交差点")
                    )
                )
            )
        )
        if non_place_pin_only and prev_ai_turn is not None:
            reask_msg = (
                "ピンの位置を確認しました。ありがとうございます。"
                "あわせて先ほどお伺いした内容についても、言葉や🎤音声で一言教えていただけますか？（特になければ『特にない』でも大丈夫です）"
            )
            try:
                cur_t_enum = TopicCode(active_topic_str)
            except ValueError:
                cur_t_enum = TopicCode.DAILY_ANCHOR
            try:
                prev_sf_enum = SlotFocus(prev_ai_turn.slot_focus) if prev_ai_turn.slot_focus else SlotFocus.INITIAL_TOPIC
            except ValueError:
                prev_sf_enum = SlotFocus.INITIAL_TOPIC
            reask_dec = PlannerDecision(
                action="FOLLOWUP_CURRENT_TOPIC",
                target_topic=cur_t_enum,
                slot_focus=prev_sf_enum,
                rationale_ja="非場所質問に対するピン単独送信のため未回答確認",
                used_deterministic_guard=True,
            )
            existing_reward = _parse_reward_summary(srow.get("reward_summary_json"), camp.interview_policy)
            reask_reward = evaluate_transparent_reward(
                policy=camp.interview_policy,
                memory=memory,
                bonus_accepted=bonus_accepted,
                session_state=s_state,
                existing_reward=existing_reward,
                profile=profile,
                target_school_districts=camp.area_brief.target_school_districts,
            )
            return self.repo.append_interviewer_turn(
                session_id=session_id,
                client_turn_id=f"ai-pin-reask-{r_turn.turn_id}",
                topic_code=active_topic_str,
                slot_focus=prev_sf_enum.value,
                question_text=reask_msg,
                planner_decision=reask_dec,
                telemetry=LLMTelemetry(
                    provider="deterministic_guard",
                    model="pin-only-reask-v2",
                    latency_ms=0,
                ),
                new_session_state=s_state,
                new_turn_state=TurnState.AWAITING_RESPONDENT,
                active_topic_code=active_topic_str,
                topic_followup_count=followup_count,
                working_memory=memory,
                reward_summary=reask_reward,
            )

        # 対象エリア外・エリア非利用者の早期スクリーニング終了（例：「川崎在住」→「蒲田・梅屋敷で使う駅は？」→「つかわない」）
        norm_latest = re.sub(r"[\s。、！？!?]", "", r_turn.scrubbed_text)
        explicit_area_non_use = norm_latest in (
            "つかわない",
            "使わない",
            "使いません",
            "いかない",
            "行かない",
            "行きません",
            "住んでいない",
            "住んでません",
            "関係ない",
        )
        raw_p_zone = (profile.residence_zone or "").strip() if profile else ""
        is_q01_non_user = (
            not quick_action
            and resp_count <= 3
            and (memory.active_question_id or "Q01") == "Q01"
            and (not raw_p_zone or raw_p_zone.startswith("その他"))
            and len(memory.mentioned_places) == 0
            and explicit_area_non_use
            and ("駅" in prev_q_text or camp.area_name in prev_q_text)
        )
        resp_turns_only = [t for t in all_turns_now if t.role == "RESPONDENT"]
        all_blank_denials = (
            not quick_action
            and resp_count >= 6
            and memory.SubstantiveTurnCount == 0
            and len(memory.mentioned_places) == 0
            and len(resp_turns_only) >= 5
            and all(
                re.sub(r"[\s。、！？!?]", "", rt.scrubbed_text)
                in ("ない", "ないです", "なし", "行かない", "いかない", "使わない", "つかわない", "のらない", "乗らない", "いどうしない", "移動しない")
                for rt in resp_turns_only[-5:]
            )
        )
        if is_q01_non_user or all_blank_denials:
            return self._finalize_out_of_area_session(
                session_id=session_id,
                camp=camp,
                r_turn=r_turn,
                memory=memory,
            )
        # 回答者がどの質問ターンで📍地図ピンを送った場合でもアラートを出さず、そのままAI対話へ渡して「ピンの位置を確認しました。ありがとうございます。」と自然に受け止める


        # 12/8テスト：謝礼・所要時間の質問は、AIを待たずに答えて同じ質問を聞き直す（テーマは進めない）
        prev_was_offtrack_o = bool(
            prev_ai_turn
            and prev_ai_turn.planner_decision
            and V6_OFFTRACK_MARK in (prev_ai_turn.planner_decision.rationale_ja or "")
        )
        if (
            not quick_action
            and not prev_was_offtrack_o
            and s_state in (SessionState.INTERVIEWING, SessionState.BONUS_INTERVIEWING)
            and detect_interviewer_side_question(r_turn.scrubbed_text)
        ):
            _p, ot_dec, ot_mem, ot_msg = parse_and_apply_v5_theme_dialogue(
                raw_json={"answer_relevance": "QUESTION_TO_INTERVIEWER", "decision_type": "DEEP_DIVE_ONE_POINT", "message": ""},
                area_name=camp.area_name,
                profile=profile,
                memory=memory,
                active_topic_str=active_topic_str,
                topic_followup_count=followup_count,
                bonus_accepted=bonus_accepted,
                session_state=s_state,
                policy=camp.interview_policy,
                latest_respondent_text=r_turn.scrubbed_text,
                input_modality=r_turn.input_modality,
                prev_slot_focus=prev_ai_turn.slot_focus if prev_ai_turn else None,
                area_brief=camp.area_brief,
                all_turns=all_turns_now,
            )
            if ot_dec is not None and ot_msg:
                ot_mem = undo_substantive_count(ot_mem, r_turn.scrubbed_text)
                ot_reward = evaluate_transparent_reward(
                    policy=camp.interview_policy,
                    memory=ot_mem,
                    bonus_accepted=bonus_accepted,
                    session_state=s_state,
                    existing_reward=_parse_reward_summary(srow.get("reward_summary_json"), camp.interview_policy),
                    profile=profile,
                    target_school_districts=camp.area_brief.target_school_districts,
                )
                return self.repo.append_interviewer_turn(
                    session_id=session_id,
                    client_turn_id=f"ai-for-{r_turn.turn_id}",
                    topic_code=active_topic_str,
                    slot_focus=ot_dec.slot_focus.value,
                    question_text=ot_msg,
                    planner_decision=ot_dec,
                    telemetry=LLMTelemetry(provider="deterministic_guard", model="offtrack-reask-v1", latency_ms=0),
                    new_session_state=s_state,
                    new_turn_state=TurnState.AWAITING_RESPONDENT,
                    active_topic_code=active_topic_str,
                    topic_followup_count=followup_count,
                    working_memory=ot_mem,
                    reward_summary=ot_reward,
                )

        # =================================================================
        # v5 Primary Engine: 5大テーマ × 純粋な自由対話AI + 裏の進行マネージャー
        # 細かい質問台帳（Q01〜Q26）を完全廃止し、全会話履歴＋地域辞書＋1大テーマ集中で対話
        # =================================================================
        v3_succeeded = False
        decision: PlannerDecision
        planned_memory: SessionWorkingMemory
        final_question: str = ""
        telemetry: LLMTelemetry
        is_skip_angle = quick_action in ("SKIP_TOPIC", "NO_PARTICULAR_CHANGE")

        if (
            (not quick_action or is_skip_angle)
            and s_state in (SessionState.INTERVIEWING, SessionState.BONUS_INTERVIEWING)
            and self.gateway._ordered_live_providers()
        ):
            ext_place_notes: list[str] = []
            if not is_skip_angle:
                submitted_pins = (
                    list(r_turn.map_pins)
                    if r_turn.map_pins
                    else ([r_turn.map_pin] if r_turn.map_pin else [])
                )
                if submitted_pins:
                    pin_notes = await resolve_map_pins_context(
                        pins=submitted_pins,
                        area_brief=camp.area_brief,
                        allow_live_http=(self.gateway._transport is None),
                    )
                    ext_place_notes.extend(pin_notes)
                ctx_fac_match = re.search(r"『([^』]{2,32})』", prev_q_text)
                ctx_facility_name = ctx_fac_match.group(1).strip() if ctx_fac_match else ""
                sup_notes = await resolve_external_place_supplements(
                    latest_text=r_turn.scrubbed_text,
                    area_brief=camp.area_brief,
                    area_name=camp.area_name,
                    openai_api_key=self.gateway.openai_api_key,
                    allow_live_http=(self.gateway._transport is None),
                    context_facility_name=ctx_facility_name,
                )
                ext_place_notes.extend(sup_notes)
            v5_sys, v5_usr = build_v5_theme_dialogue_prompts(
                area_name=camp.area_name,
                area_brief=camp.area_brief,
                profile=profile,
                memory=memory,
                all_turns=all_turns_now,
                active_topic_str=active_topic_str,
                topic_followup_count=followup_count,
                bonus_accepted=bonus_accepted,
                policy=camp.interview_policy,
                input_modality=r_turn.input_modality,
                external_place_notes=ext_place_notes,
                skip_current_angle=is_skip_angle,
            )
            v5_res = await self.gateway.generate_structured_json(
                system_prompt=v5_sys,
                user_prompt=v5_usr,
                timeout_sec=self.gateway.turn_timeout,
            )
            if v5_res is not None:
                v5_json, v5_tel = v5_res
                v5_parsed, v5_dec, v5_mem, v5_msg = parse_and_apply_v5_theme_dialogue(
                    raw_json=v5_json,
                    area_name=camp.area_name,
                    profile=profile,
                    memory=memory,
                    active_topic_str=active_topic_str,
                    topic_followup_count=followup_count,
                    bonus_accepted=bonus_accepted,
                    session_state=s_state,
                    policy=camp.interview_policy,
                    latest_respondent_text=r_turn.scrubbed_text,
                    input_modality=r_turn.input_modality,
                    prev_slot_focus=prev_ai_turn.slot_focus if prev_ai_turn else None,
                    area_brief=camp.area_brief,
                    all_turns=all_turns_now,
                )
                if not is_skip_angle and v5_parsed.decision_type == "DISQUALIFY_OUT_OF_AREA":
                    return self._finalize_out_of_area_session(
                        session_id=session_id,
                        camp=camp,
                        r_turn=r_turn,
                        memory=memory,
                    )
                if not is_skip_angle and v5_parsed.decision_type == "INVALID_INPUT":
                    reverted_mem = memory.model_copy(deep=True)
                    if reverted_mem.SubstantiveTurnCount > 0:
                        reverted_mem.SubstantiveTurnCount = max(
                            0, reverted_mem.SubstantiveTurnCount - 1
                        )
                    reverted_mem.spam_or_empty_streak += 1
                    reverted_mem.total_invalid_turns += 1
                    should_term_v5 = (
                        reverted_mem.spam_or_empty_streak >= 2
                        or reverted_mem.total_invalid_turns >= 2
                    )
                    if should_term_v5:
                        reverted_mem.disqualified_by_invalid = True
                    return await self._handle_invalid_turn_response(
                        session_id=session_id,
                        camp=camp,
                        r_turn=r_turn,
                        invalid_kind="PRANK_OR_ABUSIVE",
                        invalid_mem=reverted_mem,
                        should_terminate=should_term_v5,
                    )
                if v5_dec is not None and v5_msg:
                    decision = v5_dec
                    planned_memory = v5_mem
                    final_question = v5_msg
                    telemetry = LLMTelemetry(
                        provider=v5_tel.provider,
                        model=f"{v5_tel.model} (v5-free-dialogue)",
                        latency_ms=v5_tel.latency_ms,
                        prompt_tokens=v5_tel.prompt_tokens,
                        completion_tokens=v5_tel.completion_tokens,
                        fallback_triggered=v5_tel.fallback_triggered,
                        primary_failure_code=v5_tel.primary_failure_code,
                    )
                    v3_succeeded = True

        # =================================================================
        # オフライン時の「スキップ」操作フォールバック（次の大テーマへスムーズに進行）
        # =================================================================
        if (
            not v3_succeeded
            and is_skip_angle
            and s_state in (SessionState.INTERVIEWING, SessionState.BONUS_INTERVIEWING)
        ):
            mem_skip = memory.model_copy(deep=True)
            mem_skip.ui_choice_chips = []
            mem_skip.ai_suggest_map_pin = False
            if active_topic_str not in mem_skip.skipped_topics and active_topic_str not in mem_skip.covered_topics:
                mem_skip.skipped_topics.append(active_topic_str)
            core_seq_skip = get_core_topic_sequence(profile, camp.interview_policy)
            done_skip = set(mem_skip.covered_topics) | set(mem_skip.skipped_topics)
            rem_topics_skip = [t for t in core_seq_skip if t.value not in done_skip]
            if rem_topics_skip:
                nxt_topic = rem_topics_skip[0]
                nxt_title = describe_v5_big_theme(nxt_topic, profile, camp.interview_policy)[0]
                decision = PlannerDecision(
                    action="ADVANCE_NEXT_TOPIC",
                    target_topic=nxt_topic,
                    slot_focus=SlotFocus.INITIAL_TOPIC,
                    rationale_ja=f"スキップ操作により次の大テーマ『{nxt_title}』へ進行",
                    used_deterministic_guard=True,
                )
                fallback_skip_q = build_deterministic_question(
                    area_name=camp.area_name,
                    decision=decision,
                    profile=profile,
                    memory=mem_skip,
                )
                final_question = "承知しました！" + replace_ambiguous_pronouns_with_concrete_places(
                    fallback_skip_q, mem_skip, nxt_topic.value
                )
                mem_skip.answer_hint = "\n".join(v6_entrance_hint_items(nxt_topic, profile))
                planned_memory = mem_skip
                telemetry = LLMTelemetry(
                    provider="deterministic_skip_theme",
                    model="v5-theme-skip",
                    latency_ms=0,
                )
                v3_succeeded = True

        # =================================================================
        # Deterministic Safety Fallback（オフライン時・全プロバイダ同時障害時）
        # =================================================================
        if not v3_succeeded:
            memory_det = memory.model_copy(deep=True)
            memory_det.ui_choice_chips = []
            memory_det.ai_suggest_map_pin = False
            decision, planned_memory = plan_next_step(
                session_state=s_state,
                active_topic_str=active_topic_str,
                topic_followup_count=followup_count,
                respondent_turn_count=resp_count,
                bonus_accepted=bonus_accepted,
                policy=camp.interview_policy,
                profile=profile,
                memory=memory_det,
                latest_text=r_turn.scrubbed_text,
                detected_ambiguity=detected_ambiguity,
                quick_action=quick_action,
                prev_slot_focus=prev_ai_turn.slot_focus if prev_ai_turn else None,
                area_brief=camp.area_brief,
            )
            fallback_q = build_deterministic_question(
                area_name=camp.area_name,
                decision=decision,
                profile=profile,
                memory=planned_memory,
            )
            final_question = replace_ambiguous_pronouns_with_concrete_places(
                fallback_q, planned_memory, decision.target_topic.value
            )
            telemetry = LLMTelemetry(
                provider="deterministic_fallback",
                model="controller-safe-template-v3",
                latency_ms=0,
            )
            planned_memory.answer_hint = "\n".join(
                v6_entrance_hint_items(decision.target_topic, profile)
                if decision.action == "ADVANCE_NEXT_TOPIC"
                else (V6_CLOSING_HINT_ITEMS if decision.action == "WRAP_UP_INTERVIEW" else V6_GENERIC_HINT_ITEMS)
            )

        if decision.action == "FOLLOWUP_CURRENT_TOPIC":
            next_state = (
                SessionState.BONUS_INTERVIEWING if bonus_accepted else SessionState.INTERVIEWING
            )
            # 場所確認（WHERE_ANCHOR）は深掘り枠を消費しない（質問設計v6：場所の特定は往復数に数えない）。
            # ただし3回連続の場所確認からは加算して、無限ループを確実に防止
            prev_two_where = False
            if prev_ai_turn is not None and prev_ai_turn.slot_focus == SlotFocus.WHERE_ANCHOR.value:
                ai_hist = [t for t in all_turns_now if str(getattr(t.role, "value", t.role)) == "INTERVIEWER"]
                prev_two_where = len(ai_hist) >= 2 and ai_hist[-2].slot_focus == SlotFocus.WHERE_ANCHOR.value
            is_first_where_anchor = (
                v3_succeeded
                and decision.slot_focus == SlotFocus.WHERE_ANCHOR
                and not prev_two_where
            )
            next_followup_count = followup_count if is_first_where_anchor else followup_count + 1
            if V6_OFFTRACK_MARK in (decision.rationale_ja or ""):
                # 答えになっていない回答の聞き直しは、往復数にも謝礼の回答数にも数えない
                next_followup_count = followup_count
                planned_memory = undo_substantive_count(planned_memory, r_turn.scrubbed_text)
            next_active_topic = decision.target_topic.value
        elif decision.action == "ADVANCE_NEXT_TOPIC":
            next_state = (
                SessionState.BONUS_INTERVIEWING if bonus_accepted else SessionState.INTERVIEWING
            )
            next_followup_count = 0
            next_active_topic = decision.target_topic.value
        elif decision.action == "OFFER_BONUS_STAGE":
            next_state = SessionState.BONUS_OFFERED
            next_followup_count = 0
            next_active_topic = TopicCode.VARIATION_GAP.value
        else:
            next_state = SessionState.WRAPPING_UP
            next_followup_count = 0
            next_active_topic = TopicCode.CLOSING.value

        existing_reward = _parse_reward_summary(srow.get("reward_summary_json"), camp.interview_policy)
        updated_reward = evaluate_transparent_reward(
            policy=camp.interview_policy,
            memory=planned_memory,
            bonus_accepted=bonus_accepted,
            session_state=next_state,
            existing_reward=existing_reward,
            profile=profile,
            target_school_districts=camp.area_brief.target_school_districts,
        )

        # 12/8夜：入口の質問の後のガイド（箇条書き）は、質問と合わず画面も狭くなるため表示しない

        self.gateway.prewarm_mascot_speech_background(final_question)

        return self.repo.append_interviewer_turn(
            session_id=session_id,
            client_turn_id=f"ai-for-{r_turn.turn_id}",
            topic_code=decision.target_topic.value,
            slot_focus=decision.slot_focus.value,
            question_text=final_question,
            planner_decision=decision,
            telemetry=telemetry,
            new_session_state=next_state,
            new_turn_state=TurnState.AWAITING_RESPONDENT,
            active_topic_code=next_active_topic,
            topic_followup_count=next_followup_count,
            working_memory=planned_memory,
            reward_summary=updated_reward,
        )

    async def _emit_bonus_initial_question(
        self,
        session_id: str,
        camp: CampaignRecord,
        client_ai_id: str,
    ) -> TurnRecord:
        srow = self.repo.get_session_raw(session_id)
        profile = self.repo.get_profile(session_id)
        memory = _parse_working_memory(srow.get("working_memory_json"))
        memory.active_question_id = ""
        memory.input_ui_mode = "TEXT_OR_VOICE"
        init_key = f"{TopicCode.VARIATION_GAP.value}:{SlotFocus.INITIAL_TOPIC.value}"
        if init_key not in memory.asked_slot_keys:
            memory.asked_slot_keys.append(init_key)

        decision = PlannerDecision(
            action="ADVANCE_NEXT_TOPIC",
            target_topic=TopicCode.VARIATION_GAP,
            slot_focus=SlotFocus.INITIAL_TOPIC,
            rationale_ja="ボーナス深掘りステージ受諾に伴う対話開始 [大テーマ：イメージとのギャップ・変化]",
            used_deterministic_guard=True,
        )
        fallback_q = build_deterministic_question(
            area_name=camp.area_name,
            decision=decision,
            profile=profile,
            memory=memory,
        )
        telemetry = LLMTelemetry(
            provider="deterministic_bonus_opening",
            model="bonus-opening-template-v2",
            latency_ms=0,
        )
        final_q = fallback_q
        existing_reward = _parse_reward_summary(srow.get("reward_summary_json"), camp.interview_policy)
        reward = evaluate_transparent_reward(
            policy=camp.interview_policy,
            memory=memory,
            bonus_accepted=True,
            session_state=SessionState.BONUS_INTERVIEWING,
            existing_reward=existing_reward,
            profile=profile,
            target_school_districts=camp.area_brief.target_school_districts,
        )
        return self.repo.append_interviewer_turn(
            session_id=session_id,
            client_turn_id=client_ai_id,
            topic_code=TopicCode.VARIATION_GAP.value,
            slot_focus=SlotFocus.INITIAL_TOPIC.value,
            question_text=final_q,
            planner_decision=decision,
            telemetry=telemetry,
            new_session_state=SessionState.BONUS_INTERVIEWING,
            new_turn_state=TurnState.AWAITING_RESPONDENT,
            active_topic_code=TopicCode.VARIATION_GAP.value,
            topic_followup_count=0,
            working_memory=memory,
            reward_summary=reward,
        )

    async def decide_bonus(self, session_id: str, accept_bonus: bool) -> SessionView:
        srow, camp = self._load_session_and_campaign(session_id)
        current_state = SessionState(srow["state"])

        if accept_bonus and current_state == SessionState.BONUS_INTERVIEWING:
            return self.build_session_view(session_id)
        if not accept_bonus and current_state in (
            SessionState.COMPLETED,
            SessionState.REWARD_CLAIMED,
            SessionState.INTAKE_SYNCED,
        ):
            return self.build_session_view(session_id)

        if current_state not in (
            SessionState.BONUS_OFFERED,
            SessionState.INTERVIEWING,
            SessionState.WRAPPING_UP,
        ):
            raise InterviewAppError(
                ErrorCode.SESSION_STATE_CONFLICT,
                "現在はボーナス選択のタイミングではありません。",
                status_code=409,
            )

        if accept_bonus:
            self.repo.update_session_fields(session_id, {"bonus_accepted": True})
            await self._emit_bonus_initial_question(
                session_id=session_id,
                camp=camp,
                client_ai_id="sys-bonus-accepted-q1",
            )
            return self.build_session_view(session_id)

        await self._finalize_session(
            session_id=session_id,
            camp=camp,
            client_ai_id="sys-bonus-declined-close",
        )
        return self.build_session_view(session_id)

    async def _closing_reply_for_comment(self, comment: str, camp: CampaignRecord) -> str:
        """最後の一言への返事（質問には答え、感想には内容に触れてお礼を言う）。失敗時は短い定型文."""
        text = (comment or "").strip()
        core = re.sub(r"[\s。、！？!?]", "", text)
        if not core or core in ("特にない", "特にないです", "ないです", "ない", "なし", "大丈夫です", "以上です", "特になし"):
            return ""
        side = detect_interviewer_side_question(text)
        if side == "REWARD":
            return "ご質問ありがとうございます。謝礼は、このあと表示される画面でメールアドレスをご入力いただくと、1週間ほどでデジタルギフトをお送りします。"
        if side:
            return v6_faq_answer(side, camp.interview_policy)
        if not self.gateway._ordered_live_providers():
            return "最後のひとことも、ありがとうございます。"
        sys_p = (
            "あなたは地域の暮らしインタビューを終えたばかりの、丁寧なインタビュアーです。"
            "回答者が最後に一言を書いてくれました。それに1〜2文で返事をしてください。"
            "質問されていたら、分かる範囲で短く答える（謝礼は『最後まで完了した方に、メールでデジタルギフトを1週間ほどでお送りします』）。"
            "分からないことは『担当者に確認します』とせず『お問い合わせ先までご連絡ください』とする。"
            "新しい質問はしない。インタビューの続きもしない。お礼の決まり文句（本日はありがとうございました等）は書かない。"
            '出力はJSONのみ：{"reply": "返事"}'
        )
        usr_p = f"回答者の最後の一言：{wrap_untrusted_respondent_text(text)}"
        try:
            res = await self.gateway.generate_structured_json(system_prompt=sys_p, user_prompt=usr_p, timeout_sec=15)
        except Exception:  # noqa: BLE001
            res = None
        if res is not None:
            reply = str((res[0] or {}).get("reply") or "").strip()
            reply = re.sub(r"[？?]", "。", reply)[:160]
            if reply:
                return reply
        return "最後のひとことも、ありがとうございます。"

    async def _finalize_session(
        self,
        session_id: str,
        camp: CampaignRecord,
        client_ai_id: str,
        closing_comment: Optional[str] = None,
    ) -> TurnRecord:
        srow = self.repo.get_session_raw(session_id)
        profile = self.repo.get_profile(session_id)
        memory = _parse_working_memory(srow.get("working_memory_json"))
        bonus_accepted = bool(srow.get("bonus_accepted"))
        existing_reward = _parse_reward_summary(srow.get("reward_summary_json"), camp.interview_policy)

        final_reward = evaluate_transparent_reward(
            policy=camp.interview_policy,
            memory=memory,
            bonus_accepted=bonus_accepted,
            session_state=SessionState.COMPLETED,
            existing_reward=existing_reward,
            profile=profile,
            target_school_districts=camp.area_brief.target_school_districts,
        )
        closing_msg = (
            f"本日は{camp.area_name}での暮らしについて貴重なお話を聞かせていただき、本当にありがとうございました！"
            "いただいた声は個人を特定しない形で地域の魅力・課題整理に大切に活用いたします。"
        )
        if closing_comment:
            comment_reply = await self._closing_reply_for_comment(closing_comment, camp)
            if comment_reply:
                closing_msg = comment_reply + closing_msg
        decision = PlannerDecision(
            action="WRAP_UP_INTERVIEW",
            target_topic=TopicCode.CLOSING,
            slot_focus=SlotFocus.WRAPUP_CHECK,
            rationale_ja="インタビュー完了確定および謝礼算定完了",
            used_deterministic_guard=True,
        )
        telemetry = LLMTelemetry(
            provider="deterministic_closing",
            model="closing-template-v2",
            latency_ms=0,
        )
        completed_at = utc_now_iso()
        closing_turn = self.repo.append_interviewer_turn(
            session_id=session_id,
            client_turn_id=client_ai_id,
            topic_code=TopicCode.CLOSING.value,
            slot_focus=SlotFocus.WRAPUP_CHECK.value,
            question_text=closing_msg,
            planner_decision=decision,
            telemetry=telemetry,
            new_session_state=SessionState.COMPLETED,
            new_turn_state=TurnState.SESSION_COMPLETED,
            active_topic_code=TopicCode.CLOSING.value,
            topic_followup_count=0,
            working_memory=memory,
            reward_summary=final_reward,
            completed_at=completed_at,
        )

        # エピソード抽出と Outbox 起票は万が一例外が出ても回答者の完了画面を絶対に壊さない
        try:
            turns = self.repo.list_turns(session_id)
            profile = self.repo.get_profile(session_id)
            episodes = await extract_episodes_for_session(
                session_id=session_id,
                area_name=camp.area_name,
                area_brief=camp.area_brief,
                profile=profile,
                turns=turns,
                gateway=self.gateway,
            )
            saved_episodes = self.repo.replace_session_episodes(session_id, episodes)
            refreshed_srow = self.repo.get_session_raw(session_id)
            self.intake_service.enqueue_completed_session(
                session_raw=refreshed_srow,
                campaign=camp,
                profile=profile,
                turns=turns,
                episodes=saved_episodes,
            )
        except Exception as exc:
            logger.exception("Post-completion extraction/outbox warning session=%s: %s", session_id, exc)

        return closing_turn

    def _finalize_out_of_area_session(
        self,
        session_id: str,
        camp: CampaignRecord,
        r_turn: TurnRecord,
        memory: SessionWorkingMemory,
    ) -> TurnRecord:
        srow = self.repo.get_session_raw(session_id)
        profile = self.repo.get_profile(session_id)
        existing_reward = _parse_reward_summary(srow.get("reward_summary_json"), camp.interview_policy)
        out_mem = memory.model_copy(deep=True)
        out_mem.disqualified_out_of_area = True
        out_reward = evaluate_transparent_reward(
            policy=camp.interview_policy,
            memory=out_mem,
            bonus_accepted=bool(srow.get("bonus_accepted")),
            session_state=SessionState.COMPLETED,
            existing_reward=existing_reward,
            profile=profile,
            target_school_districts=camp.area_brief.target_school_districts,
        )
        out_msg = (
            f"ご回答ありがとうございます。今回のインタビューは『{camp.area_name}』にお住まい、"
            "または普段このエリアをご利用の方を対象としておりますため、誠に恐れ入りますが対象外につきここでインタビューを終了いたします（謝礼進呈の対象外となります）。"
        )
        decision = PlannerDecision(
            action="WRAP_UP_INTERVIEW",
            target_topic=TopicCode.CLOSING,
            slot_focus=SlotFocus.WRAPUP_CHECK,
            rationale_ja="対象エリア外・エリア非利用が確認されたためスクリーニング終了",
            used_deterministic_guard=True,
        )
        return self.repo.append_interviewer_turn(
            session_id=session_id,
            client_turn_id=f"ai-outofarea-{r_turn.turn_id}",
            topic_code=TopicCode.CLOSING.value,
            slot_focus=SlotFocus.WRAPUP_CHECK.value,
            question_text=out_msg,
            planner_decision=decision,
            telemetry=LLMTelemetry(
                provider="deterministic_guard",
                model="out-of-area-exit-v1",
                latency_ms=0,
            ),
            new_session_state=SessionState.COMPLETED,
            new_turn_state=TurnState.SESSION_COMPLETED,
            active_topic_code=TopicCode.CLOSING.value,
            topic_followup_count=0,
            working_memory=out_mem,
            reward_summary=out_reward,
            completed_at=utc_now_iso(),
        )

    async def _handle_invalid_turn_response(
        self,
        session_id: str,
        camp: CampaignRecord,
        r_turn: TurnRecord,
        invalid_kind: str,
        invalid_mem: SessionWorkingMemory,
        should_terminate: bool,
    ) -> TurnRecord:
        srow = self.repo.get_session_raw(session_id)
        profile = self.repo.get_profile(session_id)
        existing_reward = _parse_reward_summary(srow.get("reward_summary_json"), camp.interview_policy)
        active_topic_str = str(srow["active_topic_code"])
        followup_cnt = int(srow.get("topic_followup_count") or 0)
        current_state = SessionState(srow["state"])

        if should_terminate:
            disq_reward = evaluate_transparent_reward(
                policy=camp.interview_policy,
                memory=invalid_mem,
                bonus_accepted=bool(srow.get("bonus_accepted")),
                session_state=SessionState.COMPLETED,
                existing_reward=existing_reward,
                profile=profile,
                target_school_districts=camp.area_brief.target_school_districts,
            )
            term_msg = (
                "有効なご回答が確認できなかったため、ここでインタビューを終了いたします。"
                "誠に恐れ入りますが、今回のセッションは謝礼進呈の対象外となります。ご了承ください。"
            )
            decision = PlannerDecision(
                action="WRAP_UP_INTERVIEW",
                target_topic=TopicCode.CLOSING,
                slot_focus=SlotFocus.WRAPUP_CHECK,
                rationale_ja=f"無効回答上限到達（{invalid_kind}）により自動打ち切り終了・謝礼対象外確定",
                used_deterministic_guard=True,
            )
            telemetry = LLMTelemetry(
                provider="invalid_input_guard",
                model=f"terminate-{invalid_kind.lower()}",
                latency_ms=0,
            )
            return self.repo.append_interviewer_turn(
                session_id=session_id,
                client_turn_id=f"ai-invalid-term-{r_turn.turn_id}",
                topic_code=TopicCode.CLOSING.value,
                slot_focus=SlotFocus.WRAPUP_CHECK.value,
                question_text=term_msg,
                planner_decision=decision,
                telemetry=telemetry,
                new_session_state=SessionState.COMPLETED,
                new_turn_state=TurnState.SESSION_COMPLETED,
                active_topic_code=TopicCode.CLOSING.value,
                topic_followup_count=0,
                working_memory=invalid_mem,
                reward_summary=disq_reward,
                completed_at=utc_now_iso(),
            )

        try:
            t_enum = TopicCode(active_topic_str)
            topic_label = get_topic_label_ja(t_enum, profile)
        except ValueError:
            t_enum = TopicCode.DAILY_ANCHOR
            topic_label = "普段の暮らし"

        max_allowed = 2 if invalid_kind == "PRANK_OR_ABUSIVE" else 3
        used_strikes = max(invalid_mem.spam_or_empty_streak, invalid_mem.total_invalid_turns)
        remaining_strikes = max(1, max_allowed - used_strikes)

        if invalid_kind == "SILENT_OR_EMPTY" and used_strikes == 1:
            reprompt_msg = (
                "うまく聞き取れなかったか、文字が途切れてしまったようです。"
                f"「{topic_label}」について、普段お使いの場所や感じていることをもう一度お話し（または入力）いただけますか？"
                "（思い当たらない場合は下の『この質問をスキップ』もご利用いただけます）"
            )
        elif invalid_kind == "PRANK_OR_ABUSIVE":
            reprompt_msg = (
                f"⚠️ 不適切な言葉または確認できない表現が含まれていたため、ご回答を記録できませんでした（最終確認：残り{remaining_strikes}回）。"
                "次回も有効なご回答が確認できない場合は自動終了となり、謝礼の対象外となります。"
                f"恐れ入りますが、穏やかな言葉遣いでもう一度「{topic_label}」について教えていただけますか？"
                "（思い当たらない場合は下の『この質問をスキップ』を押してください）"
            )
        elif remaining_strikes >= 2:
            reprompt_msg = (
                f"すみません、文字が短すぎるか読み取れない形式だったため確認できませんでした。「{topic_label}」について、実際のご体験を一言教えていただけますか？"
                f"（※読み取れない入力があと{remaining_strikes}回続くと自動終了となりますのでご注意ください）"
            )
        else:
            reprompt_msg = (
                f"⚠️ 文字が読み取れずご回答を確認できませんでした（最終確認：残り1回）。"
                "次回も有効なご回答が確認できない場合はインタビューを自動終了し、謝礼の対象外となります。"
                f"「{topic_label}」についてお聞かせください（思い当たらない場合は下の『この質問をスキップ』を押してください）。"
            )

        updated_reward = evaluate_transparent_reward(
            policy=camp.interview_policy,
            memory=invalid_mem,
            bonus_accepted=bool(srow.get("bonus_accepted")),
            session_state=current_state,
            existing_reward=existing_reward,
            profile=profile,
            target_school_districts=camp.area_brief.target_school_districts,
        )
        decision = PlannerDecision(
            action="FOLLOWUP_CURRENT_TOPIC",
            target_topic=t_enum,
            slot_focus=SlotFocus.INITIAL_TOPIC,
            rationale_ja=f"無効回答検知（{invalid_kind}, 連続{invalid_mem.spam_or_empty_streak}回）のためターンを進めず再入力案内",
            used_deterministic_guard=True,
        )
        telemetry = LLMTelemetry(
            provider="invalid_input_guard",
            model=f"reprompt-{invalid_kind.lower()}",
            latency_ms=0,
        )
        return self.repo.append_interviewer_turn(
            session_id=session_id,
            client_turn_id=f"ai-invalid-reprompt-{r_turn.turn_id}",
            topic_code=active_topic_str,
            slot_focus=SlotFocus.INITIAL_TOPIC.value,
            question_text=reprompt_msg,
            planner_decision=decision,
            telemetry=telemetry,
            new_session_state=current_state,
            new_turn_state=TurnState.AWAITING_RESPONDENT,
            active_topic_code=active_topic_str,
            topic_followup_count=followup_cnt,
            working_memory=invalid_mem,
            reward_summary=updated_reward,
        )

    async def transcribe_voice(
        self,
        session_id: str,
        audio_bytes: bytes,
        filename: str,
        mime_type: str,
    ) -> Tuple[str, str]:
        _, camp = self._load_session_and_campaign(session_id)
        vocab_terms = [camp.area_name, *camp.area_brief.stations[:5]]
        for pl in camp.area_brief.known_places[:6]:
            vocab_terms.append(pl.name)
            vocab_terms.extend(pl.aliases[:2])
        hint = "、".join(dict.fromkeys(t for t in vocab_terms if t))
        return await self.gateway.transcribe_audio(
            audio_bytes=audio_bytes,
            filename=filename,
            mime_type=mime_type,
            area_vocabulary_hint=hint,
        )

    def claim_reward(self, session_id: str, req: RewardClaimRequest) -> SessionView:
        email = (req.contact_email or "").strip()
        if not _SIMPLE_EMAIL_RE.match(email):
            raise InterviewAppError(
                ErrorCode.VALIDATION_ERROR,
                "有効なメールアドレス形式で入力してください。",
                status_code=400,
            )

        srow, camp = self._load_session_and_campaign(session_id)
        s_state = SessionState(srow["state"])
        if s_state not in (
            SessionState.COMPLETED,
            SessionState.REWARD_CLAIMED,
            SessionState.INTAKE_SYNCED,
        ):
            raise InterviewAppError(
                ErrorCode.SESSION_STATE_CONFLICT,
                "謝礼のお手続きはインタビュー完了後に行えます。",
                status_code=409,
            )

        profile = self.repo.get_profile(session_id)
        memory = _parse_working_memory(srow.get("working_memory_json"))
        existing_reward = _parse_reward_summary(srow.get("reward_summary_json"), camp.interview_policy)
        evaluated = evaluate_transparent_reward(
            policy=camp.interview_policy,
            memory=memory,
            bonus_accepted=bool(srow.get("bonus_accepted")),
            session_state=s_state,
            existing_reward=existing_reward,
            profile=profile,
            target_school_districts=camp.area_brief.target_school_districts,
        )
        if not evaluated.eligible or evaluated.reward_tier == "NONE":
            raise InterviewAppError(
                ErrorCode.SESSION_STATE_CONFLICT,
                "このセッションは謝礼対象条件を満たしていません。",
                status_code=400,
            )

        opted_followup = bool(req.opt_in_followup_interview and evaluated.followup_interview_eligible)
        chosen_format = (req.followup_preferred_format or "").strip()[:80] if opted_followup else None
        sched_note = (req.followup_schedule_note or "").strip()[:200]
        base_note = (req.delivery_note or "").strip()
        if opted_followup:
            followup_tag = (
                f"[個別インタビュー希望({evaluated.followup_interview_incentive_yen}円): "
                f"形式={chosen_format or '未指定'} / 都合={sched_note or '未記入'}]"
            )
            combined_vault_note = f"{followup_tag} {base_note}".strip()
        else:
            combined_vault_note = base_note

        # 謝礼は「1つのメールアドレスにつき1キャンペーン1回まで」（12/8 決定）。
        # 謝礼の保管庫に書く前に、メールアドレスを原子的に押さえる（同時申請のすり抜けを防ぐ・12/9 監査）
        used_by = self.repo.reserve_reward_email(camp.campaign_id, email, session_id)
        if used_by:
            raise InterviewAppError(
                ErrorCode.SESSION_STATE_CONFLICT,
                "このメールアドレスでは、すでに謝礼のお手続きが完了しています（謝礼はお一人様1回までです）。",
                status_code=409,
            )

        receipt_id = self.repo.submit_isolated_reward_claim(
            session_id=session_id,
            campaign_id=camp.campaign_id,
            anonymous_respondent_id=str(srow["anonymous_respondent_id"]),
            contact_email=email,
            delivery_note=combined_vault_note,
            reward_tier=evaluated.reward_tier,
            reward_amount_yen=evaluated.earned_amount_yen,
        )
        updated_reward = evaluated.model_copy(
            update={
                "vault_claim_submitted": True,
                "vault_receipt_id": receipt_id,
                "followup_interview_opt_in": opted_followup,
                "followup_preferred_format": chosen_format,
            }
        )
        next_state = (
            SessionState.INTAKE_SYNCED
            if s_state == SessionState.INTAKE_SYNCED
            else SessionState.REWARD_CLAIMED
        )
        self.repo.update_session_fields(
            session_id,
            {
                "state": next_state.value,
                "reward_summary_json": updated_reward.model_dump(mode="json"),
            },
        )
        # 追加面談の希望などが変わったので、シートに「完了」で書き出し済みでも次の定期処理で書き直す（12/9 監査）
        self.repo.mark_sheet_export_stale(session_id)
        return self.build_session_view(session_id)


orchestrator = InterviewOrchestrator()
