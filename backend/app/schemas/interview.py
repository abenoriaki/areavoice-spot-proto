from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field, model_validator

from app.services.interview_playbook import InterviewPlaybookConfig


class SessionState(str, Enum):
    CREATED = "CREATED"
    CONSENTED = "CONSENTED"
    PROFILING = "PROFILING"
    INTERVIEWING = "INTERVIEWING"
    BONUS_OFFERED = "BONUS_OFFERED"
    BONUS_INTERVIEWING = "BONUS_INTERVIEWING"
    WRAPPING_UP = "WRAPPING_UP"
    PAUSED = "PAUSED"
    COMPLETED = "COMPLETED"
    REWARD_CLAIMED = "REWARD_CLAIMED"
    INTAKE_SYNCED = "INTAKE_SYNCED"


class TurnState(str, Enum):
    IDLE = "IDLE"
    AWAITING_RESPONDENT = "AWAITING_RESPONDENT"
    ANSWER_COMMITTED = "ANSWER_COMMITTED"
    PLANNING_NEXT = "PLANNING_NEXT"
    AI_RETRYABLE_ERROR = "AI_RETRYABLE_ERROR"
    SESSION_COMPLETED = "SESSION_COMPLETED"


class TopicCode(str, Enum):
    DAILY_ANCHOR = "DAILY_ANCHOR"
    SHOPPING_ERRANDS = "SHOPPING_ERRANDS"
    MOBILITY_TIME = "MOBILITY_TIME"
    CHILDCARE_PARKS_DINING = "CHILDCARE_PARKS_DINING"
    SCHOOL_EDUCATION = "SCHOOL_EDUCATION"
    FAMILY_OR_LEISURE = "FAMILY_OR_LEISURE"
    MEDICAL_CLINICS = "MEDICAL_CLINICS"
    CULTURE_NATURE_SPOTS = "CULTURE_NATURE_SPOTS"
    # 2026-12-08 質問設計v6: 移動・通勤・安心感を3つに分割、学校と習い事を分割
    SAFETY_DISASTER = "SAFETY_DISASTER"  # 生活環境（安全・防犯・防災）
    TOWN_CHARACTER = "TOWN_CHARACTER"  # 街がら（街の雰囲気）
    COMMUTE = "COMMUTE"  # 通勤（勤務している人のみ）
    LESSONS_CRAM = "LESSONS_CRAM"  # 習い事・塾（子どもあり）
    SEASON_NATURE = "SEASON_NATURE"  # 季節・自然（12/8 歴史・文化と分割）
    LOCAL_CHALLENGES_NEEDS = "LOCAL_CHALLENGES_NEEDS"
    HOUSING_AND_RELOCATION = "HOUSING_AND_RELOCATION"
    VARIATION_GAP = "VARIATION_GAP"
    NEWCOMER_ADVICE = "NEWCOMER_ADVICE"
    CLOSING = "CLOSING"


class SlotFocus(str, Enum):
    INITIAL_TOPIC = "INITIAL_TOPIC"
    WHERE_ANCHOR = "WHERE_ANCHOR"
    MULTI_PLACE_COMPARE = "MULTI_PLACE_COMPARE"
    WHEN_CONDITION = "WHEN_CONDITION"
    BEHAVIOR_ACTION = "BEHAVIOR_ACTION"
    FEELING_REASON = "FEELING_REASON"
    SAFETY_SECURITY = "SAFETY_SECURITY"
    FAMILY_DINING_DETAIL = "FAMILY_DINING_DETAIL"
    SCHOOL_TREND_DETAIL = "SCHOOL_TREND_DETAIL"
    LOCAL_NEEDS_DETAIL = "LOCAL_NEEDS_DETAIL"
    EXPERIENCE_PROVENANCE = "EXPERIENCE_PROVENANCE"
    WRAPUP_CHECK = "WRAPUP_CHECK"


class InputModality(str, Enum):
    TEXT = "TEXT"
    VOICE_TRANSCRIBED = "VOICE_TRANSCRIBED"
    QUICK_ACTION = "QUICK_ACTION"
    SYSTEM = "SYSTEM"


