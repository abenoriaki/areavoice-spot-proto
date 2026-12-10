-- =============================================================================
-- Area Voice インタビュー v2 — 本番化の追加分（2026-12-09）
-- 対象: インタビュー専用の新しい Neon プロジェクト（エリアボイス本体の area-voice-dev には絶対に適用しない）
-- 適用順: 001_interview_v2_schema.sql → この 002
-- =============================================================================
-- 【安全上の注意】
-- 1. 自動実行しない。Neon の SQL Editor で、接続先が「インタビュー用の新しいプロジェクト」であることを
--    画面上部のプロジェクト名で確かめてから、PM承認後に手動で実行する。
-- 2. すべて「なければ作る／なければ足す」形なので、2回実行しても壊れない。
-- 3. 既存データの削除・書き換えはしない。
-- =============================================================================

BEGIN;

-- -----------------------------------------------------------------------------
-- 1. 回答者プロフィールの追加項目（性別・小中学校の人数と学校名）
--    001 作成後にアプリへ追加された項目。これがないと本番で学校の質問の出し分けが効かない。
-- -----------------------------------------------------------------------------
ALTER TABLE public.respondent_profiles ADD COLUMN IF NOT EXISTS gender text NOT NULL DEFAULT 'UNKNOWN';
ALTER TABLE public.respondent_profiles ADD COLUMN IF NOT EXISTS elementary_children_count integer NOT NULL DEFAULT 0;
ALTER TABLE public.respondent_profiles ADD COLUMN IF NOT EXISTS elementary_schools jsonb NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE public.respondent_profiles ADD COLUMN IF NOT EXISTS junior_high_children_count integer NOT NULL DEFAULT 0;
ALTER TABLE public.respondent_profiles ADD COLUMN IF NOT EXISTS junior_high_schools jsonb NOT NULL DEFAULT '[]'::jsonb;

-- -----------------------------------------------------------------------------
-- 2. 謝礼の重複防止（1つのメールアドレスにつき1キャンペーン1回まで）
--    メールアドレスそのものは保存しない。鍵付きハッシュ（HMAC-SHA256）だけを持つ。
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.reward_email_index (
    campaign_id     text NOT NULL,
    email_hash      text NOT NULL,
    session_id      uuid NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (campaign_id, email_hash)
);

-- -----------------------------------------------------------------------------
-- 3. スプレッドシートへの書き出し状況（完了／未完了・書き出した回答数・再試行回数）
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.sheet_exports (
    session_id           uuid PRIMARY KEY REFERENCES public.interview_sessions(session_id) ON DELETE CASCADE,
    exported_status      text NOT NULL DEFAULT 'NONE'
                         CHECK (exported_status IN ('NONE', 'INCOMPLETE', 'COMPLETED')),
    exported_turn_count  integer NOT NULL DEFAULT 0,
    attempt_count        integer NOT NULL DEFAULT 0,
    last_error_code      text,
    exported_at          timestamptz,
    updated_at           timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_interview_sessions_state_active
    ON public.interview_sessions (state, last_active_at);

COMMIT;

-- =============================================================================
-- 確認用（読み取りのみ）：実行後に結果が返れば成功
-- =============================================================================
-- SELECT column_name FROM information_schema.columns
--  WHERE table_schema = 'public' AND table_name = 'respondent_profiles' ORDER BY ordinal_position;
-- SELECT to_regclass('public.reward_email_index'), to_regclass('public.sheet_exports');
