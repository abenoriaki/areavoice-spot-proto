export type SessionState =
  | "CREATED"
  | "CONSENTED"
  | "PROFILING"
  | "INTERVIEWING"
  | "BONUS_OFFERED"
  | "BONUS_INTERVIEWING"
  | "WRAPPING_UP"
  | "PAUSED"
  | "COMPLETED"
  | "REWARD_CLAIMED"
  | "INTAKE_SYNCED";

export type TurnState =
  | "IDLE"
  | "AWAITING_RESPONDENT"
  | "ANSWER_COMMITTED"
  | "PLANNING_NEXT"
  | "AI_RETRYABLE_ERROR"
  | "SESSION_COMPLETED";

export type QuickAction = "SKIP_TOPIC" | "NO_PARTICULAR_CHANGE" | "FINISH_NOW";

export interface InterviewPolicy {
  standard_target_turns: number;
  bonus_additional_turns: number;
  hard_max_turns: number;
  max_followups_per_topic: number;
  base_reward_yen: number;
  bonus_stage_enabled?: boolean;
  bonus_reward_yen: number;
  min_substantive_turns_for_base: number;
  min_substantive_chars_total: number;
  followup_interview_enabled?: boolean;
  followup_interview_incentive_yen?: number;
  followup_interview_duration_ja?: string;
  followup_interview_formats?: string[];
  followup_interview_description_ja?: string;
}

export interface AreaPlaceBriefItem {
  place_id: string;
  name: string;
  brand_group?: string;
  category?: string;
  location_hint?: string;
  aliases?: string[];
  lat?: number | null;
  lng?: number | null;
  importance_level?: "LEVEL_1" | "LEVEL_2" | "LEVEL_3";
}

export type MapPinKind = "STORE_OR_FACILITY" | "SAFETY_CONCERN" | "LOCAL_ISSUE" | "OTHER";

export interface MapPinData {
  lat: number;
  lng: number;
  label?: string;
  pin_kind?: MapPinKind;
}

export interface DisambiguationCandidate {
  place_id: string;
  name: string;
  location_hint?: string;
  lat?: number | null;
  lng?: number | null;
}

export interface CampaignRecord {
  campaign_id: string;
  project_id: string;
  area_id: string;
  area_name: string;
  title: string;
  description: string;
  public_slug: string;
  status: string;
  /** 受付人数の上限に達していなければ true（12/9：100人で受付終了） */
  accepting_responses?: boolean;
  interview_policy: InterviewPolicy;
  area_brief: {
    area_summary: string;
    center_lat?: number;
    center_lng?: number;
    default_zoom?: number;
    stations: string[];
    zones: string[];
    target_school_districts?: string[];
    nearby_school_districts?: string[];
    elementary_school_options?: string[];
    junior_high_school_options?: string[];
    known_places?: AreaPlaceBriefItem[];
  };
}

export interface RespondentProfileInput {
  age_band: string;
  gender?: string;
  residence_zone: string;
  residence_years_band: string;
  relation_to_area: string;
  housing_type: string;
  household_type: string;
  children_count: number | null;
  child_school_stages: string[];
  elementary_children_count?: number;
  elementary_schools?: string[];
  junior_high_children_count?: number;
  junior_high_schools?: string[];
  attended_local_school_in_past?: boolean | null;
  past_local_schools?: string[];
  school_district: string;
  work_style?: string;
  mobility_modes: string[];
  active_time_bands: string[];
  has_pets?: boolean | null;
  recruitment_channel?: string;
}

export interface ChapterProgressItem {
  topic_code: string;
  label_ja: string;
  is_bonus: boolean;
  status: "PENDING" | "ACTIVE" | "COMPLETED" | "SKIPPED";
}

export interface PlannerDecision {
  action: string;
  target_topic: string;
  slot_focus: string;
  question_id?: string | null;
  detected_ambiguity?: string | null;
  rationale_ja: string;
  used_deterministic_guard: boolean;
}

export interface LLMTelemetry {
  provider: string;
  model: string;
  latency_ms: number;
  prompt_tokens: number;
  completion_tokens: number;
  fallback_triggered: boolean;
  primary_failure_code?: string | null;
}

export interface TurnRecord {
  turn_id: string;
  session_id: string;
  turn_seq: number;
  role: "INTERVIEWER" | "RESPONDENT";
  client_turn_id: string;
  topic_code: string;
  slot_focus?: string | null;
  input_modality: "TEXT" | "VOICE_TRANSCRIBED" | "QUICK_ACTION" | "SYSTEM";
  raw_text: string;
  scrubbed_text: string;
  pii_masked: boolean;
  map_pin?: MapPinData | null;
  map_pins?: MapPinData[];
  planner_decision?: PlannerDecision | null;
  llm_telemetry?: LLMTelemetry | null;
  created_at: string;
}