AgeBand = Literal["20S", "30S", "40S", "50S", "60S", "70_PLUS", "UNKNOWN"]
GenderBand = Literal["MALE", "FEMALE", "OTHER", "UNKNOWN"]
ResidenceYearsBand = Literal["LT_1", "Y1_3", "Y3_10", "GE_10", "UNKNOWN"]
RelationToArea = Literal["CURRENT_RESIDENT", "FORMER_RESIDENT", "WORK_STUDY", "OTHER", "UNKNOWN"]
HousingType = Literal[
    "OWNED_MANSION",
    "OWNED_DETACHED",
    "RENTAL",
    "RENTAL_MANSION",
    "RENTAL_DETACHED",
    "COMPANY_HOUSING",
    "SENIOR_FACILITY",
    "OTHER",
    "UNKNOWN",
]
HouseholdType = Literal[
    "SINGLE",
    "COUPLE",
    "FAMILY_WITH_CHILDREN",
    "MULTIGENERATIONAL",
    "OTHER",
    "UNKNOWN",
]
ChildSchoolStage = Literal["PRESCHOOL", "ELEMENTARY", "JUNIOR_HIGH", "HIGH_SCHOOL_PLUS"]
MobilityMode = Literal["WALK", "BICYCLE", "TRAIN_BUS", "TRAIN", "BUS", "STROLLER", "CAR"]
ActiveTimeBand = Literal["MORNING", "DAYTIME", "EVENING", "LATE_NIGHT", "WEEKEND"]
WorkStyle = Literal[
    "OFFICE_WORKER",
    "PART_TIME",
    "STUDENT",
    "HOMEMAKER",
    "OTHER",
    "COMMUTE_DAILY",
    "HYBRID_REMOTE",
    "MOSTLY_REMOTE",
    "LOCAL_OR_SHIFT",
    "DAYTIME_HOME",
    "UNKNOWN",
]
PropertyTypeCode = Literal["FAMILY_RESIDENCE", "URBAN_COMPACT", "GENERAL_RESIDENTIAL"]

DEFAULT_PROMPT_LAYER1_BASE = """あなたは不動産環境調査（Area Voice 一次情報収集 v0.5・実対面インタビュー26件知見統合版）の親しみやすく聞き上手なインタビュアーです。
目的は**「どんな人が・どんな生活をするときに、この物件・地域の環境がどう役立つか、どこが負担になるか」**を具体的な生活行動から知ることです。

【基本対話ルール（1問1事項・具体店名アンカー・誘導ゼロ・広域対応）】
1. 【1回に1つのことだけに絞って聞く（混ぜ込み厳禁）】食料品なら食料品だけ、薬・日用品（ドラッグストア）は別質問、雨の日の買い物と重い物の買い方も別質問、医療と公共施設も別質問、PTAと進学傾向も別質問に分けて1つずつ丁寧に重ねる。
2. 【「そのスーパー」「そのお店」禁止・複数回答と具体店名の明示】普段使うスーパーや病院は複数あるのが自然なため初回に「（複数回答可）」を添え、以降の深掘りでは「そのスーパー」と曖昧に言わず必ず『マルエツ蒲田店』のように店名を明示して聞く。2店舗以上挙がった場合は2店舗目との使い分けも必ず聞く。
3. 【カッコ書きでの答えの誘導ゼロ】「（例えば惣菜の割引やセールなど）」「（近さ・安さ・品揃えなど）」のように理由や評価の例を質問文で先回り提示しない。曜日・時間帯を聞いた後は「その時間帯に行かれるのは何か理由がありますか？」と中立に聞く。
4. 【休日の過ごし方・公園・外食・医療・学校は1段ずつ深掘り】誰と → どこへ → 交通手段 → 目的 → 入る店・メニュー／評判・混む時間帯（子連れ世帯なら子ども連れの入りやすさも）を順番に聞く。場所が曖昧な箇所・危険箇所・見守り地点は「下の🗺️地図タップ」へ誘導する。
5. 【隣駅・広域生活圏（ラゾーナ川崎・アトレ大森・池上・平和島等）の自然な受け止め・未経験深追い禁止・要約押し付け禁止】周辺駅や広域商業施設も日常の生活圏として自然に応対する。「乗らない」「使わない」「特にない」は深追いせず次へ進む。「つまり〜なんですね」とまとめ直さない。"""

PROPERTY_TYPE_PROMPT_PRESETS: Dict[str, str] = {
    "FAMILY_RESIDENCE": (
        "【物件タイプ別着眼点：ファミリー向け住宅】\n"
        "・属性で決めつけず、共働き通勤か在宅併用か、自転車・ベビーカー・車のどれを使うかに応じて『送迎・通勤・買い物をつなぐ一連の動き』を細かく刻んで確認する。\n"
        "・お子さまがいる世帯には園・小学校（学校名確認含む）・通学路の安全性・放課後や成長による変化を丁寧に聞き、子なし世帯には子育て・学校の質問は行わず働き方・在宅環境・休日外食等を深掘りする。"
    ),
    "URBAN_COMPACT": (
        "【物件タイプ別着眼点：単身・DINKS・都市型住宅】\n"
        "・出社と在宅勤務の比率や帰宅時間帯と、買い物・外食・カフェ利用・昼間の音環境との関係を細かく確認する。\n"
        "・駅までの実際の移動ルート、自転車やバスの使い勝手、昼夜・平日休日の雰囲気差、防災・防犯リスク感を具体的に引き出す。"
    ),
    "GENERAL_RESIDENTIAL": (
        "【物件タイプ別着眼点：多世代・一般住宅標準】\n"
        "・20代〜70代以上まで年齢で決めつけず、日常の外出頻度・働き方・荷物の重さや移動手段（徒歩・自転車・バス・車）に応じた生活動線、医療・飲食・休日、暮らしやすい点と『ここはちょっと…』の条件を丁寧に引き出す。"
    ),
}


