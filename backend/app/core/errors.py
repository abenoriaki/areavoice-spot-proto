from __future__ import annotations

from enum import Enum
from typing import Any, Dict, Optional


class ErrorCode(str, Enum):
    """原因追跡可能かつ回答者・運用者の双方で誤認しないエラー分類コード."""

    PROVIDER_QUOTA_EXHAUSTED = "PROVIDER_QUOTA_EXHAUSTED"
    PROVIDER_RATE_LIMITED = "PROVIDER_RATE_LIMITED"
    PROVIDER_TIMEOUT = "PROVIDER_TIMEOUT"
    PROVIDER_AUTH_ERROR = "PROVIDER_AUTH_ERROR"
    PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"
    AI_SCHEMA_INVALID = "AI_SCHEMA_INVALID"
    STT_TRANSCRIBE_FAILED = "STT_TRANSCRIBE_FAILED"
    SESSION_NOT_FOUND = "SESSION_NOT_FOUND"
    CAMPAIGN_NOT_OPEN = "CAMPAIGN_NOT_OPEN"
    INVALID_RESUME_TOKEN = "INVALID_RESUME_TOKEN"
    SESSION_STATE_CONFLICT = "SESSION_STATE_CONFLICT"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    UNAUTHORIZED_QA_ACCESS = "UNAUTHORIZED_QA_ACCESS"
    INTAKE_UPSTREAM_ERROR = "INTAKE_UPSTREAM_ERROR"


class InterviewAppError(Exception):
    """Safe Diagnostic 準拠の構造化アプリケーション例外 (生PII・APIキーを一切含めない)."""

    def __init__(
        self,
        error_code: ErrorCode,
        user_message: str,
        status_code: int = 400,
        retryable: bool = False,
        answer_preserved: bool = False,
        safe_diagnostic: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(user_message)
        self.error_code = error_code
        self.user_message = user_message
        self.status_code = status_code
        self.retryable = retryable
        self.answer_preserved = answer_preserved
        self.safe_diagnostic = safe_diagnostic or {}

    def to_payload(self, correlation_id: str) -> Dict[str, Any]:
        return {
            "error_code": self.error_code.value,
            "user_message": self.user_message,
            "retryable": self.retryable,
            "answer_preserved": self.answer_preserved,
            "correlation_id": correlation_id,
            "safe_diagnostic": self.safe_diagnostic,
        }


class LLMProviderFailure(Exception):
    """LLM Gateway 内部で Primary -> Secondary 切替判断に使う分類済みプロバイダ例外."""

    def __init__(
        self,
        provider: str,
        error_code: ErrorCode,
        http_status: Optional[int] = None,
        retryable_on_same_provider: bool = False,
        critical_ops_alert: bool = False,
        reason_subcode: str = "UNKNOWN",
    ) -> None:
        super().__init__(f"{provider}:{error_code.value}:{reason_subcode}")
        self.provider = provider
        self.error_code = error_code
        self.http_status = http_status
        self.retryable_on_same_provider = retryable_on_same_provider
        self.critical_ops_alert = critical_ops_alert
        self.reason_subcode = reason_subcode