export interface RewardSummary {
  eligible: boolean;
  reward_tier: "NONE" | "BASE_COMPLETED" | "BONUS_COMPLETED";
  base_amount_yen: number;
  bonus_stage_enabled?: boolean;
  bonus_amount_yen: number;
  earned_amount_yen: number;
  substantive_turns: number;
  required_substantive_turns?: number;
  total_respondent_chars?: number;
  required_chars_total?: number;
  meets_substance_threshold?: boolean;
  last_turn_short_warning?: boolean;
  bonus_completed: boolean;
  transparent_reason_ja: string;
  vault_claim_submitted: boolean;
  vault_receipt_id?: string | null;
  followup_interview_eligible: boolean;
  followup_interview_incentive_yen: number;
  followup_interview_duration_ja: string;
  followup_interview_formats: string[];
  followup_interview_description_ja: string;
  followup_interview_opt_in: boolean;
  followup_preferred_format?: string | null;
}

export interface ExtractedEpisodeRecord {
  episode_id: string;
  episode_index: number;
  topic_code: string;
  self_contained_voice_text: string;
  candidate_place_name?: string | null;
  lat?: number | null;
  lng?: number | null;
  pin_source?: string | null;
  sentiment: string;
  experience_type: string;
  needs?: string[];
}

export type SpotWeatherRating = "SUNNY" | "CLOUDY" | "RAINY";
export type SpotThemeMode = "MAP_SPOTS" | "ITEM_CARDS" | "HYBRID";
export type SpotMatchStatus = "MATCHED" | "AMBIGUOUS" | "NEEDS_PIN" | "NO_PIN_NEEDED";

export interface SpotPresetItemSpec {
  preset_id: string;
  title: string;
  subtitle?: string;
  placeholder?: string;
  requires_weather_rating?: boolean;
}

export interface SpotThemeSpec {
  topic_code: string;
  short_label: string;
  title: string;
  mode: SpotThemeMode;
  prompt_ja: string;
  sub_hint_ja?: string;
  input_placeholder?: string;
  recommended_points: number;
  /** このテーマに答えると入るポイント（全テーマで30pt） */
  theme_points?: number;
  requires_map_pin: boolean;
  preset_items?: SpotPresetItemSpec[];
}

export interface SpotDraftCard {
  card_id: string;
  topic_code: string;
  entry_kind: "SPOT_EVAL" | "ITEM_EVAL";
  preset_id?: string | null;
  raw_mention?: string;
  spot_name: string;
  subtitle?: string;
  placeholder?: string;
  requires_weather_rating?: boolean;
  match_status: SpotMatchStatus;
  place_id?: string | null;
  lat?: number | null;
  lng?: number | null;
  candidates?: DisambiguationCandidate[];
  rating?: SpotWeatherRating | null;
  comment?: string;
  saved_entry_id?: string | null;
}

export interface SpotPendingFollowup {
  followup_id: string;
  parent_entry_id: string;
  topic_code: string;
  spot_name: string;
  place_id?: string | null;
  lat?: number | null;
  lng?: number | null;
  empathy_text?: string;
  question_text: string;
  point_value: number;
  created_at?: string;
}

export interface SpotEvaluatedEntry {
  entry_id: string;
  topic_code: string;
  entry_kind: "SPOT_EVAL" | "ITEM_EVAL" | "FOLLOWUP_ANSWER";
  preset_id?: string | null;
  spot_name: string;
  place_id?: string | null;
  lat?: number | null;
  lng?: number | null;
  rating?: SpotWeatherRating | null;
  question_text?: string;
  comment_text: string;
  input_modality?: string;
  points_awarded: number;
  parent_entry_id?: string | null;
  turn_id?: string | null;
  created_at?: string;
}

export interface SpotSurveyState {
  target_points: number;
  min_complete_points: number;
  earned_points: number;
  /** 2か所目以降のスポット評価で入るボーナス（30pt達成者のみ謝礼に加算） */
  bonus_points?: number;
  bonus_max_points?: number;
  bonus_max_per_theme?: number;
  bonus_yen_per_point?: number;
  active_topic_code: string;
  attended_local_school_in_past?: boolean | null;
  past_local_schools?: string[];
  themes: SpotThemeSpec[];
  draft_cards: SpotDraftCard[];
  entries: SpotEvaluatedEntry[];
  pending_followup?: SpotPendingFollowup | null;
  last_mascot_message?: string;
}