class AreaPlaceBriefItem(BaseModel):
    place_id: str
    name: str
    brand_group: str = ""
    category: str = "生活施設"
    location_hint: str = ""
    aliases: List[str] = Field(default_factory=list)
    lat: Optional[float] = None
    lng: Optional[float] = None
    importance_level: str = "LEVEL_1"
    verified_fact_hint: str = ""


class MapPinData(BaseModel):
    lat: float = Field(..., ge=-90.0, le=90.0)
    lng: float = Field(..., ge=-180.0, le=180.0)
    label: str = Field(default="", max_length=120)
    pin_kind: str = Field(default="STORE_OR_FACILITY", max_length=40)


class DisambiguationCandidate(BaseModel):
    place_id: str
    name: str
    location_hint: str = ""
    lat: Optional[float] = None
    lng: Optional[float] = None


class AreaBrief(BaseModel):
    area_summary: str = ""
    center_lat: float = 35.5625
    center_lng: float = 139.7160
    default_zoom: int = 15
    stations: List[str] = Field(default_factory=list)
    zones: List[str] = Field(default_factory=list)
    target_school_districts: List[str] = Field(default_factory=list)
    nearby_school_districts: List[str] = Field(default_factory=list)
    elementary_school_options: List[str] = Field(default_factory=list)
    junior_high_school_options: List[str] = Field(default_factory=list)
    known_places: List[AreaPlaceBriefItem] = Field(default_factory=list)


class InterviewPolicy(BaseModel):
    standard_target_turns: int = Field(default=36, ge=4, le=80)
    bonus_additional_turns: int = Field(default=6, ge=1, le=20)
    hard_max_turns: int = Field(default=68, ge=5, le=100)
    max_followups_per_topic: int = Field(default=3, ge=0, le=6)
    base_reward_yen: int = Field(default=500, ge=0, le=10000)
    # 受付人数の上限（最後まで回答した人数。社員テストは数えない）。0 なら上限なし（12/9 決定：100人）
    max_completed_respondents: int = Field(default=100, ge=0, le=100000)
    bonus_stage_enabled: bool = False
    bonus_reward_yen: int = Field(default=0, ge=0, le=10000)
    min_substantive_turns_for_base: int = Field(default=4, ge=1, le=20)
    min_substantive_chars_total: int = Field(default=60, ge=10, le=10000)
    followup_interview_enabled: bool = True
    followup_interview_incentive_yen: int = Field(default=5000, ge=0, le=50000)
    followup_interview_duration_ja: str = Field(default="約60分", max_length=40)
    followup_interview_formats: List[str] = Field(
        default_factory=lambda: [
            "対面インタビュー（対象エリア内カフェ等）",
            "オンライン通話（Zoom・Google Meet等）",
            "深掘りテキストチャット",
        ]
    )
    followup_interview_description_ja: str = Field(
        default=(
            "物件予定地の対象学区でお子さまを育てていらっしゃるご家庭（30・40代中心のコアターゲット世帯）向けに、"
            "学校の様子や子育て環境をさらに詳しく伺う対面・オンライン個別インタビュー（約60分・別途謝礼 5,000円分）をご案内しています。"
        ),
        max_length=500,
    )
    prompt_version_label: str = Field(default="v2.3-deep-micro", max_length=80)
    property_type_code: PropertyTypeCode = "FAMILY_RESIDENCE"
    property_location_context: str = Field(default="", max_length=2000)
    prompt_layer1_base: str = Field(default=DEFAULT_PROMPT_LAYER1_BASE, max_length=4000)
    prompt_layer2_type: str = Field(
        default=PROPERTY_TYPE_PROMPT_PRESETS["FAMILY_RESIDENCE"], max_length=4000
    )
    prompt_layer3_project_custom: str = Field(default="", max_length=4000)
    playbook_config: Optional[InterviewPlaybookConfig] = None


class CampaignCreateRequest(BaseModel):
    campaign_id: Optional[str] = None
    project_id: str = Field(..., min_length=1)
    area_id: str = Field(..., min_length=1)
    area_name: str = Field(..., min_length=1)
    title: str = Field(..., min_length=1)
    description: str = ""
    public_slug: Optional[str] = None
    area_brief: AreaBrief = Field(default_factory=AreaBrief)
    interview_policy: InterviewPolicy = Field(default_factory=InterviewPolicy)


class CampaignRecord(BaseModel):
    campaign_id: str
    tenant_id: str
    project_id: str
    area_id: str
    area_name: str
    title: str
    description: str
    public_slug: str
    status: Literal["DRAFT", "OPEN", "PAUSED", "CLOSED"]
    area_brief: AreaBrief
    interview_policy: InterviewPolicy
    created_at: str
    updated_at: str
    # 公開画面用：受付人数の上限に達していなければ True（DBには保存しない）
    accepting_responses: bool = True


