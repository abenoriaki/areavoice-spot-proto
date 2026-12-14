from __future__ import annotations

import os
from pathlib import Path
from typing import List
from urllib.parse import urlparse

from dotenv import load_dotenv
from pydantic_settings import BaseSettings, SettingsConfigDict


def _load_external_env_files() -> None:
    """Google Drive 等の同期対象外にあるローカル秘密設定 (~/.config/areavoice/) を優先読込する."""
    home = Path.home()
    candidates: List[Path] = [
        home / ".config" / "areavoice" / "interview_v2.env",
        # ※ ~/.config/areavoice/.env は本体（エリアボイス）共通の設定で、本体の本番DBの接続先が入っているため読まない（12/9 監査）
        Path(__file__).resolve().parents[2] / ".env",
    ]
    for path in candidates:
        try:
            if path.is_file():
                load_dotenv(dotenv_path=path, override=False)
        except OSError:
            # サンドボックス環境等でホーム配下の参照が制限されている場合も安全に継続する
            continue


_load_external_env_files()


class InterviewSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", case_sensitive=True)

    PROJECT_NAME: str = "Area Voice Spot Evaluation Survey API"
    VERSION: str = "2.1.0"
    API_V2_PREFIX: str = "/api/v2"
    ENVIRONMENT: str = "development"
    DEBUG: bool = True

    # Multi-LLM Gateway (推奨: Primary=gemini, Secondary=openai / 片方のみのキー設定でも自動稼働)
    LLM_PRIMARY_PROVIDER: str = "gemini"
    LLM_SECONDARY_PROVIDER: str = "openai"
    # 文字起こし(STT)だけ先に使うAI（空欄なら LLM_PRIMARY_PROVIDER と同じ）。
    # 2026-12-07 決定: 文字起こしは Gemini のまま運用（上限を引き上げて対応）。
    # 将来 OpenAI の文字起こし専用モデルを使う場合は "openai" と OPENAI_API_KEY を設定する。
    STT_PRIMARY_PROVIDER: str = ""
    LLM_TURN_TIMEOUT_SECONDS: float = 20.0
    LLM_EXTRACTOR_TIMEOUT_SECONDS: float = 22.0

    OPENAI_API_KEY: str = ""
    OPENAI_INTERVIEW_MODEL: str = "gpt-4o"
    OPENAI_EXTRACTOR_MODEL: str = "gpt-4o"
    OPENAI_STT_MODEL: str = "gpt-4o-mini-transcribe"
    OPENAI_API_BASE: str = "https://api.openai.com/v1"

    GEMINI_API_KEY: str = ""
    GEMINI_INTERVIEW_MODEL: str = "gemini-3.5-flash"
    GEMINI_EXTRACTOR_MODEL: str = "gemini-3.5-flash"
    # 2026-12-07: gemini-3.5-transcribe は Tier1 で 10回/分・100回/日しか使えず本番に足りないため、
    # 上限に余裕のある会話用 Flash を文字起こしにも使う。
    GEMINI_STT_MODEL: str = "gemini-3.5-flash"
    GEMINI_TTS_MODEL: str = "gemini-3.8-flash-lite-tts"
    GEMINI_TTS_VOICE: str = "Leda"
    # 読み上げ（TTS）の予備モデル（カンマ区切り・上から順に試す）。Geminiの上限はモデルごとに別なので、
    # 1つが上限（429）になったら次のモデルへ切り替えて読み上げを続ける（2026-12-07）。
    # AI Studio のレート制限画面のモデル名と違う場合はここ（または .env）で直す。
    GEMINI_TTS_FALLBACK_MODELS: str = "gemini-3.8-flash-tts,gemini-3.1-flash-tts-preview,gemini-2.5-flash-preview-tts"
    # 質問ごとの読み上げ音声の「先行生成」。上限を節約するため既定はオフ（回答者が聞くときだけ生成）。
    MASCOT_TTS_PREWARM: bool = False
    # 読み上げに使うサービス: "gemini"（既定）／"google_cloud"（Google Cloud Text-to-Speech を優先し、失敗時は Gemini）
    TTS_PROVIDER: str = "gemini"
    GOOGLE_CLOUD_TTS_API_KEY: str = ""  # 空なら GEMINI_API_KEY を流用（同じGoogle Cloudプロジェクトで TTS API を有効化した場合）
    GOOGLE_CLOUD_TTS_VOICE: str = "ja-JP-Neural2-B"
    GOOGLE_CLOUD_TTS_SPEAKING_RATE: float = 1.0
    GOOGLE_CLOUD_TTS_API_BASE: str = "https://texttospeech.googleapis.com/v1"
    GEMINI_API_BASE: str = "https://generativelanguage.googleapis.com/v1beta"

    # Interactive Map Pin Picker (未設定時は OpenStreetMap / Leaflet に自動フォールバック)
    # サーバー側の Places API（New）検索用。ブラウザには絶対に渡さない
    GOOGLE_MAPS_API_KEY: str = ""
    # ブラウザで Google 地図を表示する用（HTTPリファラー制限をかけた別キー）。空なら OpenStreetMap 表示
    GOOGLE_MAPS_BROWSER_API_KEY: str = ""

    # Database
    INTERVIEW_DB_BACKEND: str = "sqlite"
    INTERVIEW_SQLITE_PATH: str = (
        "/tmp/spot_eval_dev.sqlite3" if os.getenv("VERCEL") else "./local_data/spot_eval_dev.sqlite3"
    )
    DATABASE_URL: str = ""
    PRODUCTION_DATABASE_HOST: str = ""
    REWARD_VAULT_ENCRYPTION_KEY: str = "dev-only-change-me-in-production-32chars"

    # Area Voice Core Intake Integration
    AREAVOICE_CORE_BASE_URL: str = "http://127.0.0.1:8000"
    AREAVOICE_CORE_INTAKE_PATH_TEMPLATE: str = "/api/v1/pipeline/survey/intake"
    AREAVOICE_CORE_BASIC_AUTH_USER: str = ""
    AREAVOICE_CORE_BASIC_AUTH_PASSWORD: str = ""
    AREAVOICE_DEFAULT_TENANT_ID: str = "00000000-0000-4000-8000-000000000001"

    # Area Voice 本体への連携（12/9 確定）
    # 本体の project_id（空欄ならキャンペーンの project_id をそのまま使う）
    AREAVOICE_CORE_PROJECT_ID: str = ""
    # 本体の place_id（PLACE-…）を発言に付けるか。本体に同じ地点IDがない場合に備えて既定はオフ
    INTAKE_SEND_PLACE_IDS: bool = False
    INTAKE_HTTP_TIMEOUT_SECONDS: float = 60.0

    # QA Admin
    QA_ADMIN_TOKEN: str = ""

    # ---- 本番（Vercel）設定（12/9 確定） ----
    # 公開URL（例: https://areavoice-interview.vercel.app）。独自ドメインを足すときはカンマ区切りで ALLOWED_ORIGINS に追加
    PUBLIC_BASE_URL: str = ""
    # 画面以外から API を呼べる許可オリジン（カンマ区切り）。空欄なら PUBLIC_BASE_URL のみ（開発時は全許可）
    ALLOWED_ORIGINS: str = ""
    # 本体（エリアボイス）の本番DBのホスト名に含まれる文字（カンマ区切り）。この接続先では起動しない
    CORE_DB_HOST_BLOCKLIST: str = "ep-plain-sound"
    # 社員テスト（?sim=1）を受け付けるか。本番は false
    ALLOW_EMPLOYEE_SIMULATION: bool = True
    # 「続きのリンク」の有効日数（最後の操作から）。0 なら期限なし
    RESUME_TOKEN_TTL_DAYS: int = 7
    # Vercel Cron の呼び出し確認用の秘密の文字列（Vercel が Authorization: Bearer で送る）
    CRON_SECRET: str = ""
    # スプレッドシート書き出し（Google Apps Script の Web アプリ）
    SHEETS_WEBHOOK_URL: str = ""
    SHEETS_WEBHOOK_SECRET: str = ""
    SHEETS_TARGET_TAB: str = ""
    SHEETS_TIMEOUT_SECONDS: float = 30.0
    # 目標ポイント数（スポット評価1件=1pt、自由回答1件=2pt、AI追い質問回答1回=1pt）
    SPOT_TARGET_POINTS: int = 30
    SPOT_MIN_COMPLETE_POINTS: int = 30
    # 自由回答（天気評価なしの文章回答）1件あたりのポイント
    SPOT_ITEM_EVAL_POINTS: int = 2
    # 途中でやめた回答を「未完了」として書き出すまでの時間
    INCOMPLETE_EXPORT_AFTER_HOURS: float = 24.0

    def is_production_like(self) -> bool:
        return (self.ENVIRONMENT or "").strip().lower() in ("production", "prod", "staging", "preview")

    def allowed_origins_list(self) -> List[str]:
        items = [o.strip().rstrip("/") for o in (self.ALLOWED_ORIGINS or "").split(",") if o.strip()]
        base = (self.PUBLIC_BASE_URL or "").strip().rstrip("/")
        if base and base not in items:
            items.append(base)
        if not items and not self.is_production_like():
            return ["*"]
        return items

    def validate_production_safety(self) -> None:
        """本番・ステージングで危ない設定のまま起動しないようにする（12/9）."""
        uses_postgres = (self.INTERVIEW_DB_BACKEND or "").lower() == "postgres"
        if self.is_production_like() and (not uses_postgres or not self.DATABASE_URL):
            raise RuntimeError("本番・ステージングでは INTERVIEW_DB_BACKEND=postgres と DATABASE_URL が必要です。")
        # 本体DBへの誤接続チェックは、実際に DATABASE_URL を使うとき（postgres・本番）だけ行う。
        # 手元の SQLite 開発では、使わない DATABASE_URL が環境に残っていても止めない。
        if uses_postgres or self.is_production_like():
            db_host = (urlparse(self.DATABASE_URL).hostname or "").lower() if self.DATABASE_URL else ""
            for token in [t.strip().lower() for t in (self.CORE_DB_HOST_BLOCKLIST or "").split(",") if t.strip()]:
                if token and token in db_host:
                    raise RuntimeError(
                        "DATABASE_URL がエリアボイス本体の本番DBを指しています。インタビュー用の別DBを設定してください。"
                    )
        if not self.is_production_like():
            return
        if not self.REWARD_VAULT_ENCRYPTION_KEY or self.REWARD_VAULT_ENCRYPTION_KEY.startswith("dev-only"):
            raise RuntimeError("本番・ステージングでは REWARD_VAULT_ENCRYPTION_KEY を設定してください。")

    def validate_preview_isolation(self) -> None:
        """Vercel Preview 等から本番DB・本番Core APIへ誤接続することを防止する安全ガード."""
        vercel_env = (os.getenv("VERCEL_ENV") or "").strip().lower()
        is_preview = vercel_env == "preview" or self.ENVIRONMENT.lower() == "preview"
        if not is_preview:
            return

        if self.DATABASE_URL and self.PRODUCTION_DATABASE_HOST:
            parsed_db = urlparse(self.DATABASE_URL)
            if (parsed_db.hostname or "").lower() == self.PRODUCTION_DATABASE_HOST.lower():
                raise RuntimeError(
                    "Preview環境から本番DB (PRODUCTION_DATABASE_HOST) への接続は禁止されています。"
                )

        core_lower = (self.AREAVOICE_CORE_BASE_URL or "").lower()
        if "prod." in core_lower or "production" in core_lower:
            raise RuntimeError(
                "Preview環境から本番 Area Voice Core API への接続は禁止されています。"
            )


settings = InterviewSettings()