export interface SessionView {
  session_id: string;
  campaign_id: string;
  project_id: string;
  area_name: string;
  campaign_title: string;
  anonymous_respondent_id: string;
  is_employee_simulation: boolean;
  persona_code?: string | null;
  state: SessionState;
  turn_state: TurnState;
  respondent_turn_count: number;
  active_topic_code: string;
  topic_followup_count: number;
  bonus_accepted: boolean;
  progress_percent?: number;
  current_question_index?: number;
  estimated_total_questions?: number;
  chapters: ChapterProgressItem[];
  profile?: RespondentProfileInput | null;
  turns: TurnRecord[];
  reward_summary: RewardSummary;
  area_zones: string[];
  area_stations: string[];
  target_school_districts: string[];
  nearby_school_districts: string[];
  elementary_school_options?: string[];
  junior_high_school_options?: string[];
  map_center_lat?: number;
  map_center_lng?: number;
  map_default_zoom?: number;
  area_places?: AreaPlaceBriefItem[];
  disambiguation_candidates?: DisambiguationCandidate[];
  ui_choice_chips?: string[];
  suggest_map_pin?: boolean;
  /** 回答欄が空のときに出す「話すときのヒント」（1行1項目） */
  answer_hint?: string;
  input_ui_mode?: "TEXT_OR_VOICE" | "MULTI_SPOT_CARDS" | "MAP_PIN" | string;
  spot_survey?: SpotSurveyState | null;
  episodes: ExtractedEpisodeRecord[];
  started_at: string;
  completed_at?: string | null;
  last_active_at: string;
}

export type PlaybookSegmentCode =
  | "COMMON"
  | "FAMILY_SCHOOL_AGE"
  | "FAMILY_PRESCHOOL"
  | "YOUNG_ADULT_NO_KIDS"
  | "MIDDLE_AGED_NO_KIDS"
  | "SENIOR_60_PLUS";

export type PlaybookCategoryCode =
  | "education_childcare"
  | "daily_shopping"
  | "mobility_access"
  | "leisure_dining"
  | "medical_public"
  | "history_culture_hobby"
  | "safety_impression"
  | "housing_relocation";

export interface SegmentCategoryWeights {
  segment_code: PlaybookSegmentCode;
  segment_label_ja: string;
  focus_categories?: PlaybookCategoryCode[];
  disabled_categories?: PlaybookCategoryCode[];
  guidance_memo?: string;
  education_childcare: number;
  daily_shopping: number;
  mobility_access: number;
  leisure_dining: number;
  medical_public: number;
  history_culture_hobby: number;
  safety_impression: number;
  housing_relocation?: number;
}

export interface PlaybookItem {
  item_id: string;
  segment_code: PlaybookSegmentCode;
  category_code: PlaybookCategoryCode;
  priority: "MUST" | "STANDARD" | "DEEP";
  input_ui_mode: "TEXT_OR_VOICE" | "MULTI_SPOT_CARDS" | "MAP_PIN";
  theme_title: string;
  question_variations: string[];
  ideal_answer_sample: string;
  followup_flow_sample: string;
  avoid_ng_note: string;
  enabled: boolean;
}

export interface InterviewPlaybookConfig {
  common_guidance_memo?: string;
  segment_weights: SegmentCategoryWeights[];
  items: PlaybookItem[];
}

export interface PlaybookResponsePayload {
  campaign_id: string;
  area_name: string;
  title: string;
  playbook_config: InterviewPlaybookConfig;
  segment_labels: Record<string, string>;
  category_labels: Record<string, string>;
  imported_count?: number;
}

export interface SessionStartResponse {
  session_id: string;
  resume_token: string;
  session: SessionView;
}

export interface TurnSubmitResponse {
  idempotent_replay: boolean;
  respondent_turn: TurnRecord;
  interviewer_turn?: TurnRecord | null;
  session: SessionView;
}

export interface PersonaSimulationSummaryItem {
  session_id: string;
  persona_code: string;
  persona_label: string;
  final_state: string;
  respondent_turns: number;
  extracted_episodes_count: number;
  duplicate_question_count: number;
  attribute_violation_count: number;
  max_followup_exceeded_count: number;
  earned_reward_yen: number;
  passed_quality_gate: boolean;
}

export interface PersonaBatchRunResponse {
  campaign_id: string;
  total_personas: number;
  all_passed: boolean;
  items: PersonaSimulationSummaryItem[];
}
