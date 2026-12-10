-- =============================================================================
-- Area Voice v2 Respondent Interview App — Production Database Schema (DDL)
-- Target: Supabase PostgreSQL / Managed PostgreSQL 16+
-- =============================================================================
-- 【安全上の重要注意 / SAFETY INVARIANTS】
-- 1. 自動実行禁止: 本番/Staging DB への CI/Vercel デプロイ時自動マイグレーションは禁止。
--    Read-Only監査・差分確認・承認後に段階適用すること。
-- 2. PII物理隔離 (Zero-Trust Write-Only Vault):
--    謝礼受取連絡先 (email / note) は `reward_vault` スキーマにのみ暗号化保存し、
--    アプリケーション実行ロール (`interview_app_role`) および `PUBLIC` / `anon` / `authenticated`
--    からはテーブルへの直接 SELECT/UPDATE/DELETE を REVOKE ALL で完全遮断する。
--    アプリからは書込専用の SECURITY DEFINER 関数経由でのみ起票可能とする（片方向ダイオード設計）。
-- 3. 二重送信・二重保存のDBレベル防止:
--    `interview_turns` は `UNIQUE (session_id, client_turn_id)` 制約により、
--    スマホ回線瞬断・再送連打時にも絶対に重複ターンを作らない。
-- =============================================================================

