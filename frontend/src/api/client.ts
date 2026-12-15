import type {
  AreaPlaceBriefItem,
  CampaignRecord,
  InterviewPlaybookConfig,
  MapPinData,
  PersonaBatchRunResponse,
  PlaybookResponsePayload,
  QuickAction,
  RespondentProfileInput,
  SessionStartResponse,
  SessionView,
  SpotWeatherRating,
  TurnSubmitResponse,
} from "../types";

const API_BASE = (import.meta.env.VITE_API_BASE_URL || "").replace(/\/$/, "");

/**
 * 文字起こし結果から、日本語の回答として不自然な文字（無音時にAIが出しがちなヒンディー語・アラビア語等）を取り除く。
 * 日本語・英数字が1文字も残らなければ空文字（＝聞き取れなかった扱い）を返す。
 */
/** 文字起こし失敗時のサーバー診断（どのAIで何が起きたか）を短い文字列にする. */
export function describeSttServerError(err: unknown): string {
  if (!(err instanceof ApiClientError)) return "";
  const tried = err.diagnostic?.attempted_stt_providers;
  const list = Array.isArray(tried) ? tried.map(String).join(",") : "";
  return `サーバー:${err.errorCode}${list ? `/${list}` : ""}`;
}

export function sanitizeJapaneseSttText(raw: string | null | undefined): string {
  const cleaned = (raw || "")
    .replace(/[^\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Latin}\p{Nd}\p{Zs}\u3000-\u303F\uFF00-\uFFEF\u30FC!-\/:-@\[-`{-~]/gu, "")
    .replace(/\s+/g, " ")
    .trim();
  if (!/[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}A-Za-z0-9０-９]/u.test(cleaned)) return "";
  return cleaned;
}

export class ApiClientError extends Error {
  public readonly errorCode: string;
  public readonly retryable: boolean;
  public readonly answerPreserved: boolean;
  public readonly correlationId?: string;
  public readonly diagnostic?: Record<string, unknown>;

  constructor(
    message: string,
    errorCode = "NETWORK_OR_TIMEOUT",
    retryable = true,
    answerPreserved = false,
    correlationId?: string,
    diagnostic?: Record<string, unknown>,
  ) {
    super(message);
    this.diagnostic = diagnostic;
    this.errorCode = errorCode;
    this.retryable = retryable;
    this.answerPreserved = answerPreserved;
    this.correlationId = correlationId;
  }
}

export function makeClientTurnId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `turn-${crypto.randomUUID()}`;
  }
  return `turn-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

async function fetchJsonWithTimeout<T>(
  path: string,
  init: RequestInit = {},
  timeoutMs = 15000,
): Promise<T> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${API_BASE}${path}`, {
      ...init,
      signal: controller.signal,
    });
    if (!res.ok) {
      let body: Record<string, unknown> = {};
      try {
        body = (await res.json()) as Record<string, unknown>;
      } catch {
        // Non-JSON error response
      }
      throw new ApiClientError(
        String(body.user_message || `通信エラーが発生しました (HTTP ${res.status})`),
        String(body.error_code || `HTTP_${res.status}`),
        Boolean(body.retryable ?? res.status >= 500),
        Boolean(body.answer_preserved ?? false),
        body.correlation_id ? String(body.correlation_id) : undefined,
        body.safe_diagnostic && typeof body.safe_diagnostic === "object"
          ? (body.safe_diagnostic as Record<string, unknown>)
          : undefined,
      );
    }
    return (await res.json()) as T;
  } catch (err) {
    if (err instanceof ApiClientError) {
      throw err;
    }
    if (err instanceof DOMException && err.name === "AbortError") {
      throw new ApiClientError(
        "AIからの応答に時間がかかっているため待機を解除しました。入力内容は保護されていますので「もう一度送信する」ボタンから安全に続けられます。",
        "CLIENT_TIMEOUT",
        true,
        true,
      );
    }
    throw new ApiClientError(
      "サーバーとの通信が途切れました。電波状況をご確認のうえ「再試行」を押してください（入力内容は保護されています）。",
      "NETWORK_DISCONNECTED",
      true,
      true,
    );
  } finally {
    window.clearTimeout(timer);
  }
}

export const interviewApi = {
  getPublicConfig: () =>
    fetchJsonWithTimeout<{ google_maps_api_key: string; map_engine: "google" | "osm_leaflet" }>(
      "/api/v2/public-config",
      {},
      8000,
    ),

  listCampaigns: () => fetchJsonWithTimeout<CampaignRecord[]>("/api/v2/campaigns", {}, 10000),

  startSession: (payload: {
    campaign_id?: string;
    public_slug?: string;
    recruitment_channel?: string;
    is_employee_simulation?: boolean;
    persona_code?: string;
  }) =>
    fetchJsonWithTimeout<SessionStartResponse>(
      "/api/v2/sessions/start",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      },
      10000,
    ),

  resumeSession: (resumeToken: string) =>
    fetchJsonWithTimeout<SessionView>(
      "/api/v2/sessions/resume",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ resume_token: resumeToken }),
      },
      14000,
    ),

  submitConsent: (sessionId: string) =>
    fetchJsonWithTimeout<SessionView>(
      `/api/v2/sessions/${sessionId}/consent`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          consent_version: "v2.1-20261207-gemini-18plus",
          agreed_participation: true,
          agreed_ai_processing: true,
          agreed_anonymous_quote: true,
        }),
      },
      10000,
    ),

  submitProfile: (sessionId: string, profile: RespondentProfileInput) =>
    fetchJsonWithTimeout<SessionView>(
      `/api/v2/sessions/${sessionId}/profile`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(profile),
      },
      12000,
    ),

  submitTurn: (
    sessionId: string,
    payload: {
      client_turn_id: string;
      answer_text: string;
      input_modality: "TEXT" | "VOICE_TRANSCRIBED" | "QUICK_ACTION";
      quick_action?: QuickAction;
      map_pin?: MapPinData | null;
      map_pins?: MapPinData[];
    },
  ) =>
    fetchJsonWithTimeout<TurnSubmitResponse>(
      `/api/v2/sessions/${sessionId}/turns`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      },
      26000,
    ),

  retryDanglingAi: (sessionId: string) =>
    fetchJsonWithTimeout<SessionView>(
      `/api/v2/sessions/${sessionId}/retry-ai`,
      { method: "POST" },
      26000,
    ),

  decideBonus: (sessionId: string, acceptBonus: boolean) =>
    fetchJsonWithTimeout<SessionView>(
      `/api/v2/sessions/${sessionId}/bonus`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ accept_bonus: acceptBonus }),
      },
      22000,
    ),

  transcribeAudio: async (sessionId: string, blob: Blob) => {
    const form = new FormData();
    const ext = blob.type.includes("wav") ? "wav" : blob.type.includes("mp4") ? "m4a" : "webm";
    form.append("file", blob, `voice.${ext}`);
    const res = await fetchJsonWithTimeout<{ text: string; provider: string }>(
      `/api/v2/sessions/${sessionId}/transcribe`,
      { method: "POST", body: form },
      90000, // 長い回答（最大3分）の文字起こしは時間がかかるため、十分に待つ
    );
    return { ...res, text: sanitizeJapaneseSttText(res.text) };
  },

  /** 地図ピン画面用：直前の回答で挙がったお店・場所の名前（取れなければ空） */
  suggestSpotNames: async (sessionId: string): Promise<string[]> => {
    try {
      const res = await fetchJsonWithTimeout<{ names: string[] }>(
        `/api/v2/sessions/${sessionId}/spot-name-suggestions`,
        { method: "POST" },
        9000,
      );
      return Array.isArray(res.names) ? res.names.filter((n) => typeof n === "string" && n.trim()) : [];
    } catch {
      return [];
    }
  },

  synthesizeMascotTts: async (
    sessionId: string,
    text: string,
    signal?: AbortSignal,
    pitchPreset: "kotori" | "piyoko" | "gentle" = "kotori",
  ): Promise<Blob | null> => {
    try {
      const res = await fetch(`${API_BASE}/api/v2/sessions/${sessionId}/tts`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: text.slice(0, 580), pitch_preset: pitchPreset }),
        signal,
      });
      if (!res.ok || res.status === 204) {
        return null;
      }
      const blob = await res.blob();
      return blob.size > 44 ? blob : null;
    } catch {
      return null;
    }
  },

  claimReward: (
    sessionId: string,
    payload: {
      contact_email: string;
      delivery_note: string;
      opt_in_followup_interview?: boolean;
      followup_preferred_format?: string;
      followup_schedule_note?: string;
    },
  ) =>
    fetchJsonWithTimeout<SessionView>(
      `/api/v2/sessions/${sessionId}/reward-claim`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      },
      12000,
    ),

  submitSimFeedback: (
    sessionId: string,
    payload: {
      turn_id: string;
      reviewer_name: string;
      issue_tags: string[];
      severity: string;
      comment_text: string;
    },
  ) =>
    fetchJsonWithTimeout<Record<string, unknown>>(
      `/api/v2/sessions/${sessionId}/sim-feedback`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      },
      10000,
    ),

  /** 社内テスト用メモ（QA用フラグとして保存。回答データには入らない） */
  submitTestMemo: (
    sessionId: string,
    payload: { comment_text: string; topic_code?: string; topic_label?: string },
  ) =>
    fetchJsonWithTimeout<Record<string, unknown>>(
      `/api/v2/sessions/${sessionId}/test-memo`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      },
      10000,
    ),

  spotParse: (
    sessionId: string,
    payload: {
      topic_code: string;
      raw_input: string;
      input_modality?: "TEXT" | "VOICE_TRANSCRIBED";
    },
  ) =>
    fetchJsonWithTimeout<SessionView>(
      `/api/v2/sessions/${sessionId}/spot/parse`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      },
      16000,
    ),

  spotMapTapAdd: (
    sessionId: string,
    payload: {
      topic_code: string;
      spot_name?: string;
      lat: number;
      lng: number;
      place_id?: string | null;
    },
  ) =>
    fetchJsonWithTimeout<SessionView>(
      `/api/v2/sessions/${sessionId}/spot/map-tap`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      },
      10000,
    ),

  spotAssignPin: (
    sessionId: string,
    payload: {
      card_id: string;
      spot_name?: string;
      place_id?: string | null;
      lat: number;
      lng: number;
    },
  ) =>
    fetchJsonWithTimeout<SessionView>(
      `/api/v2/sessions/${sessionId}/spot/pin`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      },
      10000,
    ),

  spotDeleteCard: (sessionId: string, cardId: string) =>
    fetchJsonWithTimeout<SessionView>(
      `/api/v2/sessions/${sessionId}/spot/delete-card`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ card_id: cardId }),
      },
      10000,
    ),

  spotSelectTheme: (sessionId: string, topicCode: string) =>
    fetchJsonWithTimeout<SessionView>(
      `/api/v2/sessions/${sessionId}/spot/theme`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ topic_code: topicCode }),
      },
      10000,
    ),

  spotEvaluateCard: (
    sessionId: string,
    payload: {
      client_turn_id: string;
      card_id: string;
      topic_code: string;
      spot_name: string;
      rating?: SpotWeatherRating | null;
      comment: string;
      input_modality?: "TEXT" | "VOICE_TRANSCRIBED";
      place_id?: string | null;
      lat?: number | null;
      lng?: number | null;
    },
  ) =>
    fetchJsonWithTimeout<SessionView>(
      `/api/v2/sessions/${sessionId}/spot/evaluate`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      },
      22000,
    ),

  spotAnswerFollowup: (
    sessionId: string,
    payload: {
      client_turn_id: string;
      followup_id: string;
      answer_text?: string;
      skip?: boolean;
      input_modality?: "TEXT" | "VOICE_TRANSCRIBED";
    },
  ) =>
    fetchJsonWithTimeout<SessionView>(
      `/api/v2/sessions/${sessionId}/spot/followup`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      },
      18000,
    ),

  spotCompleteSession: (sessionId: string, closingNote = "") =>
    fetchJsonWithTimeout<SessionView>(
      `/api/v2/sessions/${sessionId}/spot/complete`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ closing_note: closingNote }),
      },
      25000,
    ),
};

export const qaApi = {
  headers(token: string): Record<string, string> {
    const h: Record<string, string> = { "Content-Type": "application/json" };
    if (token.trim()) {
      h["X-QA-Admin-Token"] = token.trim();
    }
    return h;
  },

  getDiagnostics: (token: string) =>
    fetchJsonWithTimeout<Record<string, unknown>>(
      "/api/v2/qa/diagnostics",
      { headers: qaApi.headers(token) },
      10000,
    ),

  listPromptTemplates: (token: string) =>
    fetchJsonWithTimeout<
      Array<{
        template_id: string;
        template_name: string;
        property_type_code: "FAMILY_RESIDENCE" | "URBAN_COMPACT" | "GENERAL_RESIDENTIAL";
        prompt_layer1_base: string;
        prompt_layer2_type: string;
        prompt_layer3_project_custom: string;
        is_builtin: boolean;
        updated_at: string;
      }>
    >("/api/v2/qa/prompt-templates", { headers: qaApi.headers(token) }, 10000),

  savePromptTemplate: (
    token: string,
    payload: {
      template_id?: string;
      template_name: string;
      property_type_code: "FAMILY_RESIDENCE" | "URBAN_COMPACT" | "GENERAL_RESIDENTIAL";
      prompt_layer1_base: string;
      prompt_layer2_type: string;
      prompt_layer3_project_custom: string;
    },
  ) =>
    fetchJsonWithTimeout<{
      template_id: string;
      template_name: string;
      property_type_code: "FAMILY_RESIDENCE" | "URBAN_COMPACT" | "GENERAL_RESIDENTIAL";
      prompt_layer1_base: string;
      prompt_layer2_type: string;
      prompt_layer3_project_custom: string;
      is_builtin: boolean;
    }>(
      "/api/v2/qa/prompt-templates",
      {
        method: "POST",
        headers: qaApi.headers(token),
        body: JSON.stringify(payload),
      },
      10000,
    ),

  deletePromptTemplate: (token: string, templateId: string) =>
    fetchJsonWithTimeout<{ deleted_template_id: string }>(
      `/api/v2/qa/prompt-templates/${encodeURIComponent(templateId)}`,
      {
        method: "DELETE",
        headers: qaApi.headers(token),
      },
      10000,
    ),

  getPromptLayers: (token: string, campaignId: string) =>
    fetchJsonWithTimeout<{
      campaign_id: string;
      area_name: string;
      title: string;
      prompt_version_label: string;
      property_type_code: "FAMILY_RESIDENCE" | "URBAN_COMPACT" | "GENERAL_RESIDENTIAL";
      property_location_context?: string;
      prompt_layer1_base: string;
      prompt_layer2_type: string;
      prompt_layer3_project_custom: string;
      default_layer1_base: string;
      property_type_presets: Record<string, string>;
      compiled_system_prompt_preview: string;
      compiled_user_prompt_preview: string;
    }>(`/api/v2/qa/prompts/${encodeURIComponent(campaignId)}`, { headers: qaApi.headers(token) }, 10000),

  updatePromptLayers: (
    token: string,
    campaignId: string,
    payload: {
      prompt_version_label: string;
      property_type_code: "FAMILY_RESIDENCE" | "URBAN_COMPACT" | "GENERAL_RESIDENTIAL";
      property_location_context?: string;
      prompt_layer1_base: string;
      prompt_layer2_type: string;
      prompt_layer3_project_custom: string;
    },
  ) =>
    fetchJsonWithTimeout<{
      campaign_id: string;
      area_name: string;
      title: string;
      prompt_version_label: string;
      property_type_code: "FAMILY_RESIDENCE" | "URBAN_COMPACT" | "GENERAL_RESIDENTIAL";
      property_location_context?: string;
      prompt_layer1_base: string;
      prompt_layer2_type: string;
      prompt_layer3_project_custom: string;
      default_layer1_base: string;
      property_type_presets: Record<string, string>;
      compiled_system_prompt_preview: string;
      compiled_user_prompt_preview: string;
    }>(
      `/api/v2/qa/prompts/${encodeURIComponent(campaignId)}`,
      {
        method: "PUT",
        headers: qaApi.headers(token),
        body: JSON.stringify(payload),
      },
      12000,
    ),

  configureLlmKeys: (
    token: string,
    payload: {
      gemini_api_key?: string;
      openai_api_key?: string;
      google_maps_api_key?: string;
      primary_provider?: string;
    },
  ) =>
    fetchJsonWithTimeout<{
      connected: boolean;
      active_provider: string;
      model: string;
      latency_ms: number;
      primary_failure_code?: string | null;
      persisted_to_home_config: boolean;
      google_maps_configured?: boolean;
    }>(
      "/api/v2/qa/llm-keys",
      {
        method: "POST",
        headers: qaApi.headers(token),
        body: JSON.stringify(payload),
      },
      15000,
    ),

  getDictionary: (token: string, campaignId: string) =>
    fetchJsonWithTimeout<{
      campaign_id: string;
      area_name: string;
      center_lat: number;
      center_lng: number;
      default_zoom: number;
      known_places: AreaPlaceBriefItem[];
    }>(
      `/api/v2/qa/dictionary/${encodeURIComponent(campaignId)}`,
      { headers: qaApi.headers(token) },
      10000,
    ),

  updateDictionary: (
    token: string,
    campaignId: string,
    payload: {
      center_lat: number;
      center_lng: number;
      default_zoom: number;
      known_places: AreaPlaceBriefItem[];
    },
  ) =>
    fetchJsonWithTimeout<{
      campaign_id: string;
      area_name: string;
      center_lat: number;
      center_lng: number;
      default_zoom: number;
      known_places: AreaPlaceBriefItem[];
    }>(
      `/api/v2/qa/dictionary/${encodeURIComponent(campaignId)}`,
      {
        method: "PUT",
        headers: qaApi.headers(token),
        body: JSON.stringify(payload),
      },
      12000,
    ),

  importDictionaryCsv: (
    token: string,
    campaignId: string,
    payload: { csv_text: string; mode: "merge" | "replace" },
  ) =>
    fetchJsonWithTimeout<{
      campaign_id: string;
      imported_count: number;
      total_count: number;
      known_places: AreaPlaceBriefItem[];
    }>(
      `/api/v2/qa/dictionary/${encodeURIComponent(campaignId)}/import-csv`,
      {
        method: "POST",
        headers: qaApi.headers(token),
        body: JSON.stringify(payload),
      },
      15000,
    ),

  downloadDictionaryCsv: async (token: string, campaignId: string) => {
    const headers: Record<string, string> = {};
    if (token.trim()) headers["X-QA-Admin-Token"] = token.trim();
    const res = await fetch(
      `${API_BASE}/api/v2/qa/dictionary/${encodeURIComponent(campaignId)}/export.csv`,
      { headers },
    );
    if (!res.ok) throw new Error(`地域辞書CSV出力に失敗しました (${res.status})`);
    const blob = await res.blob();
    const dlUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = dlUrl;
    a.download = `area_dictionary_${campaignId}.csv`;
    a.click();
    URL.revokeObjectURL(dlUrl);
  },

  downloadPinsCsv: async (token: string, campaignId?: string) => {
    const headers: Record<string, string> = {};
    if (token.trim()) headers["X-QA-Admin-Token"] = token.trim();
    const url = `${API_BASE}/api/v2/qa/pins/export.csv${
      campaignId ? `?campaign_id=${encodeURIComponent(campaignId)}` : ""
    }`;
    const res = await fetch(url, { headers });
    if (!res.ok) throw new Error(`座標一覧CSV出力に失敗しました (${res.status})`);
    const blob = await res.blob();
    const dlUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = dlUrl;
    a.download = "interview_v2_map_pins.csv";
    a.click();
    URL.revokeObjectURL(dlUrl);
  },

  listSessions: (token: string, campaignId?: string) =>
    fetchJsonWithTimeout<Array<Record<string, unknown>>>(
      `/api/v2/qa/sessions${campaignId ? `?campaign_id=${encodeURIComponent(campaignId)}` : ""}`,
      { headers: qaApi.headers(token) },
      10000,
    ),

  getSessionDetail: (token: string, sessionId: string) =>
    fetchJsonWithTimeout<{
      session: SessionView;
      flags: Array<Record<string, unknown>>;
    }>(`/api/v2/qa/sessions/${sessionId}`, { headers: qaApi.headers(token) }, 10000),

  addFlag: (
    token: string,
    sessionId: string,
    payload: {
      turn_id: string;
      reviewer_name: string;
      issue_tags: string[];
      severity: string;
      comment_text: string;
    },
  ) =>
    fetchJsonWithTimeout<Record<string, unknown>>(
      `/api/v2/qa/sessions/${sessionId}/flags`,
      {
        method: "POST",
        headers: qaApi.headers(token),
        body: JSON.stringify(payload),
      },
      10000,
    ),

  runSimulations: (token: string, campaignId: string, includeBonus: boolean) =>
    fetchJsonWithTimeout<PersonaBatchRunResponse>(
      "/api/v2/qa/simulations/run",
      {
        method: "POST",
        headers: qaApi.headers(token),
        body: JSON.stringify({
          campaign_id: campaignId,
          include_bonus: includeBonus,
        }),
      },
      30000,
    ),

  downloadFlagsCsv: async (token: string, campaignId?: string) => {
    const headers: Record<string, string> = {};
    if (token.trim()) headers["X-QA-Admin-Token"] = token.trim();
    const url = `${API_BASE}/api/v2/qa/flags/export.csv${
      campaignId ? `?campaign_id=${encodeURIComponent(campaignId)}` : ""
    }`;
    const res = await fetch(url, { headers });
    if (!res.ok) {
      throw new Error(`CSV出力に失敗しました (${res.status})`);
    }
    const blob = await res.blob();
    const dlUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = dlUrl;
    a.download = "interview_v2_qa_flags.csv";
    a.click();
    URL.revokeObjectURL(dlUrl);
  },

  getPlaybook: (token: string, campaignId: string) =>
    fetchJsonWithTimeout<PlaybookResponsePayload>(
      `/api/v2/qa/playbook/${encodeURIComponent(campaignId)}`,
      { headers: qaApi.headers(token) },
      10000,
    ),

  updatePlaybook: (token: string, campaignId: string, payload: InterviewPlaybookConfig) =>
    fetchJsonWithTimeout<PlaybookResponsePayload>(
      `/api/v2/qa/playbook/${encodeURIComponent(campaignId)}`,
      {
        method: "PUT",
        headers: qaApi.headers(token),
        body: JSON.stringify(payload),
      },
      12000,
    ),

  resetPlaybook: (token: string, campaignId: string) =>
    fetchJsonWithTimeout<PlaybookResponsePayload>(
      `/api/v2/qa/playbook/${encodeURIComponent(campaignId)}/reset-defaults`,
      {
        method: "POST",
        headers: qaApi.headers(token),
      },
      10000,
    ),

  importPlaybookCsv: (
    token: string,
    campaignId: string,
    payload: { csv_text: string; mode: "merge" | "replace" },
  ) =>
    fetchJsonWithTimeout<PlaybookResponsePayload>(
      `/api/v2/qa/playbook/${encodeURIComponent(campaignId)}/import-csv`,
      {
        method: "POST",
        headers: qaApi.headers(token),
        body: JSON.stringify(payload),
      },
      15000,
    ),

  downloadPlaybookCsv: async (token: string, campaignId: string) => {
    const headers: Record<string, string> = {};
    if (token.trim()) headers["X-QA-Admin-Token"] = token.trim();
    const res = await fetch(
      `${API_BASE}/api/v2/qa/playbook/${encodeURIComponent(campaignId)}/export.csv`,
      { headers },
    );
    if (!res.ok) throw new Error(`プレイブックCSV出力に失敗しました (${res.status})`);
    const blob = await res.blob();
    const dlUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = dlUrl;
    a.download = `areavoice_playbook_${campaignId}.csv`;
    a.click();
    URL.revokeObjectURL(dlUrl);
  },
};
