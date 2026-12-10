from __future__ import annotations

import asyncio
import base64
from collections import OrderedDict
import io
import json
import logging
import re
import struct
import time
import wave
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

from app.core.config import settings
from app.core.errors import ErrorCode, InterviewAppError, LLMProviderFailure
from app.schemas.interview import LLMTelemetry

logger = logging.getLogger("areavoice.interview.llm_gateway")


def _classify_http_failure(provider: str, status_code: int, body_text: str) -> LLMProviderFailure:
    """OpenAI / Gemini のHTTPエラーを厳密に分類する（429 Quota枯渇と一時RateLimitを決して混同しない）."""
    lower = (body_text or "").lower()
    if status_code == 429:
        # Gemini は1分あたりの回数制限でも「quota exceeded」という文面を返すため、
        # 「PerMinute」等を含む場合は一時的な回数制限（数秒待てば回復）として扱う。
        if "perminute" in lower or "per_minute" in lower or "per minute" in lower or "retrydelay" in lower:
            return LLMProviderFailure(
                provider=provider,
                error_code=ErrorCode.PROVIDER_RATE_LIMITED,
                http_status=429,
                retryable_on_same_provider=True,
                critical_ops_alert=False,
                reason_subcode="RATE_LIMIT_PER_MINUTE",
            )
        if (
            "insufficient_quota" in lower
            or "billing_hard_limit" in lower
            or "quota" in lower and "exceeded" in lower
            or "resource_exhausted" in lower and "billing" in lower
        ):
            return LLMProviderFailure(
                provider=provider,
                error_code=ErrorCode.PROVIDER_QUOTA_EXHAUSTED,
                http_status=429,
                retryable_on_same_provider=False,
                critical_ops_alert=True,
                reason_subcode="INSUFFICIENT_QUOTA",
            )
        return LLMProviderFailure(
            provider=provider,
            error_code=ErrorCode.PROVIDER_RATE_LIMITED,
            http_status=429,
            retryable_on_same_provider=True,
            critical_ops_alert=False,
            reason_subcode="RATE_LIMIT",
        )

    if status_code in (401, 403):
        return LLMProviderFailure(
            provider=provider,
            error_code=ErrorCode.PROVIDER_AUTH_ERROR,
            http_status=status_code,
            retryable_on_same_provider=False,
            critical_ops_alert=True,
            reason_subcode="AUTH_INVALID",
        )

    return LLMProviderFailure(
        provider=provider,
        error_code=ErrorCode.PROVIDER_UNAVAILABLE,
        http_status=status_code,
        retryable_on_same_provider=(status_code >= 500),
        critical_ops_alert=(status_code >= 500),
        reason_subcode=f"HTTP_{status_code}",
    )