BEGIN;

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- -----------------------------------------------------------------------------
-- 1. キャンペーン管理 (Area Voice 本体 project_id / area_id と疎結合連携)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.interview_campaigns (
    campaign_id             text PRIMARY KEY,
    tenant_id               text NOT NULL DEFAULT '00000000-0000-4000-8000-000000000001',
    project_id              text NOT NULL,
    area_id                 text NOT NULL,
    area_name               text NOT NULL,
    title                   text NOT NULL,
    description             text NOT NULL DEFAULT '',
    public_slug             text NOT NULL UNIQUE,
    status                  text NOT NULL DEFAULT 'OPEN'
                            CHECK (status IN ('DRAFT', 'OPEN', 'PAUSED', 'CLOSED')),
    area_brief_json         jsonb NOT NULL DEFAULT '{}'::jsonb,
    interview_policy_json   jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at              timestamptz NOT NULL DEFAULT now(),
    updated_at              timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_interview_campaigns_project
    ON public.interview_campaigns (tenant_id, project_id, status);

-- -----------------------------------------------------------------------------
-- 1b. 3層プロンプト再利用テンプレート (別名保存・物件横断での使い回し管理)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.prompt_templates (
    template_id                 text PRIMARY KEY,
    template_name               text NOT NULL,
    property_type_code          text NOT NULL DEFAULT 'FAMILY_RESIDENCE',
    prompt_layer1_base          text NOT NULL,
    prompt_layer2_type          text NOT NULL,
    prompt_layer3_project_custom text NOT NULL DEFAULT '',
    is_builtin                  boolean NOT NULL DEFAULT false,
    created_at                  timestamptz NOT NULL DEFAULT now(),
    updated_at                  timestamptz NOT NULL DEFAULT now()
);

-- -----------------------------------------------------------------------------
-- 2. インタビューセッション (State Machine 正本・中断再開トークン・Simulator分離)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.interview_sessions (
    session_id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    campaign_id                 text NOT NULL REFERENCES public.interview_campaigns(campaign_id) ON DELETE RESTRICT,
    tenant_id                   text NOT NULL DEFAULT '00000000-0000-4000-8000-000000000001',
    project_id                  text NOT NULL,
    anonymous_respondent_id     text NOT NULL UNIQUE,
    resume_token_hash           text NOT NULL UNIQUE,
    is_employee_simulation      boolean NOT NULL DEFAULT false,
    persona_code                text,
    state                       text NOT NULL DEFAULT 'CREATED'
                                CHECK (state IN (
                                    'CREATED',
                                    'CONSENTED',
                                    'PROFILING',
                                    'INTERVIEWING',
                                    'BONUS_OFFERED',
                                    'BONUS_INTERVIEWING',
                                    'WRAPPING_UP',
                                    'PAUSED',
                                    'COMPLETED',
                                    'REWARD_CLAIMED',
                                    'INTAKE_SYNCED'
                                )),
    turn_state                  text NOT NULL DEFAULT 'IDLE'
                                CHECK (turn_state IN (
                                    'IDLE',
                                    'AWAITING_RESPONDENT',
                                    'ANSWER_COMMITTED',
                                    'PLANNING_NEXT',
                                    'AI_RETRYABLE_ERROR',
                                    'SESSION_COMPLETED'
                                )),
    consent_version             text,
    consented_at                timestamptz,
    current_turn_seq            integer NOT NULL DEFAULT 0,
    respondent_turn_count       integer NOT NULL DEFAULT 0,
    active_topic_code           text NOT NULL DEFAULT 'DAILY_ANCHOR',
    topic_followup_count        integer NOT NULL DEFAULT 0,
    bonus_accepted              boolean NOT NULL DEFAULT false,
    working_memory_json         jsonb NOT NULL DEFAULT '{}'::jsonb,
    reward_summary_json         jsonb NOT NULL DEFAULT '{}'::jsonb,
    last_error_code             text,
    last_error_diagnostic_json  jsonb,
    started_at                  timestamptz NOT NULL DEFAULT now(),
    completed_at                timestamptz,
    last_active_at              timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_interview_sessions_campaign_state
    ON public.interview_sessions (campaign_id, is_employee_simulation, state, last_active_at DESC);

-- -----------------------------------------------------------------------------
-- 3. 匿名回答者プロフィール (個人特定情報を一切含まない区分値のみ)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.respondent_profiles (
    session_id              uuid PRIMARY KEY REFERENCES public.interview_sessions(session_id) ON DELETE CASCADE,
    age_band                text NOT NULL DEFAULT 'UNKNOWN',
    residence_zone          text NOT NULL DEFAULT '',
    residence_years_band    text NOT NULL DEFAULT 'UNKNOWN',
    relation_to_area        text NOT NULL DEFAULT 'CURRENT_RESIDENT',
    housing_type            text NOT NULL DEFAULT 'UNKNOWN',
    household_type          text NOT NULL DEFAULT 'UNKNOWN',
    children_count          integer,
    child_school_stages     jsonb NOT NULL DEFAULT '[]'::jsonb,
    school_district         text NOT NULL DEFAULT '',
    work_style              text NOT NULL DEFAULT 'UNKNOWN',
    mobility_modes          jsonb NOT NULL DEFAULT '[]'::jsonb,
    active_time_bands       jsonb NOT NULL DEFAULT '[]'::jsonb,
    recruitment_channel     text NOT NULL DEFAULT 'DIRECT',
    updated_at              timestamptz NOT NULL DEFAULT now()
);

-- -----------------------------------------------------------------------------
-- 4. 対話ターン履歴 (Append-Only 原文保存 + client_turn_id による厳格冪等保証)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.interview_turns (
    turn_id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id              uuid NOT NULL REFERENCES public.interview_sessions(session_id) ON DELETE CASCADE,
    turn_seq                integer NOT NULL,
    role                    text NOT NULL CHECK (role IN ('INTERVIEWER', 'RESPONDENT')),
    client_turn_id          text NOT NULL,
    topic_code              text NOT NULL,
    slot_focus              text,
    input_modality          text NOT NULL DEFAULT 'TEXT'
                            CHECK (input_modality IN ('TEXT', 'VOICE_TRANSCRIBED', 'QUICK_ACTION', 'SYSTEM')),
    raw_text                text NOT NULL,
    scrubbed_text           text NOT NULL,
    pii_masked              boolean NOT NULL DEFAULT false,
    map_pin_json            jsonb NOT NULL DEFAULT '{}'::jsonb,
    prompt_injection_flags  jsonb NOT NULL DEFAULT '[]'::jsonb,
    planner_decision_json   jsonb NOT NULL DEFAULT '{}'::jsonb,
    llm_telemetry_json      jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at              timestamptz NOT NULL DEFAULT now(),
    UNIQUE (session_id, client_turn_id),
    UNIQUE (session_id, turn_seq)
);

CREATE INDEX IF NOT EXISTS idx_interview_turns_session_seq
    ON public.interview_turns (session_id, turn_seq ASC);

-- -----------------------------------------------------------------------------
-- 5. 非同期抽出された生活エピソード束 (CS・Area Voice本体高親和構造)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.extracted_episodes (
    episode_id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id                  uuid NOT NULL REFERENCES public.interview_sessions(session_id) ON DELETE CASCADE,
    episode_index               integer NOT NULL,
    topic_code                  text NOT NULL,
    source_turn_ids             jsonb NOT NULL DEFAULT '[]'::jsonb,
    self_contained_voice_text   text NOT NULL,
    raw_quotes_json             jsonb NOT NULL DEFAULT '[]'::jsonb,
    candidate_place_id          text,
    candidate_place_name        text,
    place_confidence            text NOT NULL DEFAULT 'UNKNOWN'
                                CHECK (place_confidence IN ('CONFIRMED', 'CANDIDATE', 'UNKNOWN')),
    place_vernacular_text       text NOT NULL DEFAULT '',
    experience_type             text NOT NULL DEFAULT 'DIRECT_EXPERIENCE'
                                CHECK (experience_type IN ('DIRECT_EXPERIENCE', 'HEARSAY', 'GENERAL_IMPRESSION', 'UNKNOWN')),
    fact_voice_type             text NOT NULL DEFAULT 'VOICE'
                                CHECK (fact_voice_type IN ('VOICE', 'FACT', 'HYPOTHESIS', 'MIXED', 'UNKNOWN')),
    sentiment                   text NOT NULL DEFAULT 'NEUTRAL'
                                CHECK (sentiment IN ('POSITIVE', 'NEGATIVE', 'NEUTRAL', 'MIXED')),
    emotions_json               jsonb NOT NULL DEFAULT '[]'::jsonb,
    conditions_json             jsonb NOT NULL DEFAULT '{}'::jsonb,
    behaviors_json              jsonb NOT NULL DEFAULT '[]'::jsonb,
    needs_json                  jsonb NOT NULL DEFAULT '[]'::jsonb,
    variation_signals_json      jsonb NOT NULL DEFAULT '[]'::jsonb,
    extractor_telemetry_json    jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at                  timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_extracted_episodes_session
    ON public.extracted_episodes (session_id, episode_index ASC);

-- -----------------------------------------------------------------------------
-- 6. 社員QAフィードバック・問題フラグ記録 (Google Sheets手作業代替・CSV出力対応)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.turn_evaluation_flags (
    flag_id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id      uuid NOT NULL REFERENCES public.interview_sessions(session_id) ON DELETE CASCADE,
    turn_id         uuid NOT NULL REFERENCES public.interview_turns(turn_id) ON DELETE CASCADE,
    reviewer_name   text NOT NULL DEFAULT 'employee_qa',
    issue_tags      jsonb NOT NULL DEFAULT '[]'::jsonb,
    severity        text NOT NULL DEFAULT 'MINOR' CHECK (severity IN ('GOOD', 'MINOR', 'MAJOR', 'CRITICAL')),
    comment_text    text NOT NULL DEFAULT '',
    created_at      timestamptz NOT NULL DEFAULT now()
);

-- -----------------------------------------------------------------------------
-- 7. Area Voice 本体 Intake 連携 Transactional Outbox (At-Least-Once + 冪等キー)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.intake_outbox (
    outbox_id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id          uuid NOT NULL UNIQUE REFERENCES public.interview_sessions(session_id) ON DELETE CASCADE,
    idempotency_key     text NOT NULL UNIQUE,
    target_endpoint     text NOT NULL,
    payload_json        jsonb NOT NULL,
    sync_status         text NOT NULL DEFAULT 'PENDING'
                        CHECK (sync_status IN ('PENDING', 'SENDING', 'SUCCEEDED', 'FAILED_RETRYABLE', 'DEAD_LETTER')),
    attempt_count       integer NOT NULL DEFAULT 0,
    remote_session_id   text,
    last_http_status    integer,
    last_error_code     text,
    next_retry_at       timestamptz NOT NULL DEFAULT now(),
    synced_at           timestamptz,
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_intake_outbox_pending
    ON public.intake_outbox (sync_status, next_retry_at ASC);

-- -----------------------------------------------------------------------------
-- 8. 物理隔離 PII Vault スキーマ (`reward_vault`) — 片方向書込ダイオード設計
-- -----------------------------------------------------------------------------
CREATE SCHEMA IF NOT EXISTS reward_vault;

CREATE TABLE IF NOT EXISTS reward_vault.reward_claims (
    claim_id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id              uuid NOT NULL UNIQUE,
    campaign_id             text NOT NULL,
    anonymous_respondent_id text NOT NULL,
    contact_cipher          bytea NOT NULL,
    delivery_note_cipher    bytea,
    reward_tier             text NOT NULL CHECK (reward_tier IN ('BASE_COMPLETED', 'BONUS_COMPLETED')),
    reward_amount_yen       integer NOT NULL CHECK (reward_amount_yen >= 0),
    payout_status           text NOT NULL DEFAULT 'PENDING'
                            CHECK (payout_status IN ('PENDING', 'APPROVED', 'SENT', 'REJECTED_SPAM')),
    created_at              timestamptz NOT NULL DEFAULT now()
);

-- アプリロール・一般公開ロールからの直接参照・変更を完全剥奪
REVOKE ALL ON ALL TABLES IN SCHEMA reward_vault FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA reward_vault FROM PUBLIC;
REVOKE ALL ON SCHEMA reward_vault FROM PUBLIC;

-- 暗号化書込専用ストアド関数 (SELECT結果を返さず受領レシートIDのみ返却)
CREATE OR REPLACE FUNCTION public.submit_isolated_reward_claim(
    p_session_id uuid,
    p_campaign_id text,
    p_anonymous_respondent_id text,
    p_contact_text text,
    p_delivery_note text,
    p_reward_tier text,
    p_reward_amount_yen integer,
    p_encryption_key text
) RETURNS uuid
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = reward_vault, public, pg_temp
AS $$
DECLARE
    v_claim_id uuid;
BEGIN
    INSERT INTO reward_vault.reward_claims (
        session_id,
        campaign_id,
        anonymous_respondent_id,
        contact_cipher,
        delivery_note_cipher,
        reward_tier,
        reward_amount_yen
    )
    VALUES (
        p_session_id,
        p_campaign_id,
        p_anonymous_respondent_id,
        pgp_sym_encrypt(coalesce(p_contact_text, ''), p_encryption_key),
        pgp_sym_encrypt(coalesce(p_delivery_note, ''), p_encryption_key),
        p_reward_tier,
        p_reward_amount_yen
    )
    ON CONFLICT (session_id) DO UPDATE
    SET contact_cipher = EXCLUDED.contact_cipher,
        delivery_note_cipher = EXCLUDED.delivery_note_cipher
    RETURNING claim_id INTO v_claim_id;

    RETURN v_claim_id;
END;
$$;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'interview_app_role') THEN
        REVOKE ALL ON ALL TABLES IN SCHEMA reward_vault FROM interview_app_role;
        REVOKE ALL ON SCHEMA reward_vault FROM interview_app_role;
        GRANT EXECUTE ON FUNCTION public.submit_isolated_reward_claim(
            uuid, text, text, text, text, text, integer, text
        ) TO interview_app_role;
    END IF;
EXCEPTION
    WHEN insufficient_privilege THEN
        RAISE NOTICE 'Role grant/revoke skipped due to privilege level.';
END
$$;

COMMIT;