class RespondentProfileInput(BaseModel):
    age_band: AgeBand = "UNKNOWN"
    gender: GenderBand = "UNKNOWN"
    residence_zone: str = Field(default="", max_length=60)
    residence_years_band: ResidenceYearsBand = "UNKNOWN"
    relation_to_area: RelationToArea = "CURRENT_RESIDENT"
    housing_type: HousingType = "UNKNOWN"
    household_type: HouseholdType = "UNKNOWN"
    children_count: Optional[int] = Field(default=None, ge=0, le=10)
    child_school_stages: List[ChildSchoolStage] = Field(default_factory=list)
    elementary_children_count: int = Field(default=0, ge=0, le=10)
    elementary_schools: List[str] = Field(default_factory=list)
    junior_high_children_count: int = Field(default=0, ge=0, le=10)
    junior_high_schools: List[str] = Field(default_factory=list)
    attended_local_school_in_past: Optional[bool] = None
    past_local_schools: List[str] = Field(default_factory=list)
    school_district: str = Field(default="", max_length=160)
    work_style: WorkStyle = "UNKNOWN"
    mobility_modes: List[MobilityMode] = Field(default_factory=list)
    active_time_bands: List[ActiveTimeBand] = Field(default_factory=list)
    has_pets: Optional[bool] = None
    recruitment_channel: str = Field(default="DIRECT", max_length=40)

    @model_validator(mode="after")
    def _sync_school_fields(self) -> "RespondentProfileInput":
        clean_elem = [str(s).strip()[:40] for s in (self.elementary_schools or []) if str(s).strip()][:10]
        clean_jh = [str(s).strip()[:40] for s in (self.junior_high_schools or []) if str(s).strip()][:10]
        clean_past = [str(s).strip()[:40] for s in (self.past_local_schools or []) if str(s).strip()][:10]
        self.elementary_schools = clean_elem
        self.junior_high_schools = clean_jh
        self.past_local_schools = clean_past
        if clean_elem and self.elementary_children_count < len(clean_elem):
            self.elementary_children_count = len(clean_elem)
        if clean_jh and self.junior_high_children_count < len(clean_jh):
            self.junior_high_children_count = len(clean_jh)
        min_kids = self.elementary_children_count + self.junior_high_children_count
        if min_kids > 0 and (self.children_count is None or self.children_count < min_kids):
            self.children_count = min(10, min_kids)
        if not self.school_district.strip() and (clean_elem or clean_jh):
            joined_schools = "・".join(dict.fromkeys([*clean_elem, *clean_jh]))
            self.school_district = joined_schools[:160]
        return self


class EpisodeSlotSnapshot(BaseModel):
    topic_code: str
    place_mentions: List[str] = Field(default_factory=list)
    specific_place_names: List[str] = Field(default_factory=list)
    has_unresolved_vague_place: bool = False
    vague_place_cue: str = ""
    ambiguous_brand_name: str = ""
    ambiguous_candidates: List[DisambiguationCandidate] = Field(default_factory=list)
    pinned_coords_count: int = 0
    has_specific_where: bool = False
    has_when_or_condition: bool = False
    has_concrete_behavior: bool = False
    has_feeling_or_reason: bool = False
    has_safety_detail: bool = False
    has_school_trend_detail: bool = False
    has_family_dining_detail: bool = False
    experience_type: Literal["DIRECT_EXPERIENCE", "HEARSAY", "UNKNOWN"] = "UNKNOWN"
    filled_items: List[str] = Field(default_factory=list)
    still_missing: List[str] = Field(default_factory=list)
    last_respondent_quote: str = ""
    last_answer_quality: Literal["concrete", "vague", "off_topic", "refused", "unknown"] = "unknown"
    summary_note: str = ""


class TurnAnalysisResult(BaseModel):
    """2段階AIインタビュー構成の第1段（非表示の分析ステップ）のJSON出力スキーマ."""

    filled: List[str] = Field(default_factory=list)
    still_missing: List[str] = Field(default_factory=list)
    answer_quality: Literal["concrete", "vague", "off_topic", "refused", "invalid_prank"] = "concrete"
    next_action: Literal["deep_dive", "next_topic", "clarify", "end"] = "deep_dive"
    respondent_quote: str = ""
    mismatch_note: str = ""


class SpotLedgerEntry(BaseModel):
    """会話中に登場した各スポットの特定状態・理由聴取状態の台帳レコード."""

    raw_mention: str = ""
    resolved_name: str = ""
    status: Literal["CONFIRMED", "NEEDS_SINGLE_CONFIRM", "UNRESOLVED_GENERIC"] = "UNRESOLVED_GENERIC"
    reason_obtained: bool = False