class MultiLLMGateway:
    """OpenAI ⇄ Google Gemini 相互自動フェイルオーバー + 決定論セーフティネット付き LLM Gateway."""

    def __init__(
        self,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        primary_provider: Optional[str] = None,
        secondary_provider: Optional[str] = None,
        openai_api_key: Optional[str] = None,
        gemini_api_key: Optional[str] = None,
        turn_timeout_seconds: Optional[float] = None,
    ) -> None:
        self._transport = transport
        self.primary_provider = (primary_provider or settings.LLM_PRIMARY_PROVIDER or "openai").lower()
        self.secondary_provider = (secondary_provider or settings.LLM_SECONDARY_PROVIDER or "gemini").lower()
        self.openai_api_key = openai_api_key if openai_api_key is not None else settings.OPENAI_API_KEY
        self.gemini_api_key = gemini_api_key if gemini_api_key is not None else settings.GEMINI_API_KEY
        self.turn_timeout = turn_timeout_seconds or settings.LLM_TURN_TIMEOUT_SECONDS
        self.ops_alerts: List[Dict[str, Any]] = []
        self._resolved_gemini_model: Optional[str] = None
        self._quota_cooldown_until: Dict[str, float] = {}

    def _provider_has_credentials(self, provider: str) -> bool:
        if provider == "openai":
            return bool((self.openai_api_key or "").strip())
        if provider == "gemini":
            return bool((self.gemini_api_key or "").strip())
        return provider == "deterministic"

    def _ordered_live_providers(self) -> List[str]:
        now = time.monotonic()
        active: List[str] = []
        cooled: List[str] = []
        for p in (self.primary_provider, self.secondary_provider):
            if p in ("openai", "gemini") and p not in active and p not in cooled and self._provider_has_credentials(p):
                if self._quota_cooldown_until.get(p, 0.0) > now:
                    cooled.append(p)
                else:
                    active.append(p)
        return active + cooled

    def get_diagnostics(self) -> Dict[str, Any]:
        """APIキー文字列を一切露出させず、プロバイダ稼働構成とアラート履歴のみを返す."""
        return {
            "primary_provider": self.primary_provider,
            "secondary_provider": self.secondary_provider,
            "openai_configured": self._provider_has_credentials("openai"),
            "gemini_configured": self._provider_has_credentials("gemini"),
            "active_live_chain": self._ordered_live_providers(),
            "deterministic_fallback_ready": True,
            "turn_timeout_seconds": self.turn_timeout,
            "recent_ops_alerts": list(self.ops_alerts[-20:]),
        }

    @staticmethod
    def _build_strict_timeout(total_sec: float) -> httpx.Timeout:
        conn_sec = min(4.0, max(1.0, total_sec * 0.5))
        return httpx.Timeout(timeout=total_sec, connect=conn_sec)

    def _record_ops_alert(self, failure: LLMProviderFailure) -> None:
        if failure.error_code == ErrorCode.PROVIDER_QUOTA_EXHAUSTED:
            # 無料枠枯渇・請求上限の429が返ったプロバイダは5分間優先順位を下げ、毎ターンの無駄な待ち時間を防ぐ
            self._quota_cooldown_until[failure.provider] = time.monotonic() + 300.0
        entry = {
            "provider": failure.provider,
            "error_code": failure.error_code.value,
            "reason_subcode": failure.reason_subcode,
            "critical": failure.critical_ops_alert,
            "timestamp": time.time(),
        }
        self.ops_alerts.append(entry)
        if len(self.ops_alerts) > 100:
            self.ops_alerts = self.ops_alerts[-100:]
        if failure.critical_ops_alert:
            logger.error("CRITICAL_LLM_ALERT %s", entry)
        else:
            logger.warning("LLM_PROVIDER_WARN %s", entry)

    async def generate_interviewer_question(
        self,
        system_prompt: str,
        user_prompt: str,
        deterministic_fallback_fn: Callable[[], str],
    ) -> Tuple[str, LLMTelemetry]:
        """次質問文を生成する.

        1. Primary Provider を厳格タイムアウト付きで試行（一時RateLimitのみ1回短時間再試行、Quota枯渇は0秒で即切替）。
        2. 失敗時は即座に Secondary Provider へ自動フェイルオーバー。
        3. 両方未設定または両方同時障害でも deterministic_fallback_fn により絶対にフリーズさせず進行継続する。
        """
        live_chain = self._ordered_live_providers()
        primary_failure_code: Optional[str] = None

        for idx, provider in enumerate(live_chain):
            started = time.perf_counter()
            try:
                text, p_tok, c_tok, model_name = await self._call_provider_with_transient_retry(
                    provider=provider,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    timeout_sec=self.turn_timeout,
                    json_mode=False,
                )
                cleaned = (text or "").strip()
                if not cleaned:
                    raise LLMProviderFailure(
                        provider=provider,
                        error_code=ErrorCode.AI_SCHEMA_INVALID,
                        reason_subcode="EMPTY_COMPLETION",
                    )
                elapsed_ms = int((time.perf_counter() - started) * 1000)
                return cleaned, LLMTelemetry(
                    provider=provider,
                    model=model_name,
                    latency_ms=elapsed_ms,
                    prompt_tokens=p_tok,
                    completion_tokens=c_tok,
                    fallback_triggered=(idx > 0),
                    primary_failure_code=primary_failure_code,
                )
            except LLMProviderFailure as fail:
                self._record_ops_alert(fail)
                if idx == 0:
                    primary_failure_code = f"{fail.provider}:{fail.error_code.value}"
                continue

        # セーフティネット: 全ライブプロバイダ未設定または同時障害時は決定論テンプレート質問へ安全遷移
        fallback_q = deterministic_fallback_fn()
        return fallback_q, LLMTelemetry(
            provider="deterministic_fallback",
            model="controller-safe-template-v2",
            latency_ms=1,
            prompt_tokens=0,
            completion_tokens=0,
            fallback_triggered=bool(primary_failure_code),
            primary_failure_code=primary_failure_code,
        )

    @staticmethod
    def _parse_lenient_json_object(raw_text: str) -> Dict[str, Any]:
        """コードフェンス・思考断片・文字列内改行・末尾カンマを許容して安全にJSON辞書へ変換する."""
        cleaned = (raw_text or "").strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.I)
            cleaned = re.sub(r"\s*```$", "", cleaned)
        start_brace = cleaned.find("{")
        end_brace = cleaned.rfind("}")
        if start_brace != -1 and end_brace != -1 and end_brace > start_brace:
            cleaned = cleaned[start_brace : end_brace + 1]
        try:
            parsed = json.loads(cleaned, strict=False)
        except Exception:
            repaired = re.sub(r",\s*([}\]])", r"\1", cleaned)
            parsed = json.loads(repaired, strict=False)
        if not isinstance(parsed, dict):
            raise ValueError("Expected JSON object")
        return parsed

    async def generate_structured_json(
        self,
        system_prompt: str,
        user_prompt: str,
        timeout_sec: Optional[float] = None,
    ) -> Optional[Tuple[Dict[str, Any], LLMTelemetry]]:
        """構造化JSON推論を実行する（JSON整形エラー時はGemini別モデルで即時リトライし定型文落下を防ぐ）."""
        live_chain = self._ordered_live_providers()
        primary_failure_code: Optional[str] = None
        eff_timeout = timeout_sec or settings.LLM_EXTRACTOR_TIMEOUT_SECONDS
        now_mono = time.monotonic()

        for idx, provider in enumerate(live_chain):
            if (
                idx > 0
                and self._transport is None
                and self._quota_cooldown_until.get(provider, 0.0) > now_mono
            ):
                continue
            started = time.perf_counter()
            try:
                text, p_tok, c_tok, model_name = await self._call_provider_with_transient_retry(
                    provider=provider,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    timeout_sec=eff_timeout,
                    json_mode=True,
                )
                try:
                    parsed = self._parse_lenient_json_object(text)
                except Exception:
                    if provider == "gemini" and self._transport is None:
                        alt_text, p_tok, c_tok, model_name = await self._call_gemini_chat(
                            system_prompt=system_prompt,
                            user_prompt=user_prompt,
                            timeout_sec=eff_timeout,
                            json_mode=True,
                            override_model="gemini-3-flash-preview",
                        )
                        parsed = self._parse_lenient_json_object(alt_text)
                    else:
                        raise
                elapsed_ms = int((time.perf_counter() - started) * 1000)
                return parsed, LLMTelemetry(
                    provider=provider,
                    model=model_name,
                    latency_ms=elapsed_ms,
                    prompt_tokens=p_tok,
                    completion_tokens=c_tok,
                    fallback_triggered=(idx > 0),
                    primary_failure_code=primary_failure_code,
                )
            except LLMProviderFailure as fail:
                self._record_ops_alert(fail)
                if idx == 0:
                    primary_failure_code = f"{fail.provider}:{fail.error_code.value}"
            except Exception:
                if idx == 0:
                    primary_failure_code = f"{provider}:AI_SCHEMA_INVALID"
        return None

    async def transcribe_audio(
        self,
        audio_bytes: bytes,
        filename: str,
        mime_type: str,
        area_vocabulary_hint: str = "",
    ) -> Tuple[str, str]:
        """スマホ音声入力を文字起こしする（OpenAI STT -> Gemini Multimodal Audio の2段フェイルオーバー）."""
        if not audio_bytes:
            raise InterviewAppError(
                ErrorCode.STT_TRANSCRIBE_FAILED,
                "音声データが空でした。もう一度マイクボタンを押してお話しいただくか、文字入力をご利用ください。",
                status_code=400,
                retryable=True,
            )

        errors_seen: List[str] = []
        silence_hallucinations = (
            "ご視聴ありがとうございました",
            "チャンネル登録",
            "字幕",
            "thank you for watching",
            "無音",
        )
        stt_order = (
            self._ordered_live_providers()
            if self._transport is None
            else ["openai", "gemini"]
        )
        # 文字起こしは会話AIとは別の優先順にできる（STT_PRIMARY_PROVIDER）。キーの無いAIは下のループで自動的に飛ばされる。
        stt_first = (getattr(settings, "STT_PRIMARY_PROVIDER", "") or "").strip().lower()
        if stt_first in ("openai", "gemini"):
            stt_order = [stt_first] + [p for p in stt_order if p != stt_first]
            if stt_first == "openai" and "gemini" not in stt_order:
                stt_order.append("gemini")
        for stt_prov in stt_order:
            if stt_prov == "openai" and self._provider_has_credentials("openai"):
                try:
                    text = await self._call_openai_stt(
                        audio_bytes=audio_bytes,
                        filename=filename,
                        mime_type=mime_type,
                        vocabulary_hint=area_vocabulary_hint,
                    )
                    cleaned_stt = text.strip()
                    if cleaned_stt and not any(h in cleaned_stt.lower() for h in silence_hallucinations):
                        return cleaned_stt, "openai"
                except LLMProviderFailure as fail:
                    self._record_ops_alert(fail)
                    errors_seen.append(f"openai:{fail.error_code.value}")
            elif stt_prov == "gemini" and self._provider_has_credentials("gemini"):
                # 文字起こし専用モデルが回数上限・障害のときは、会話用モデル（余裕がある）で文字起こしし直す。
                stt_model = getattr(settings, "GEMINI_STT_MODEL", "") or ""
                chat_model = self._resolved_gemini_model or settings.GEMINI_INTERVIEW_MODEL
                model_chain: List[Optional[str]] = [stt_model or None]
                if chat_model and chat_model != stt_model:
                    model_chain.append(chat_model)
                for idx, model_name in enumerate(model_chain):
                    try:
                        text = await self._call_gemini_audio_stt(
                            audio_bytes=audio_bytes,
                            mime_type=mime_type,
                            vocabulary_hint=area_vocabulary_hint,
                            model_override=model_name,
                        )
                        cleaned_stt = text.strip()
                        if cleaned_stt and not any(h in cleaned_stt.lower() for h in silence_hallucinations):
                            return cleaned_stt, "gemini"
                        break  # 正常応答だが中身が空＝本当に聞き取れなかった
                    except LLMProviderFailure as fail:
                        if fail.error_code == ErrorCode.PROVIDER_RATE_LIMITED and idx == len(model_chain) - 1:
                            # 最後の候補が一時的な回数制限なら、少し待って1回だけ再試行
                            await asyncio.sleep(2.0)
                            try:
                                text = await self._call_gemini_audio_stt(
                                    audio_bytes=audio_bytes,
                                    mime_type=mime_type,
                                    vocabulary_hint=area_vocabulary_hint,
                                    model_override=model_name,
                                )
                                cleaned_stt = text.strip()
                                if cleaned_stt and not any(h in cleaned_stt.lower() for h in silence_hallucinations):
                                    return cleaned_stt, "gemini"
                                break
                            except LLMProviderFailure as fail2:
                                fail = fail2
                        if fail.error_code != ErrorCode.PROVIDER_RATE_LIMITED:
                            self._record_ops_alert(fail)
                        errors_seen.append(f"gemini[{model_name or 'default'}]:{fail.error_code.value}")

        raise InterviewAppError(
            ErrorCode.STT_TRANSCRIBE_FAILED,
            (
                "音声が聞き取れなかったか無音でした。もう一度マイクボタンを押してお話しいただくか、文字入力をご利用ください。"
                if not errors_seen
                else "ただいま音声の文字起こしが混み合っています。数秒おいてもう一度お話しいただくか、文字入力をご利用ください。"
            ),
            status_code=400 if not errors_seen else 503,
            retryable=True,
            safe_diagnostic={"attempted_stt_providers": errors_seen or ["silent_or_none_configured"]},
        )

    async def _call_provider_with_transient_retry(
        self,
        provider: str,
        system_prompt: str,
        user_prompt: str,
        timeout_sec: float,
        json_mode: bool,
    ) -> Tuple[str, int, int, str]:
        for attempt in range(2):
            try:
                if provider == "openai":
                    return await self._call_openai_chat(system_prompt, user_prompt, timeout_sec, json_mode)
                if provider == "gemini":
                    return await self._call_gemini_chat(system_prompt, user_prompt, timeout_sec, json_mode)
                raise LLMProviderFailure(provider, ErrorCode.PROVIDER_UNAVAILABLE, reason_subcode="UNSUPPORTED")
            except LLMProviderFailure as fail:
                # 429 insufficient_quota や認証エラーは同一プロバイダ再試行せず即座に次プロバイダへ!
                if attempt == 0 and fail.retryable_on_same_provider:
                    await asyncio.sleep(0.25)
                    continue
                raise
        raise LLMProviderFailure(provider, ErrorCode.PROVIDER_UNAVAILABLE)

    async def _call_openai_chat(
        self, system_prompt: str, user_prompt: str, timeout_sec: float, json_mode: bool
    ) -> Tuple[str, int, int, str]:
        model = settings.OPENAI_EXTRACTOR_MODEL if json_mode else settings.OPENAI_INTERVIEW_MODEL
        url = f"{settings.OPENAI_API_BASE.rstrip('/')}/chat/completions"
        is_reasoning_family = model.lower().startswith(("o1", "o3", "o4", "gpt-5"))
        max_tok = 1400 if json_mode else 360
        payload: Dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if is_reasoning_family:
            payload["max_completion_tokens"] = max_tok * 3
        else:
            payload["temperature"] = 0.3 if json_mode else 0.5
            payload["max_tokens"] = max_tok
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        try:
            async with httpx.AsyncClient(
                timeout=self._build_strict_timeout(timeout_sec), transport=self._transport
            ) as client:
                resp = await client.post(
                    url,
                    headers={
                        "Authorization": f"Bearer {self.openai_api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
        except httpx.TimeoutException as exc:
            raise LLMProviderFailure(
                "openai", ErrorCode.PROVIDER_TIMEOUT, retryable_on_same_provider=False, reason_subcode="TIMEOUT"
            ) from exc
        except httpx.HTTPError as exc:
            raise LLMProviderFailure(
                "openai", ErrorCode.PROVIDER_UNAVAILABLE, retryable_on_same_provider=False, reason_subcode="NETWORK"
            ) from exc

        if resp.status_code >= 400:
            raise _classify_http_failure("openai", resp.status_code, resp.text)

        data = resp.json()
        content = data["choices"][0]["message"]["content"]
        usage = data.get("usage") or {}
        return (
            str(content or ""),
            int(usage.get("prompt_tokens") or 0),
            int(usage.get("completion_tokens") or 0),
            model,
        )

    async def _discover_available_gemini_flash_model(self, client: httpx.AsyncClient) -> Optional[str]:
        """設定モデル名が世代交代等で 404 を返した場合、利用可能な最新 Flash モデルを自動解決する."""
        list_url = f"{settings.GEMINI_API_BASE.rstrip('/')}/models"
        try:
            resp = await client.get(list_url, headers={"x-goog-api-key": self.gemini_api_key})
            if resp.status_code >= 400:
                return None
            models = resp.json().get("models") or []
            candidates: List[str] = []
            for m in models:
                methods = m.get("supportedGenerationMethods") or []
                raw_name = str(m.get("name") or "")
                short_name = raw_name.replace("models/", "")
                lower_n = short_name.lower()
                if (
                    "generateContent" in methods
                    and "gemini" in lower_n
                    and "flash" in lower_n
                    and not any(x in lower_n for x in ("tts", "image", "vision", "8b", "lite"))
                ):
                    candidates.append(short_name)
            for preferred in ("gemini-3.5-flash", "gemini-3.8-flash", "gemini-flash-latest"):
                if preferred in candidates:
                    return preferred
            if candidates:
                return sorted(candidates, reverse=True)[0]
        except Exception:
            return None
        return None

    async def _call_gemini_chat(
        self,
        system_prompt: str,
        user_prompt: str,
        timeout_sec: float,
        json_mode: bool,
        override_model: Optional[str] = None,
    ) -> Tuple[str, int, int, str]:
        configured_model = settings.GEMINI_EXTRACTOR_MODEL if json_mode else settings.GEMINI_INTERVIEW_MODEL
        model = override_model or self._resolved_gemini_model or configured_model
        gen_cfg: Dict[str, Any] = {
            "temperature": 0.35 if json_mode else 0.55,
            "maxOutputTokens": 2048 if json_mode else 1200,
        }
        if json_mode:
            gen_cfg["responseMimeType"] = "application/json"
        # Gemini 2.5 / 3 / 3.5 Flash の内部長考（thoughtsTokenCount：4〜7秒遅延）をオフにして応答を約3倍高速化
        if any(tag in model.lower() for tag in ("gemini-2.5", "gemini-3")):
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}

        payload: Dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": gen_cfg,
        }

        try:
            async with httpx.AsyncClient(
                timeout=self._build_strict_timeout(timeout_sec), transport=self._transport
            ) as client:
                url = f"{settings.GEMINI_API_BASE.rstrip('/')}/models/{model}:generateContent"
                resp = await client.post(
                    url,
                    headers={
                        "x-goog-api-key": self.gemini_api_key,
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
                if resp.status_code == 400 and "thinkingConfig" in gen_cfg and "thinking" in (resp.text or "").lower():
                    gen_cfg_no_think = {k: v for k, v in gen_cfg.items() if k != "thinkingConfig"}
                    payload["generationConfig"] = gen_cfg_no_think
                    resp = await client.post(
                        url,
                        headers={
                            "x-goog-api-key": self.gemini_api_key,
                            "Content-Type": "application/json",
                        },
                        json=payload,
                    )
                if resp.status_code == 404:
                    discovered = await self._discover_available_gemini_flash_model(client)
                    if discovered and discovered != model:
                        self._resolved_gemini_model = discovered
                        model = discovered
                        retry_url = f"{settings.GEMINI_API_BASE.rstrip('/')}/models/{model}:generateContent"
                        resp = await client.post(
                            retry_url,
                            headers={
                                "x-goog-api-key": self.gemini_api_key,
                                "Content-Type": "application/json",
                            },
                            json=payload,
                        )
                if self._transport is None and resp.status_code in (404, 429, 503):
                    for alt_model in (
                        "gemini-3.5-flash",
                        "gemini-3.8-flash",
                        "gemini-3-flash-preview",
                    ):
                        if alt_model == model:
                            continue
                        alt_url = f"{settings.GEMINI_API_BASE.rstrip('/')}/models/{alt_model}:generateContent"
                        alt_resp = await client.post(
                            alt_url,
                            headers={
                                "x-goog-api-key": self.gemini_api_key,
                                "Content-Type": "application/json",
                            },
                            json=payload,
                        )
                        if alt_resp.status_code < 400:
                            self._resolved_gemini_model = alt_model
                            model = alt_model
                            resp = alt_resp
                            break
        except httpx.TimeoutException as exc:
            if self._transport is None and override_model != "gemini-3.8-flash":
                return await self._call_gemini_chat(
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    timeout_sec=12.0,
                    json_mode=json_mode,
                    override_model="gemini-3.8-flash",
                )
            raise LLMProviderFailure(
                "gemini", ErrorCode.PROVIDER_TIMEOUT, retryable_on_same_provider=False, reason_subcode="TIMEOUT"
            ) from exc
        except httpx.HTTPError as exc:
            raise LLMProviderFailure(
                "gemini", ErrorCode.PROVIDER_UNAVAILABLE, retryable_on_same_provider=False, reason_subcode="NETWORK"
            ) from exc

        if resp.status_code >= 400:
            raise _classify_http_failure("gemini", resp.status_code, resp.text)

        data = resp.json()
        candidates = data.get("candidates") or []
        if not candidates:
            raise LLMProviderFailure("gemini", ErrorCode.AI_SCHEMA_INVALID, reason_subcode="NO_CANDIDATES")
        parts = (candidates[0].get("content") or {}).get("parts") or []
        visible_parts = [p for p in parts if not p.get("thought")] or parts
        text = "".join(str(p.get("text") or "") for p in visible_parts)
        usage = data.get("usageMetadata") or {}
        return (
            text,
            int(usage.get("promptTokenCount") or 0),
            int(usage.get("candidatesTokenCount") or 0),
            model,
        )

    async def _call_openai_stt(
        self, audio_bytes: bytes, filename: str, mime_type: str, vocabulary_hint: str
    ) -> str:
        url = f"{settings.OPENAI_API_BASE.rstrip('/')}/audio/transcriptions"
        prompt_hint = f"地域・施設名の表記ヒント: {vocabulary_hint}" if vocabulary_hint else ""
        try:
            async with httpx.AsyncClient(timeout=15.0, transport=self._transport) as client:
                resp = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {self.openai_api_key}"},
                    data={
                        "model": settings.OPENAI_STT_MODEL,
                        "language": "ja",
                        "prompt": prompt_hint[:220],
                    },
                    files={"file": (filename or "voice.webm", audio_bytes, mime_type.replace("audio/mp4", "audio/m4a") if mime_type else "audio/webm")},
                )
        except httpx.TimeoutException as exc:
            raise LLMProviderFailure("openai", ErrorCode.PROVIDER_TIMEOUT, reason_subcode="STT_TIMEOUT") from exc
        except httpx.HTTPError as exc:
            raise LLMProviderFailure("openai", ErrorCode.PROVIDER_UNAVAILABLE, reason_subcode="STT_NETWORK") from exc

        if resp.status_code >= 400:
            raise _classify_http_failure("openai", resp.status_code, resp.text)

        data = resp.json()
        return str(data.get("text") or "")

    async def _call_gemini_audio_stt(
        self,
        audio_bytes: bytes,
        mime_type: str,
        vocabulary_hint: str,
        model_override: Optional[str] = None,
    ) -> str:
        model = (
            model_override
            or getattr(settings, "GEMINI_STT_MODEL", "")
            or self._resolved_gemini_model
            or settings.GEMINI_INTERVIEW_MODEL
        )
        url = f"{settings.GEMINI_API_BASE.rstrip('/')}/models/{model}:generateContent"
        b64_audio = base64.b64encode(audio_bytes).decode("ascii")
        instruction = (
            "あなたは日本語の文字起こし専用ツールです。添付音声で話されている日本語を、"
            "要約・意訳・翻訳・補足をせず、話された言葉どおりに日本語で書き起こしてください。"
            "出力は書き起こした本文だけにし、前置き・説明・引用符・話者名・タイムスタンプは付けないでください。"
            "日本語以外の言語に訳したり、聞こえない内容を推測で補ったりしないでください。"
            "人の声が聞き取れない・無音の場合は、何も出力しないでください（空文字）。"
            f" 地名・施設名などの固有名詞の参考: {vocabulary_hint}"
        )
        stt_gen_cfg: Dict[str, Any] = {"temperature": 0.0, "maxOutputTokens": 8192}
        if any(tag in model.lower() for tag in ("gemini-2.5", "gemini-3")):
            stt_gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
        payload = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"text": instruction},
                        {"inlineData": {"mimeType": mime_type.replace("audio/mp4", "audio/m4a") if mime_type else "audio/webm", "data": b64_audio}},
                    ],
                }
            ],
            "generationConfig": stt_gen_cfg,
        }
        # 音声が長いほど処理に時間がかかるため、待ち時間を長さに合わせて延ばす（約20秒〜60秒）
        stt_timeout = min(60.0, 20.0 + len(audio_bytes) / 25000.0)
        try:
            async with httpx.AsyncClient(timeout=stt_timeout, transport=self._transport) as client:
                resp = await client.post(
                    url,
                    headers={"x-goog-api-key": self.gemini_api_key, "Content-Type": "application/json"},
                    json=payload,
                )
                if resp.status_code == 400 and "thinkingConfig" in stt_gen_cfg and "thinking" in (resp.text or "").lower():
                    payload["generationConfig"] = {"temperature": 0.0, "maxOutputTokens": 8192}
                    resp = await client.post(
                        url,
                        headers={"x-goog-api-key": self.gemini_api_key, "Content-Type": "application/json"},
                        json=payload,
                    )
        except httpx.TimeoutException as exc:
            raise LLMProviderFailure("gemini", ErrorCode.PROVIDER_TIMEOUT, reason_subcode="STT_TIMEOUT") from exc
        except httpx.HTTPError as exc:
            raise LLMProviderFailure("gemini", ErrorCode.PROVIDER_UNAVAILABLE, reason_subcode="STT_NETWORK") from exc

        if resp.status_code >= 400:
            raise _classify_http_failure("gemini", resp.status_code, resp.text)

        data = resp.json()
        candidates = data.get("candidates") or []
        parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
        # 「考えている途中のメモ」（thought）は書き起こしに混ぜない
        text = "".join(str(p.get("text") or "") for p in parts if not p.get("thought"))
        return self._strip_stt_meta_commentary(text)

    @staticmethod
    def _strip_stt_meta_commentary(text: str) -> str:
        """書き起こしに紛れ込んだ英語の独り言（例: wait, let's check the audio）や矢印を取り除く."""
        raw = text or ""
        # AI の独り言が混ざった出力は中身も信用できないので、空として扱い「もう一度」を促す
        if re.search(r"(?i)\b(let'?s|wait|check|audio|transcri\w*|hmm|actually)\b", raw) and re.search(
            r"[A-Za-z]{3,}[ ,]+[A-Za-z]{3,}", raw
        ):
            return ""
        cleaned = re.sub(r"[A-Za-z][A-Za-z ,'\"!?:;.\-]{11,}", " ", raw)
        cleaned = cleaned.replace("->", " ")
        cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
        return cleaned.strip()

    async def extract_spot_names(self, question_text: str, answer_texts: List[str]) -> List[str]:
        """直前の会話から、回答者が挙げたお店・施設・場所の名前を取り出す（地図ピンの名前の初期値用）."""
        convo = "\n".join(f"回答: {a}" for a in answer_texts if a.strip())
        if not convo:
            return []
        system_prompt = (
            "あなたは会話から固有の場所名を取り出すツールです。"
            "回答者が実際に名前を挙げたお店・施設・公園・道・駅などの名前だけを、挙げられた順に取り出してください。"
            "質問者が例として挙げただけの名前や、一般的な言葉（スーパー、病院 など）は含めません。"
            '出力は {"names": ["名前1", "名前2"]} の JSON だけにしてください。最大6件。'
        )
        user_prompt = f"質問: {question_text}\n{convo}"
        try:
            res = await self.generate_structured_json(system_prompt, user_prompt, timeout_sec=8.0)
        except Exception:
            return []
        if not res:
            return []
        raw = res[0].get("names") if isinstance(res[0], dict) else None
        out: List[str] = []
        for n in raw or []:
            name = str(n or "").strip()[:30]
            if name and name not in out:
                out.append(name)
        return out[:6]

    @staticmethod
    def _wrap_pcm16_to_wav(pcm_bytes: bytes, sample_rate: int = 24000, channels: int = 1) -> bytes:
        """Gemini TTS の 16bit Linear PCM バイト列に標準 RIFF/WAVE ヘッダを付与し全ブラウザ再生可能にする."""
        bits_per_sample = 16
        byte_rate = sample_rate * channels * (bits_per_sample // 8)
        block_align = channels * (bits_per_sample // 8)
        data_size = len(pcm_bytes)
        header = struct.pack(
            "<4sI4s4sIHHIIHH4sI",
            b"RIFF",
            36 + data_size,
            b"WAVE",
            b"fmt ",
            16,
            1,  # PCM
            channels,
            sample_rate,
            byte_rate,
            block_align,
            bits_per_sample,
            b"data",
            data_size,
        )
        return header + pcm_bytes

    @staticmethod
    def _apply_wav_formant_pitch_shift(wav_bytes: bytes, pitch_factor: float) -> bytes:
        """WAVヘッダのサンプルレート倍率で声道サイズ（フォルマント）とピッチを劣化ゼロで高め、可愛いマスコット声にする."""
        try:
            with wave.open(io.BytesIO(wav_bytes), "rb") as rf:
                ch = rf.getnchannels()
                sw = rf.getsampwidth()
                sr = rf.getframerate()
                frames = rf.readframes(rf.getnframes())
            # 音量を聞き取りやすい大きさまで持ち上げる（Gemini TTS の出力は小さめのため）
            frames = MultiLLMGateway._boost_pcm16_loudness(frames) if sw == 2 else frames
            out_buf = io.BytesIO()
            with wave.open(out_buf, "wb") as wf:
                wf.setnchannels(ch)
                wf.setsampwidth(sw)
                rate = sr if abs(pitch_factor - 1.0) < 0.01 else int(round(sr * pitch_factor))
                wf.setframerate(rate)
                wf.writeframes(frames)
            return out_buf.getvalue()
        except Exception:
            return wav_bytes

    @staticmethod
    def _boost_pcm16_loudness(frames: bytes, target_rms: float = 0.22, max_gain: float = 8.0) -> bytes:
        """16bit PCM の平均音量を target_rms（約 -13dBFS）までそろえ、音割れはソフトリミッターで防ぐ."""
        import array
        import math
        import sys as _sys

        samples = array.array("h")
        samples.frombytes(frames[: len(frames) - (len(frames) % 2)])
        if _sys.byteorder != "little":
            samples.byteswap()
        n = len(samples)
        if n == 0:
            return frames
        sq = 0.0
        for v in samples:
            sq += v * v
        rms = math.sqrt(sq / n) / 32768.0
        if rms < 1e-4:
            return frames
        gain = min(target_rms / rms, max_gain)
        if gain <= 1.05:
            return frames
        knee = 0.75
        span = 1.0 - knee
        out = array.array("h", bytes(2 * n))
        for i, v in enumerate(samples):
            y = v * gain / 32768.0
            a = abs(y)
            if a > knee:
                a = knee + span * math.tanh((a - knee) / span)
                y = a if y > 0 else -a
            out[i] = max(-32768, min(32767, int(y * 32767.0)))
        if _sys.byteorder != "little":
            out.byteswap()
        return out.tobytes()

    @staticmethod
    def clean_mascot_tts_text(raw_text: str) -> str:
        clean = re.sub(r"[📍🎤🗺️✨🎁💡⚠️]+", "", (raw_text or "").strip())
        clean = re.sub(r"※[^\n]*", "", clean).strip()  # 「※」で始まる補足（回答例・ピン案内）は画面表示だけで読み上げない
        clean = re.sub(r"(?m)^\s*・[^\n]*$", "", clean).strip()  # ガイドの箇条書きも画面表示だけ
        clean = re.sub(r"[（(]例[：:][^）)]*[）)]", "", clean).strip()
        # 大田区・蒲田周辺の難読地名・店舗名の音声読み上げ補正（画面表示テキストは漢字のまま、音声合成のみ正確な読みへ変換）
        clean = re.sub(r"歓迎\s*[（(]\s*ホアンヨン\s*[）)]", "ホアンヨン", clean)
        clean = re.sub(r"(?<![大ご])歓迎", "ホアンヨン", clean)
        clean = re.sub(r"你好\s*[（(]\s*ニーハオ\s*[）)]", "ニーハオ", clean)
        clean = clean.replace("你好", "ニーハオ")
        clean = re.sub(r"とんかつ檍\s*[（(]\s*あおき\s*[）)]", "とんかつあおき", clean)
        clean = clean.replace("とんかつ檍", "とんかつあおき")
        clean = re.sub(r"鶴渡公園\s*[（(]\s*つるわたしこうえん\s*[）)]", "つるわたしこうえん", clean)
        clean = re.sub(r"稗田神社\s*[（(]\s*ひえだじんじゃ\s*[）)]", "ひえだじんじゃ", clean)
        tts_reading_pairs = (
            ("多摩堤通り", "たまづつみどおり"),
            ("玉堤通り", "たまづつみどおり"),
            ("多摩堤", "たまづつみ"),
            ("玉堤", "たまづつみ"),
            ("南蒲小学校", "なんぶしょうがっこう"),
            ("南蒲", "なんぶ"),
            ("東蒲小学校", "ひがしかましょうがっこう"),
            ("東蒲中学校", "ひがしかまちゅうがっこう"),
            ("東蒲", "ひがしかま"),
            ("出雲小学校", "いずもしょうがっこう"),
            ("相生小学校", "あいおいしょうがっこう"),
            ("道塚小学校", "みちづかしょうがっこう"),
            ("道塚", "みちづか"),
            ("女塚", "おなづか"),
            ("御園中学校", "みそのちゅうがっこう"),
            ("御園公園", "みそのこうえん"),
            ("御園神社", "みそのじんじゃ"),
            ("御園", "みその"),
            ("雑色駅", "ぞうしきえき"),
            ("雑色商店街", "ぞうしきしょうてんがい"),
            ("雑色", "ぞうしき"),
            ("糀谷", "こうじや"),
            ("萩中", "はぎなか"),
            ("呑川緑道", "のみかわりょくどう"),
            ("呑川", "のみかわ"),
            ("稗田神社", "ひえだじんじゃ"),
            ("鶴渡公園", "つるわたしこうえん"),
            ("鶴渡", "つるわたし"),
            ("名代 富士そば", "なだい ふじそば"),
            ("名代富士そば", "なだいふじそば"),
        )
        for src_word, reading in tts_reading_pairs:
            clean = clean.replace(src_word, reading)
        clean = re.sub(r"\s+", " ", clean)[:460]
        return clean

    def prewarm_mascot_speech_background(self, raw_text: str) -> None:
        """応答テキスト確定直後にバックグラウンドで音声合成を先行開始し、ブラウザ再生までの体感を高速化する."""
        if self._transport is not None or not self._provider_has_credentials("gemini"):
            return
        if not bool(getattr(settings, "MASCOT_TTS_PREWARM", False)):
            return  # 上限節約のため既定オフ（回答者が実際に聞くときだけ生成する）
        clean = self.clean_mascot_tts_text(raw_text)
        if not clean:
            return
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self.synthesize_mascot_speech_wav(clean, pitch_preset="kotori"))
        except RuntimeError:
            pass

    async def synthesize_mascot_speech_wav(
        self, raw_text: str, pitch_preset: str = "kotori"
    ) -> Optional[bytes]:
        """小鳥マスコット用に質問文をフォルマント変換済みの可愛いマスコット声（WAV）へ変換する（重複排除＆キャッシュ付）."""
        if not self._provider_has_credentials("gemini"):
            return None
        clean = self.clean_mascot_tts_text(raw_text)
        if not clean:
            return None

        preset_factors = {
            "kotori": 1.22,   # +3.4半音：まるっこい小鳥らしい明るく可愛いマスコット声（標準）
            "piyoko": 1.30,   # +4.5半音：さらに高めのマスコット・小動物風
            "gentle": 1.14,   # +2.3半音：ほんのり高めの優しい声
        }
        factor = preset_factors.get(pitch_preset, 1.22)

        cache: OrderedDict[str, bytes] = getattr(self, "_tts_wav_cache", None)  # type: ignore[assignment]
        if cache is None:
            cache = OrderedDict()
            setattr(self, "_tts_wav_cache", cache)
        if clean in cache:
            cache.move_to_end(clean)
            return self._apply_wav_formant_pitch_shift(cache[clean], factor)

        cooldown_until = float(getattr(self, "_tts_quota_cooldown_until", 0.0) or 0.0)
        if self._transport is None and time.monotonic() < cooldown_until:
            return None

        inflight: Dict[str, asyncio.Task[Optional[bytes]]] = getattr(self, "_tts_inflight", None)  # type: ignore[assignment]
        if inflight is None:
            inflight = {}
            setattr(self, "_tts_inflight", inflight)
        existing_task = inflight.get(clean)
        if existing_task is not None and not existing_task.done():
            base_res = await existing_task
            return self._apply_wav_formant_pitch_shift(base_res, factor) if base_res else None

        async def _run_synthesis() -> Optional[bytes]:
            # ② Google Cloud Text-to-Speech（TTS_PROVIDER=google_cloud のときだけ優先。失敗したら下の Gemini へ）
            if (getattr(settings, "TTS_PROVIDER", "gemini") or "gemini").strip().lower() == "google_cloud":
                cloud_wav = await self._synthesize_google_cloud_tts(clean)
                if cloud_wav:
                    cache[clean] = cloud_wav
                    while len(cache) > 96:
                        cache.popitem(last=False)
                    return cloud_wav

            tts_model = getattr(settings, "GEMINI_TTS_MODEL", "gemini-3.8-flash-lite-tts")
            tts_voice = getattr(settings, "GEMINI_TTS_VOICE", "Zephyr")
            fallback_raw = getattr(settings, "GEMINI_TTS_FALLBACK_MODELS", "") or ""
            fallback_models = [m.strip() for m in fallback_raw.split(",") if m.strip()]
            all_models = list(dict.fromkeys([tts_model, *fallback_models]))
            # ① モデルごとの上限待ち（429）を記録し、上限中のモデルは飛ばして次のモデルで読み上げる
            model_cooldown: Dict[str, float] = getattr(self, "_tts_model_cooldown_until", None)  # type: ignore[assignment]
            if model_cooldown is None:
                model_cooldown = {}
                setattr(self, "_tts_model_cooldown_until", model_cooldown)
            now_mono = time.monotonic()
            models_to_try = [m for m in all_models if model_cooldown.get(m, 0.0) <= now_mono]
            payload: Dict[str, Any] = {
                "contents": [{"parts": [{"text": clean}]}],
                "generationConfig": {
                    "responseModalities": ["AUDIO"],
                    "speechConfig": {
                        "voiceConfig": {
                            "prebuiltVoiceConfig": {"voiceName": tts_voice}
                        }
                    },
                },
            }
            saw_quota_429 = False
            for mdl in dict.fromkeys(models_to_try):
                url = f"{settings.GEMINI_API_BASE.rstrip('/')}/models/{mdl}:generateContent"
                try:
                    async with httpx.AsyncClient(timeout=9.0, transport=self._transport) as client:
                        resp = await client.post(
                            url,
                            headers={"x-goog-api-key": self.gemini_api_key, "Content-Type": "application/json"},
                            json=payload,
                        )
                    if resp.status_code == 429:
                        saw_quota_429 = True
                        body_lower = (resp.text or "").lower()
                        per_minute = "perminute" in body_lower or "per_minute" in body_lower or "per minute" in body_lower
                        # 1分あたりの上限なら約1分、1日の上限なら10分間そのモデルを休ませ、次のモデルへ
                        model_cooldown[mdl] = time.monotonic() + (65.0 if per_minute else 600.0)
                        continue
                    if resp.status_code >= 400:
                        continue
                    data = resp.json()
                    candidates = data.get("candidates") or []
                    parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
                    inline = next((p.get("inlineData") for p in parts if p.get("inlineData")), None)
                    if not inline or not inline.get("data"):
                        continue
                    raw_audio = base64.b64decode(inline["data"])
                    mime = str(inline.get("mimeType") or "").lower()
                    if "wav" in mime and raw_audio[:4] == b"RIFF":
                        base_wav = raw_audio
                    else:
                        rate_match = re.search(r"rate=(\d+)", mime)
                        sr = int(rate_match.group(1)) if rate_match else 24000
                        base_wav = self._wrap_pcm16_to_wav(raw_audio, sample_rate=sr)
                    cache[clean] = base_wav
                    while len(cache) > 96:
                        cache.popitem(last=False)
                    return base_wav
                except Exception:
                    continue
            if saw_quota_429 and self._transport is None and not any(
                model_cooldown.get(m, 0.0) <= time.monotonic() for m in all_models
            ):
                # 全モデルが上限中のときだけ、短時間まとめて休む（スマホ内蔵の読み上げに任せる）
                setattr(self, "_tts_quota_cooldown_until", time.monotonic() + 25.0)
            return None

        task = asyncio.create_task(_run_synthesis())
        inflight[clean] = task
        try:
            base_wav = await task
            return self._apply_wav_formant_pitch_shift(base_wav, factor) if base_wav else None
        finally:
            inflight.pop(clean, None)


    async def _synthesize_google_cloud_tts(self, clean_text: str) -> Optional[bytes]:
        """② Google Cloud Text-to-Speech で読み上げ音声（WAV）を作る。設定・権限が無い／失敗時は None（Gemini に任せる）."""
        api_key = (getattr(settings, "GOOGLE_CLOUD_TTS_API_KEY", "") or self.gemini_api_key or "").strip()
        if not api_key:
            return None
        base = (getattr(settings, "GOOGLE_CLOUD_TTS_API_BASE", "") or "https://texttospeech.googleapis.com/v1").rstrip("/")
        voice_name = getattr(settings, "GOOGLE_CLOUD_TTS_VOICE", "ja-JP-Neural2-B") or "ja-JP-Neural2-B"
        lang = "-".join(voice_name.split("-")[:2]) if voice_name.count("-") >= 2 else "ja-JP"
        payload = {
            "input": {"text": clean_text},
            "voice": {"languageCode": lang, "name": voice_name},
            "audioConfig": {
                "audioEncoding": "LINEAR16",
                "sampleRateHertz": 24000,
                "speakingRate": float(getattr(settings, "GOOGLE_CLOUD_TTS_SPEAKING_RATE", 1.0) or 1.0),
            },
        }
        try:
            async with httpx.AsyncClient(timeout=9.0, transport=self._transport) as client:
                resp = await client.post(
                    f"{base}/text:synthesize",
                    headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                    json=payload,
                )
            if resp.status_code >= 400:
                logger.warning("GOOGLE_CLOUD_TTS_FAILED status=%s", resp.status_code)
                return None
            audio_b64 = (resp.json() or {}).get("audioContent")
            if not audio_b64:
                return None
            raw = base64.b64decode(audio_b64)
            return raw if raw[:4] == b"RIFF" else self._wrap_pcm16_to_wav(raw, sample_rate=24000)
        except Exception:
            logger.warning("GOOGLE_CLOUD_TTS_FAILED exception")
            return None


llm_gateway = MultiLLMGateway()