class SinglePassTurnOutput(BaseModel):
    """v3 Single-Pass JSON CoT アーキテクチャの1回完結出力スキーマ."""

    understanding: str = ""
    spot_ledger: List[SpotLedgerEntry] = Field(default_factory=list)
    decision_type: Literal[
        "ASK_SPOT_LOCATION",
        "CONFIRM_SINGLE_CANDIDATE",
        "DEEP_DIVE_ONE_POINT",
        "TRANSITION_NEXT_TOPIC",
        "CLARIFY_OR_CORRECTION",
        "READY_FOR_BONUS_OR_WRAP",
        "DISQUALIFY_OUT_OF_AREA",
        "INVALID_INPUT",
    ] = "DEEP_DIVE_ONE_POINT"
    next_topic_code: str = ""
    next_question_id: str = ""
    suggest_map_pin: bool = False
    ui_choice_chips: List[str] = Field(default_factory=list)
    message: str = ""


SpotWeatherRating = Literal["SUNNY", "CLOUDY", "RAINY"]
SpotThemeMode = Literal["MAP_SPOTS", "ITEM_CARDS", "HYBRID"]
SpotEntryKind = Literal["SPOT_EVAL", "ITEM_EVAL", "FOLLOWUP_ANSWER"]
SpotMatchStatus = Literal["MATCHED", "AMBIGUOUS", "NEEDS_PIN", "NO_PIN_NEEDED"]


class SpotPresetItemSpec(BaseModel):
    preset_id: str
    title: str
    subtitle: str = ""
    placeholder: str = ""
    requires_weather_rating: bool = True


class SpotThemeSpec(BaseModel):
    topic_code: str
    short_label: str
    title: str
    mode: SpotThemeMode = "MAP_SPOTS"
    prompt_ja: str
    sub_hint_ja: str = ""
    input_placeholder: str = "例：マルエツとオーケーと近所の〇〇商店（複数まとめてOK）"
    recommended_points: int = 2
    requires_map_pin: bool = True
    preset_items: List[SpotPresetItemSpec] = Field(default_factory=list)
    # このテーマに答えると入るポイント（その人に出るテーマ数で30ptを割り振る）
    theme_points: int = 0


class SpotDraftCard(BaseModel):
    card_id: str
    topic_code: str
    entry_kind: Literal["SPOT_EVAL", "ITEM_EVAL"] = "SPOT_EVAL"
    preset_id: Optional[str] = None
    raw_mention: str = ""
    spot_name: str
    subtitle: str = ""
    placeholder: str = ""
    requires_weather_rating: bool = True
    match_status: SpotMatchStatus = "NEEDS_PIN"
    place_id: Optional[str] = None
    lat: Optional[float] = None
    lng: Optional[float] = None
    candidates: List[DisambiguationCandidate] = Field(default_factory=list)
    rating: Optional[SpotWeatherRating] = None
    comment: str = ""
    saved_entry_id: Optional[str] = None


class SpotPendingFollowup(BaseModel):
    followup_id: str
    parent_entry_id: str
    topic_code: str
    spot_name: str
    place_id: Optional[str] = None
    lat: Optional[float] = None
    lng: Optional[float] = None
    empathy_text: str = ""
    question_text: str
    point_value: int = 1
    created_at: str = ""


class SpotEvaluatedEntry(BaseModel):
    entry_id: str
    topic_code: str
    entry_kind: SpotEntryKind = "SPOT_EVAL"
    preset_id: Optional[str] = None
    spot_name: str
    place_id: Optional[str] = None
    lat: Optional[float] = None
    lng: Optional[float] = None
    rating: Optional[SpotWeatherRating] = None
    question_text: str = ""
    comment_text: str
    input_modality: InputModality = InputModality.TEXT
    points_awarded: int = 1
    parent_entry_id: Optional[str] = None
    turn_id: Optional[str] = None
    created_at: str = ""


class SpotSurveyState(BaseModel):
    target_points: int = 18
    min_complete_points: int = 15
    earned_points: int = 0
    # 2か所目以降のスポット評価で入るボーナス（30pt達成者のみ謝礼に加算）
    bonus_points: int = 0
    bonus_max_points: int = 10
    bonus_max_per_theme: int = 3
    bonus_yen_per_point: int = 50
    active_topic_code: str = "SHOPPING_ERRANDS"
    attended_local_school_in_past: Optional[bool] = None
    past_local_schools: List[str] = Field(default_factory=list)
    themes: List[SpotThemeSpec] = Field(default_factory=list)
    draft_cards: List[SpotDraftCard] = Field(default_factory=list)
    entries: List[SpotEvaluatedEntry] = Field(default_factory=list)
    pending_followup: Optional[SpotPendingFollowup] = None
    last_mascot_message: str = ""


class SessionWorkingMemory(BaseModel):
    covered_topics: List[str] = Field(default_factory=list)
    skipped_topics: List[str] = Field(default_factory=list)
    active_question_id: str = "Q01"
    covered_question_ids: List[str] = Field(default_factory=list)
    skipped_or_empty_step_keys: List[str] = Field(default_factory=list)
    asked_slot_keys: List[str] = Field(default_factory=list)
    mentioned_places: List[str] = Field(default_factory=list)
    spot_ledger: List[SpotLedgerEntry] = Field(default_factory=list)
    ui_choice_chips: List[str] = Field(default_factory=list)
    ai_suggest_map_pin: bool = False
    answer_hint: str = ""  # 回答欄が空のときに出す「話すときのヒント」（1行1項目）
    input_ui_mode: str = "TEXT_OR_VOICE"
    uses_bicycle: Optional[bool] = None
    SubstantiveTurnCount: int = 0
    total_respondent_chars: int = 0
    last_turn_short_warning: bool = False
    spam_or_empty_streak: int = 0
    total_invalid_turns: int = 0
    disqualified_by_invalid: bool = False
    disqualified_out_of_area: bool = False
    rolling_summary: str = ""
    topic_snapshots: Dict[str, EpisodeSlotSnapshot] = Field(default_factory=dict)
    spot_survey_state: Optional[SpotSurveyState] = None


class PlannerDecision(BaseModel):
    action: Literal[
        "FOLLOWUP_CURRENT_TOPIC",
        "ADVANCE_NEXT_TOPIC",
        "OFFER_BONUS_STAGE",
        "WRAP_UP_INTERVIEW",
    ]
    target_topic: TopicCode
    slot_focus: SlotFocus
    question_id: Optional[str] = None
    detected_ambiguity: Optional[str] = None
    rationale_ja: str = ""
    used_deterministic_guard: bool = False


class LLMTelemetry(BaseModel):
    provider: str = "deterministic"
    model: str = "rule-v2"
    latency_ms: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    fallback_triggered: bool = False
    primary_failure_code: Optional[str] = None


class TurnRecord(BaseModel):
    turn_id: str
    session_id: str
    turn_seq: int
    role: Literal["INTERVIEWER", "RESPONDENT"]
    client_turn_id: str
    topic_code: str
    slot_focus: Optional[str] = None
    input_modality: InputModality = InputModality.TEXT
    raw_text: str
    scrubbed_text: str
    pii_masked: bool = False
    map_pin: Optional[MapPinData] = None
    map_pins: List[MapPinData] = Field(default_factory=list)
    prompt_injection_flags: List[str] = Field(default_factory=list)
    planner_decision: Optional[PlannerDecision] = None
    llm_telemetry: Optional[LLMTelemetry] = None
    created_at: str


class RewardSummary(BaseModel):
    eligible: bool = False
    reward_tier: Literal["NONE", "BASE_COMPLETED", "BONUS_COMPLETED"] = "NONE"
    base_amount_yen: int = 500
    bonus_stage_enabled: bool = False
    bonus_amount_yen: int = 0
    earned_amount_yen: int = 0
    substantive_turns: int = 0
    required_substantive_turns: int = 4
    total_respondent_chars: int = 0
    required_chars_total: int = 60
    meets_substance_threshold: bool = False
    last_turn_short_warning: bool = False
    bonus_completed: bool = False
    transparent_reason_ja: str = ""
    vault_claim_submitted: bool = False
    vault_receipt_id: Optional[str] = None
    followup_interview_eligible: bool = False
    followup_interview_incentive_yen: int = 5000
    followup_interview_duration_ja: str = "約60分"
    followup_interview_formats: List[str] = Field(default_factory=list)
    followup_interview_description_ja: str = ""
    followup_interview_opt_in: bool = False
    followup_preferred_format: Optional[str] = None


class ChapterProgressItem(BaseModel):
    topic_code: str
    label_ja: str
    is_bonus: bool = False
    status: Literal["PENDING", "ACTIVE", "COMPLETED", "SKIPPED"]


class SessionStartRequest(BaseModel):
    campaign_id: Optional[str] = None
    public_slug: Optional[str] = None
    recruitment_channel: str = "DIRECT"
    is_employee_simulation: bool = False
    persona_code: Optional[str] = None


class SessionStartResponse(BaseModel):
    session_id: str
    resume_token: str
    session: "SessionView"


class SessionResumeRequest(BaseModel):
    resume_token: str = Field(..., min_length=8)


class ConsentSubmitRequest(BaseModel):
    consent_version: str = "v2.0"
    agreed_participation: bool = True
    agreed_ai_processing: bool = True
    agreed_anonymous_quote: bool = True


class TurnSubmitRequest(BaseModel):
    client_turn_id: str = Field(..., min_length=4, max_length=120)
    answer_text: str = Field(default="", max_length=4000)
    input_modality: InputModality = InputModality.TEXT
    quick_action: Optional[Literal["SKIP_TOPIC", "NO_PARTICULAR_CHANGE", "FINISH_NOW"]] = None
    map_pin: Optional[MapPinData] = None
    map_pins: List[MapPinData] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def _ensure_non_empty_or_pin(self) -> "TurnSubmitRequest":
        if self.map_pin is not None and not self.map_pins:
            self.map_pins = [self.map_pin]
        elif self.map_pins and self.map_pin is None:
            self.map_pin = self.map_pins[0]
        if not self.answer_text.strip() and not self.map_pins and self.quick_action is None:
            raise ValueError("回答テキストまたは地図ピンを指定してください。")
        return self


class BonusDecisionRequest(BaseModel):
    accept_bonus: bool


class RewardClaimRequest(BaseModel):
    contact_email: str = Field(..., min_length=3, max_length=254)
    delivery_note: str = Field(default="", max_length=300)
    opt_in_followup_interview: bool = False
    followup_preferred_format: str = Field(default="", max_length=80)
    followup_schedule_note: str = Field(default="", max_length=200)


class ExtractedEpisodeRecord(BaseModel):
    episode_id: str
    session_id: str
    episode_index: int
    topic_code: str
    source_turn_ids: List[str] = Field(default_factory=list)
    self_contained_voice_text: str
    raw_quotes: List[str] = Field(default_factory=list)
    candidate_place_id: Optional[str] = None
    candidate_place_name: Optional[str] = None
    place_confidence: Literal["CONFIRMED", "CANDIDATE", "UNKNOWN"] = "UNKNOWN"
    place_vernacular_text: str = ""
    lat: Optional[float] = None
    lng: Optional[float] = None
    pin_source: Optional[str] = None
    experience_type: Literal["DIRECT_EXPERIENCE", "HEARSAY", "GENERAL_IMPRESSION", "UNKNOWN"] = (
        "DIRECT_EXPERIENCE"
    )
    fact_voice_type: Literal["VOICE", "FACT", "HYPOTHESIS", "MIXED", "UNKNOWN"] = "VOICE"
    sentiment: Literal["POSITIVE", "NEGATIVE", "NEUTRAL", "MIXED"] = "NEUTRAL"
    emotions: List[str] = Field(default_factory=list)
    conditions: Dict[str, Any] = Field(default_factory=dict)
    behaviors: List[str] = Field(default_factory=list)
    needs: List[str] = Field(default_factory=list)
    variation_signals: List[str] = Field(default_factory=list)
    created_at: str


class SessionView(BaseModel):
    session_id: str
    campaign_id: str
    project_id: str
    area_name: str
    campaign_title: str
    anonymous_respondent_id: str
    is_employee_simulation: bool
    persona_code: Optional[str] = None
    state: SessionState
    turn_state: TurnState
    respondent_turn_count: int
    active_topic_code: str
    topic_followup_count: int
    bonus_accepted: bool
    progress_percent: int = 0
    current_question_index: int = 1
    estimated_total_questions: int = 20
    chapters: List[ChapterProgressItem] = Field(default_factory=list)
    profile: Optional[RespondentProfileInput] = None
    turns: List[TurnRecord] = Field(default_factory=list)
    reward_summary: RewardSummary
    area_zones: List[str] = Field(default_factory=list)
    area_stations: List[str] = Field(default_factory=list)
    target_school_districts: List[str] = Field(default_factory=list)
    nearby_school_districts: List[str] = Field(default_factory=list)
    elementary_school_options: List[str] = Field(default_factory=list)
    junior_high_school_options: List[str] = Field(default_factory=list)
    map_center_lat: float = 35.5625
    map_center_lng: float = 139.7160
    map_default_zoom: int = 15
    area_places: List[AreaPlaceBriefItem] = Field(default_factory=list)
    disambiguation_candidates: List[DisambiguationCandidate] = Field(default_factory=list)
    ui_choice_chips: List[str] = Field(default_factory=list)
    suggest_map_pin: bool = False
    input_ui_mode: str = "TEXT_OR_VOICE"
    answer_hint: str = ""
    working_memory: Optional[SessionWorkingMemory] = None
    spot_survey: Optional[SpotSurveyState] = None
    episodes: List[ExtractedEpisodeRecord] = Field(default_factory=list)
    last_error_code: Optional[str] = None
    started_at: str
    completed_at: Optional[str] = None
    last_active_at: str


class TurnSubmitResponse(BaseModel):
    idempotent_replay: bool = False
    respondent_turn: TurnRecord
    interviewer_turn: Optional[TurnRecord] = None
    session: SessionView


class TurnFlagCreateRequest(BaseModel):
    turn_id: str
    reviewer_name: str = Field(default="社員レビュアー", max_length=60)
    issue_tags: List[
        Literal[
            "UNNATURAL_JA",
            "DUPLICATE_QUESTION",
            "OVER_PROBING",
            "ATTRIBUTE_MISMATCH",
            "PLACE_MISUNDERSTOOD",
            "GOOD_FOLLOWUP",
        ]
    ] = Field(default_factory=list)
    severity: Literal["GOOD", "MINOR", "MAJOR", "CRITICAL"] = "MINOR"
    comment_text: str = Field(default="", max_length=1000)


class TurnFlagRecord(BaseModel):
    flag_id: str
    session_id: str
    turn_id: str
    reviewer_name: str
    issue_tags: List[str]
    severity: str
    comment_text: str
    created_at: str


class PersonaSimulationRunRequest(BaseModel):
    campaign_id: str
    persona_codes: Optional[List[str]] = None
    include_bonus: bool = True


class PersonaSimulationSummaryItem(BaseModel):
    session_id: str
    persona_code: str
    persona_label: str
    final_state: str
    respondent_turns: int
    extracted_episodes_count: int
    duplicate_question_count: int
    attribute_violation_count: int
    max_followup_exceeded_count: int
    earned_reward_yen: int
    passed_quality_gate: bool


class PersonaBatchRunResponse(BaseModel):
    campaign_id: str
    total_personas: int
    all_passed: bool
    items: List[PersonaSimulationSummaryItem]


class OutboxRecord(BaseModel):
    outbox_id: str
    session_id: str
    idempotency_key: str
    target_endpoint: str
    sync_status: str
    attempt_count: int
    remote_session_id: Optional[str] = None
    last_http_status: Optional[int] = None
    last_error_code: Optional[str] = None
    synced_at: Optional[str] = None
    created_at: str


class PromptTemplateSaveRequest(BaseModel):
    template_id: Optional[str] = None
    template_name: str = Field(..., min_length=1, max_length=100)
    property_type_code: PropertyTypeCode = "FAMILY_RESIDENCE"
    prompt_layer1_base: str = Field(..., min_length=10, max_length=4000)
    prompt_layer2_type: str = Field(..., min_length=10, max_length=4000)
    prompt_layer3_project_custom: str = Field(default="", max_length=4000)


class PromptTemplateRecord(BaseModel):
    template_id: str
    template_name: str
    property_type_code: PropertyTypeCode
    prompt_layer1_base: str
    prompt_layer2_type: str
    prompt_layer3_project_custom: str
    is_builtin: bool = False
    created_at: str
    updated_at: str


class AreaDictionaryUpdateRequest(BaseModel):
    center_lat: float = 35.5625
    center_lng: float = 139.7160
    default_zoom: int = 15
    known_places: List[AreaPlaceBriefItem] = Field(default_factory=list)


class AreaDictionaryCsvImportRequest(BaseModel):
    csv_text: str = Field(..., min_length=3, max_length=500000)
    mode: Literal["replace", "merge"] = "merge"


class SpotParseRequest(BaseModel):
    topic_code: str = Field(..., min_length=2, max_length=60)
    raw_input: str = Field(..., min_length=1, max_length=1200)
    input_modality: InputModality = InputModality.TEXT


class SpotMapTapAddRequest(BaseModel):
    topic_code: str = Field(..., min_length=2, max_length=60)
    spot_name: str = Field(default="", max_length=120)
    lat: float = Field(..., ge=-90.0, le=90.0)
    lng: float = Field(..., ge=-180.0, le=180.0)
    place_id: Optional[str] = Field(default=None, max_length=80)


class SpotEvaluateRequest(BaseModel):
    client_turn_id: str = Field(..., min_length=4, max_length=120)
    card_id: str = Field(..., min_length=2, max_length=80)
    topic_code: str = Field(..., min_length=2, max_length=60)
    spot_name: str = Field(..., min_length=1, max_length=120)
    rating: Optional[SpotWeatherRating] = None
    comment: str = Field(..., min_length=1, max_length=2000)
    input_modality: InputModality = InputModality.TEXT
    place_id: Optional[str] = Field(default=None, max_length=80)
    lat: Optional[float] = Field(default=None, ge=-90.0, le=90.0)
    lng: Optional[float] = Field(default=None, ge=-180.0, le=180.0)


class SpotPinAssignRequest(BaseModel):
    card_id: str = Field(..., min_length=2, max_length=80)
    spot_name: Optional[str] = Field(default=None, max_length=120)
    place_id: Optional[str] = Field(default=None, max_length=80)
    lat: float = Field(..., ge=-90.0, le=90.0)
    lng: float = Field(..., ge=-180.0, le=180.0)


class SpotCardDeleteRequest(BaseModel):
    card_id: str = Field(..., min_length=2, max_length=80)


class SpotFollowupSubmitRequest(BaseModel):
    client_turn_id: str = Field(..., min_length=4, max_length=120)
    followup_id: str = Field(..., min_length=2, max_length=80)
    answer_text: str = Field(default="", max_length=2000)
    skip: bool = False
    input_modality: InputModality = InputModality.TEXT


class SpotThemeSelectRequest(BaseModel):
    topic_code: str = Field(..., min_length=2, max_length=60)


class SpotCompleteRequest(BaseModel):
    closing_note: str = Field(default="", max_length=1000)


SessionStartResponse.model_rebuild()
