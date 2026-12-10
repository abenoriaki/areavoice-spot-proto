import React, { useEffect, useState } from "react";
import { qaApi } from "../api/client";
import type {
  AreaPlaceBriefItem,
  PersonaBatchRunResponse,
  PlaybookCategoryCode,
  PlaybookItem,
  PlaybookSegmentCode,
  SegmentCategoryWeights,
  SessionView,
  TurnRecord,
} from "../types";

const PLAYBOOK_CATEGORY_META: Array<{
  key: PlaybookCategoryCode;
  shortLabel: string;
  color: string;
}> = [
  { key: "education_childcare", shortLabel: "🏫 教育・子育て", color: "#2563eb" },
  { key: "daily_shopping", shortLabel: "🛒 日常の買物", color: "#0d9488" },
  { key: "leisure_dining", shortLabel: "🍽️ 公園・休日・外食", color: "#db2777" },
  { key: "mobility_access", shortLabel: "🚲 移動・駐輪・歩道", color: "#d97706" },
  { key: "medical_public", shortLabel: "🏥 医療・公共", color: "#7c3aed" },
  { key: "history_culture_hobby", shortLabel: "🏛️ 歴史・文化・地域遺産・趣味健康", color: "#b45309" },
  { key: "safety_impression", shortLabel: "🛡️ 防犯・防災・街の印象", color: "#475569" },
  { key: "housing_relocation", shortLabel: "🏠 住まい・住み替え", color: "#0891b2" },
];

const ISSUE_TAG_OPTIONS = [
  { code: "UNNATURAL_JA", label: "日本語が不自然・硬い" },
  { code: "DUPLICATE_QUESTION", label: "前の質問と重複" },
  { code: "OVER_PROBING", label: "深掘りしすぎ・噛み合わない" },
  { code: "ATTRIBUTE_MISMATCH", label: "回答者属性とズレ" },
  { code: "PLACE_MISUNDERSTOOD", label: "地名・通称の誤認" },
  { code: "GOOD_FOLLOWUP", label: "自然で良い深掘り（GOOD）" },
];

const PROPERTY_TYPE_LABELS: Array<{
  code: "FAMILY_RESIDENCE" | "URBAN_COMPACT" | "GENERAL_RESIDENTIAL";
  label: string;
}> = [
  { code: "FAMILY_RESIDENCE", label: "ファミリー向け住宅（子育て重点）" },
  { code: "URBAN_COMPACT", label: "単身・DINKS向け駅近住宅" },
  { code: "GENERAL_RESIDENTIAL", label: "一般・多世代向け標準" },
];

interface Props {
  onLaunchLiveSim: (campaignSlug: string) => void;
}

export const QaWorkbench: React.FC<Props> = ({ onLaunchLiveSim }) => {
  const [activeTab, setActiveTab] = useState<"playbook" | "dictionary" | "prompts" | "sessions">("playbook");
  const [adminToken, setAdminToken] = useState<string>("");
  const [diagnostics, setDiagnostics] = useState<Record<string, unknown> | null>(null);
  const [sessions, setSessions] = useState<Array<Record<string, unknown>>>([]);
  const [selectedSession, setSelectedSession] = useState<SessionView | null>(null);
  const [sessionFlags, setSessionFlags] = useState<Array<Record<string, unknown>>>([]);
  const [simResult, setSimResult] = useState<PersonaBatchRunResponse | null>(null);

  const [simCampaignId, setSimCampaignId] = useState<string>("CAMP-KAMATA-V2");
  const [busy, setBusy] = useState<boolean>(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  // Easy 1-click Gemini / OpenAI / Google Maps API Key setup (local dev)
  const [geminiKeyInput, setGeminiKeyInput] = useState<string>("");
  const [openaiKeyInput, setOpenaiKeyInput] = useState<string>("");
  const [googleMapsKeyInput, setGoogleMapsKeyInput] = useState<string>("");

  // Standalone Area Dictionary State
  const [dictPlaces, setDictPlaces] = useState<AreaPlaceBriefItem[]>([]);
  const [dictCenterLat, setDictCenterLat] = useState<number>(35.5625);
  const [dictCenterLng, setDictCenterLng] = useState<number>(139.716);
  const [dictDefaultZoom, setDictDefaultZoom] = useState<number>(15);
  const [csvImportText, setCsvImportText] = useState<string>("");
  const [csvImportMode, setCsvImportMode] = useState<"merge" | "replace">("merge");
  const [newPlaceName, setNewPlaceName] = useState<string>("");
  const [newPlaceBrand, setNewPlaceBrand] = useState<string>("");
  const [newPlaceCategory, setNewPlaceCategory] = useState<string>("スーパー");
  const [newPlaceHint, setNewPlaceHint] = useState<string>("");
  const [newPlaceAliases, setNewPlaceAliases] = useState<string>("");
  const [newPlaceLat, setNewPlaceLat] = useState<string>("");
  const [newPlaceLng, setNewPlaceLng] = useState<string>("");

  // 3-Layer Prompt Manager State
  const [versionLabel, setVersionLabel] = useState<string>("");
  const [propType, setPropType] = useState<
    "FAMILY_RESIDENCE" | "URBAN_COMPACT" | "GENERAL_RESIDENTIAL"
  >("FAMILY_RESIDENCE");
  const [propertyLocationContext, setPropertyLocationContext] = useState<string>("");
  const [layer1Base, setLayer1Base] = useState<string>("");
  const [layer2Type, setLayer2Type] = useState<string>("");
  const [layer3Custom, setLayer3Custom] = useState<string>("");
  const [defaultLayer1, setDefaultLayer1] = useState<string>("");
  const [typePresets, setTypePresets] = useState<Record<string, string>>({});
  const [compiledSysPreview, setCompiledSysPreview] = useState<string>("");
  const [compiledUsrPreview, setCompiledUsrPreview] = useState<string>("");

  // Reusable Prompt Templates (Save As / Overwrite / Load across projects)
  const [templates, setTemplates] = useState<
    Array<{
      template_id: string;
      template_name: string;
      property_type_code: "FAMILY_RESIDENCE" | "URBAN_COMPACT" | "GENERAL_RESIDENTIAL";
      prompt_layer1_base: string;
      prompt_layer2_type: string;
      prompt_layer3_project_custom: string;
      is_builtin: boolean;
    }>
  >([]);
  const [selectedTemplateId, setSelectedTemplateId] = useState<string>("");
  const [saveAsName, setSaveAsName] = useState<string>("");

  // Simple Focus Priority + Guidance Memo State
  const [commonGuidanceMemo, setCommonGuidanceMemo] = useState<string>("");
  const [segmentWeights, setSegmentWeights] = useState<SegmentCategoryWeights[]>([]);
  const [playbookItems, setPlaybookItems] = useState<PlaybookItem[]>([]);

  // Flag editor
  const [flagTurn, setFlagTurn] = useState<TurnRecord | null>(null);
  const [reviewerName, setReviewerName] = useState<string>("社員レビュアー");
  const [selectedTags, setSelectedTags] = useState<string[]>(["UNNATURAL_JA"]);
  const [severity, setSeverity] = useState<string>("MINOR");
  const [commentText, setCommentText] = useState<string>("");

  const refreshList = async () => {
    setBusy(true);
    try {
      const [diag, list] = await Promise.all([
        qaApi.getDiagnostics(adminToken),
        qaApi.listSessions(adminToken),
      ]);
      setDiagnostics(diag);
      setSessions(list);
    } catch (err: unknown) {
      setStatusMsg(err instanceof Error ? err.message : "QAデータの取得に失敗しました。");
    } finally {
      setBusy(false);
    }
  };

  const loadPromptLayers = async (campaignId: string) => {
    try {
      const data = await qaApi.getPromptLayers(adminToken, campaignId);
      setVersionLabel(data.prompt_version_label);
      setPropType(data.property_type_code);
      setPropertyLocationContext(data.property_location_context || "");
      setLayer1Base(data.prompt_layer1_base);
      setLayer2Type(data.prompt_layer2_type);
      setLayer3Custom(data.prompt_layer3_project_custom);
      setDefaultLayer1(data.default_layer1_base);
      setTypePresets(data.property_type_presets);
      setCompiledSysPreview(data.compiled_system_prompt_preview);
      setCompiledUsrPreview(data.compiled_user_prompt_preview);
    } catch (err: unknown) {
      setStatusMsg(err instanceof Error ? err.message : "プロンプト設定の読込に失敗しました。");
    }
  };

  const loadPromptTemplatesList = async () => {
    try {
      const list = await qaApi.listPromptTemplates(adminToken);
      setTemplates(list);
      if (list.length > 0 && !selectedTemplateId) {
        setSelectedTemplateId(list[0].template_id);
      }
    } catch {
      // Ignore initial fetch error
    }
  };

  const loadDictionary = async (campaignId: string) => {
    try {
      const d = await qaApi.getDictionary(adminToken, campaignId);
      setDictPlaces(d.known_places || []);
      setDictCenterLat(d.center_lat ?? 35.5625);
      setDictCenterLng(d.center_lng ?? 139.716);
      setDictDefaultZoom(d.default_zoom ?? 15);
    } catch (err: unknown) {
      setStatusMsg(err instanceof Error ? err.message : "地域辞書の読込に失敗しました。");
    }
  };

  const loadPlaybook = async (campaignId: string) => {
    try {
      const res = await qaApi.getPlaybook(adminToken, campaignId);
      setCommonGuidanceMemo(res.playbook_config.common_guidance_memo || "");
      setSegmentWeights(res.playbook_config.segment_weights || []);
      setPlaybookItems(res.playbook_config.items || []);
    } catch (err: unknown) {
      setStatusMsg(err instanceof Error ? err.message : "重点テーマ設定の読込に失敗しました。");
    }
  };

  const handleSavePlaybook = async (
    nextWeights = segmentWeights,
    nextCommonMemo = commonGuidanceMemo,
    msg = "✓ 世代別の重点テーマ優先順と聞き方の狙いメモを保存し、AIへ即時反映しました！",
  ) => {
    setBusy(true);
    try {
      const saved = await qaApi.updatePlaybook(adminToken, simCampaignId, {
        common_guidance_memo: nextCommonMemo,
        segment_weights: nextWeights,
        items: playbookItems,
      });
      setCommonGuidanceMemo(saved.playbook_config.common_guidance_memo || "");
      setSegmentWeights(saved.playbook_config.segment_weights || []);
      setPlaybookItems(saved.playbook_config.items || []);
      await loadPromptLayers(simCampaignId);
      setStatusMsg(msg);
    } catch (err: unknown) {
      setStatusMsg(err instanceof Error ? err.message : "保存に失敗しました。");
    } finally {
      setBusy(false);
    }
  };

  const handleResetPlaybook = async () => {
    if (!window.confirm("世代別の重点テーマと聞き方メモを初期推奨設定に戻しますか？")) return;
    setBusy(true);
    try {
      const saved = await qaApi.resetPlaybook(adminToken, simCampaignId);
      setCommonGuidanceMemo(saved.playbook_config.common_guidance_memo || "");
      setSegmentWeights(saved.playbook_config.segment_weights || []);
      setPlaybookItems(saved.playbook_config.items || []);
      await loadPromptLayers(simCampaignId);
      setStatusMsg("✓ 初期推奨設定にリセットしました。");
    } catch (err: unknown) {
      setStatusMsg(err instanceof Error ? err.message : "リセットに失敗しました。");
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    void refreshList();
    void loadPlaybook(simCampaignId);
    void loadPromptLayers(simCampaignId);
    void loadDictionary(simCampaignId);
    void loadPromptTemplatesList();
  }, []);

  useEffect(() => {
    void loadPlaybook(simCampaignId);
    void loadPromptLayers(simCampaignId);
    void loadDictionary(simCampaignId);
  }, [simCampaignId]);

  const handleAddSinglePlace = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newPlaceName.trim()) return;
    const latNum = newPlaceLat.trim() ? Number(newPlaceLat.trim()) : null;
    const lngNum = newPlaceLng.trim() ? Number(newPlaceLng.trim()) : null;
    const item: AreaPlaceBriefItem = {
      place_id: `DICT-${Date.now().toString(36).toUpperCase()}`,
      name: newPlaceName.trim(),
      brand_group: newPlaceBrand.trim(),
      category: newPlaceCategory.trim() || "スーパー",
      location_hint: newPlaceHint.trim(),
      aliases: newPlaceAliases
        .split(/[|,、]/)
        .map((s) => s.trim())
        .filter(Boolean),
      lat: latNum !== null && !Number.isNaN(latNum) ? latNum : null,
      lng: lngNum !== null && !Number.isNaN(lngNum) ? lngNum : null,
      importance_level: "LEVEL_1",
    };
    const nextList = [...dictPlaces, item];
    setBusy(true);
    try {
      const saved = await qaApi.updateDictionary(adminToken, simCampaignId, {
        center_lat: dictCenterLat,
        center_lng: dictCenterLng,
        default_zoom: dictDefaultZoom,
        known_places: nextList,
      });
      setDictPlaces(saved.known_places);
      setNewPlaceName("");
      setNewPlaceBrand("");
      setNewPlaceHint("");
      setNewPlaceAliases("");
      setNewPlaceLat("");
      setNewPlaceLng("");
      setStatusMsg(`✅ 地域辞書に「${item.name}」を追加・反映しました！`);
    } catch (err: unknown) {
      setStatusMsg(err instanceof Error ? err.message : "地域辞書の更新に失敗しました。");
    } finally {
      setBusy(false);
    }
  };

  const handleDeletePlace = async (placeId: string) => {
    const nextList = dictPlaces.filter((p) => p.place_id !== placeId);
    setBusy(true);
    try {
      const saved = await qaApi.updateDictionary(adminToken, simCampaignId, {
        center_lat: dictCenterLat,
        center_lng: dictCenterLng,
        default_zoom: dictDefaultZoom,
        known_places: nextList,
      });
      setDictPlaces(saved.known_places);
      setStatusMsg("地域辞書から削除しました。");
    } catch (err: unknown) {
      setStatusMsg(err instanceof Error ? err.message : "削除に失敗しました。");
    } finally {
      setBusy(false);
    }
  };

  const handleSaveMapCenter = async () => {
    setBusy(true);
    try {
      const saved = await qaApi.updateDictionary(adminToken, simCampaignId, {
        center_lat: dictCenterLat,
        center_lng: dictCenterLng,
        default_zoom: dictDefaultZoom,
        known_places: dictPlaces,
      });
      setDictPlaces(saved.known_places);
      setStatusMsg("✅ マップ初期中心座標を保存しました！");
    } catch (err: unknown) {
      setStatusMsg(err instanceof Error ? err.message : "保存に失敗しました。");
    } finally {
      setBusy(false);
    }
  };

  const handleImportCsv = async () => {
    if (!csvImportText.trim()) return;
    setBusy(true);
    try {
      const res = await qaApi.importDictionaryCsv(adminToken, simCampaignId, {
        csv_text: csvImportText,
        mode: csvImportMode,
      });
      setDictPlaces(res.known_places);
      setCsvImportText("");
      setStatusMsg(
        `✅ ${res.imported_count}件の施設データを地域辞書へ取り込みました（現在合計 ${res.total_count}件）！`,
      );
    } catch (err: unknown) {
      setStatusMsg(err instanceof Error ? err.message : "CSV取込に失敗しました。");
    } finally {
      setBusy(false);
    }
  };

  const handleCsvFileUpload = (e: React.ChangeEvent<HTMLInputElement>) => {
    const f = e.target.files?.[0];
    if (!f) return;
    const reader = new FileReader();
    reader.onload = () => {
      if (typeof reader.result === "string") {
        setCsvImportText(reader.result);
      }
    };
    reader.readAsText(f, "utf-8");
  };

  const handleSavePromptLayers = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setStatusMsg(null);
    try {
      const saved = await qaApi.updatePromptLayers(adminToken, simCampaignId, {
        prompt_version_label: versionLabel,
        property_type_code: propType,
        property_location_context: propertyLocationContext,
        prompt_layer1_base: layer1Base,
        prompt_layer2_type: layer2Type,
        prompt_layer3_project_custom: layer3Custom,
      });
      setCompiledSysPreview(saved.compiled_system_prompt_preview);
      setCompiledUsrPreview(saved.compiled_user_prompt_preview);
      setStatusMsg(`✅ 「${saved.area_name}」の3層プロンプト（${saved.prompt_version_label}）を保存・即時反映しました！`);
    } catch (err: unknown) {
      setStatusMsg(err instanceof Error ? err.message : "プロンプト保存に失敗しました。");
    } finally {
      setBusy(false);
    }
  };

  const handleApplySelectedTemplateToEditor = () => {
    const tpl = templates.find((t) => t.template_id === selectedTemplateId);
    if (!tpl) return;
    setPropType(tpl.property_type_code);
    setLayer1Base(tpl.prompt_layer1_base);
    setLayer2Type(tpl.prompt_layer2_type);
    setLayer3Custom(tpl.prompt_layer3_project_custom);
    setVersionLabel(tpl.template_name);
    setStatusMsg(`📚 テンプレート「${tpl.template_name}」を編集欄に読み込みました（「プロンプトを保存して反映」を押すと現在の物件に適用されます）。`);
  };

  const handleSaveAsNewTemplate = async () => {
    const newName = saveAsName.trim();
    if (!newName) {
      setStatusMsg("別名で保存するテンプレート名を入力してください。");
      return;
    }
    setBusy(true);
    try {
      const created = await qaApi.savePromptTemplate(adminToken, {
        template_name: newName,
        property_type_code: propType,
        prompt_layer1_base: layer1Base,
        prompt_layer2_type: layer2Type,
        prompt_layer3_project_custom: layer3Custom,
      });
      setSaveAsName("");
      await loadPromptTemplatesList();
      setSelectedTemplateId(created.template_id);
      setVersionLabel(created.template_name);
      setStatusMsg(`✅ 新規テンプレート「${created.template_name}」として保存しました！他の物件でもそのまま呼び出せます。`);
    } catch (err: unknown) {
      setStatusMsg(err instanceof Error ? err.message : "テンプレート保存に失敗しました。");
    } finally {
      setBusy(false);
    }
  };

  const handleOverwriteSelectedTemplate = async () => {
    const tpl = templates.find((t) => t.template_id === selectedTemplateId);
    if (!tpl || tpl.is_builtin) return;
    setBusy(true);
    try {
      await qaApi.savePromptTemplate(adminToken, {
        template_id: tpl.template_id,
        template_name: tpl.template_name,
        property_type_code: propType,
        prompt_layer1_base: layer1Base,
        prompt_layer2_type: layer2Type,
        prompt_layer3_project_custom: layer3Custom,
      });
      await loadPromptTemplatesList();
      setStatusMsg(`✅ テンプレート「${tpl.template_name}」を現在の内容で上書き更新しました！`);
    } catch (err: unknown) {
      setStatusMsg(err instanceof Error ? err.message : "上書き更新に失敗しました。");
    } finally {
      setBusy(false);
    }
  };

  const handleDeleteSelectedTemplate = async () => {
    const tpl = templates.find((t) => t.template_id === selectedTemplateId);
    if (!tpl || tpl.is_builtin) return;
    setBusy(true);
    try {
      await qaApi.deletePromptTemplate(adminToken, tpl.template_id);
      const nextList = await qaApi.listPromptTemplates(adminToken);
      setTemplates(nextList);
      setSelectedTemplateId(nextList[0]?.template_id || "");
      setStatusMsg(`テンプレート「${tpl.template_name}」を削除しました。`);
    } catch (err: unknown) {
      setStatusMsg(err instanceof Error ? err.message : "削除に失敗しました。");
    } finally {
      setBusy(false);
    }
  };

  const loadSessionDetail = async (sessionId: string) => {
    setBusy(true);
    try {
      const detail = await qaApi.getSessionDetail(adminToken, sessionId);
      setSelectedSession(detail.session);
      setSessionFlags(detail.flags);
      setFlagTurn(null);
    } catch (err: unknown) {
      setStatusMsg(err instanceof Error ? err.message : "セッション詳細の取得に失敗しました。");
    } finally {
      setBusy(false);
    }
  };

  const handleRunPersonas = async () => {
    setBusy(true);
    setStatusMsg("5ペルソナの自動完走＆品質ゲート検査を実行中...");
    try {
      const res = await qaApi.runSimulations(adminToken, simCampaignId, true);
      setSimResult(res);
      setStatusMsg(
        res.all_passed
          ? `✅ 全 ${res.total_personas} ペルソナがフリーズ0・重複0・属性違反0で完走しました！`
          : "一部ペルソナで要確認項目が検出されました。",
      );
      await refreshList();
    } catch (err: unknown) {
      setStatusMsg(err instanceof Error ? err.message : "シミュレーション実行に失敗しました。");
    } finally {
      setBusy(false);
    }
  };

  const handleSaveFlag = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedSession || !flagTurn) return;
    setBusy(true);
    try {
      await qaApi.addFlag(adminToken, selectedSession.session_id, {
        turn_id: flagTurn.turn_id,
        reviewer_name: reviewerName,
        issue_tags: selectedTags,
        severity,
        comment_text: commentText,
      });
      setCommentText("");
      setFlagTurn(null);
      await loadSessionDetail(selectedSession.session_id);
      setStatusMsg("質問評価フラグを記録しました（CSV出力可能）。");
    } catch (err: unknown) {
      setStatusMsg(err instanceof Error ? err.message : "フラグ保存に失敗しました。");
    } finally {
      setBusy(false);
    }
  };

  const llmInfo = (diagnostics?.llm_gateway || {}) as Record<string, unknown>;

  const handleConnectApiKeys = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!geminiKeyInput.trim() && !openaiKeyInput.trim() && !googleMapsKeyInput.trim()) return;
    setBusy(true);
    setStatusMsg("APIキーの保存・疎通テストを実行中...");
    try {
      const res = await qaApi.configureLlmKeys(adminToken, {
        gemini_api_key: geminiKeyInput.trim() || undefined,
        openai_api_key: openaiKeyInput.trim() || undefined,
        google_maps_api_key: googleMapsKeyInput.trim() || undefined,
        primary_provider: geminiKeyInput.trim() ? "gemini" : "openai",
      });
      setGeminiKeyInput("");
      setOpenaiKeyInput("");
      setGoogleMapsKeyInput("");
      await refreshList();
      const mapLabel = res.google_maps_configured ? "Googleマップ有効" : "OSMマップ稼働";
      if (res.connected) {
        setStatusMsg(
          `✅ 保存成功！ LLM: ${res.active_provider} (${res.model} / ${res.latency_ms}ms) ｜ 地図: ${mapLabel}`,
        );
      } else {
        setStatusMsg(
          `✅ キーを保存しました（地図: ${mapLabel} ／ LLM状態: ${res.primary_failure_code || res.active_provider}）`,
        );
      }
    } catch (err: unknown) {
      setStatusMsg(err instanceof Error ? err.message : "APIキー設定に失敗しました。");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="container-wide">
      {/* Top Header & API Key Box */}
      <div className="card">
        <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", gap: 12, alignItems: "center" }}>
          <div>
            <h1 style={{ fontSize: "1.2rem", margin: 0 }}>
              社員QA・地域辞書・3層プロンプト管理コンソール
            </h1>
            <div style={{ fontSize: "0.83rem", color: "var(--muted)", marginTop: 4 }}>
              DB: <strong>{String(diagnostics?.db_backend || "-")}</strong> ｜ 稼働LLM:{" "}
              <strong>
                {Array.isArray(llmInfo.active_live_chain) && llmInfo.active_live_chain.length > 0
                  ? llmInfo.active_live_chain.join(" → ")
                  : "未設定（決定論セーフテンプレート稼働中）"}
              </strong>{" "}
              ｜ マップ:{" "}
              <strong>
                {diagnostics?.google_maps_configured
                  ? "Google Maps API 稼働中"
                  : "OpenStreetMap 即時稼働中（Google Mapsキー設定で自動切替）"}
              </strong>
            </div>
          </div>

          <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center" }}>
            <select
              className="text-input"
              style={{ width: 240, padding: "6px 10px", fontSize: "0.85rem" }}
              value={simCampaignId}
              onChange={(e) => setSimCampaignId(e.target.value)}
            >
              <option value="CAMP-KAMATA-V2">対象案件：蒲田・梅屋敷エリア</option>
              <option value="CAMP-SHIMOKITA-V2">対象案件：下北沢・代沢エリア</option>
            </select>
            <button
              className="btn btn-outline btn-sm"
              onClick={() => qaApi.downloadPinsCsv(adminToken, simCampaignId)}
            >
              📍 座標一覧CSV出力
            </button>
            <button
              className="btn btn-outline btn-sm"
              onClick={() => qaApi.downloadFlagsCsv(adminToken)}
            >
              評価フラグCSV出力
            </button>
            <button
              className="btn btn-primary btn-sm"
              onClick={() =>
                onLaunchLiveSim(simCampaignId === "CAMP-SHIMOKITA-V2" ? "shimokita-life-v2" : "kamata-life-v2")
              }
            >
              この設定で回答者画面をテスト試走
            </button>
          </div>
        </div>

        <hr style={{ border: "none", borderTop: "1px solid var(--border)", margin: "14px 0" }} />

        {/* Easy API Key Form */}
        <form
          onSubmit={handleConnectApiKeys}
          style={{
            background: "#f8fafc",
            border: "1px solid var(--border)",
            borderRadius: 12,
            padding: "10px 14px",
            marginBottom: 14,
          }}
        >
          <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center" }}>
            <span style={{ fontSize: "0.83rem", fontWeight: 700 }}>🔑 APIキー接続:</span>
            <input
              type="password"
              className="text-input"
              style={{ flex: "1 1 170px", padding: "7px 12px" }}
              placeholder="Gemini APIキー (AIza...)"
              value={geminiKeyInput}
              onChange={(e) => setGeminiKeyInput(e.target.value)}
            />
            <input
              type="password"
              className="text-input"
              style={{ flex: "1 1 160px", padding: "7px 12px" }}
              placeholder="OpenAIキー (sk-...)"
              value={openaiKeyInput}
              onChange={(e) => setOpenaiKeyInput(e.target.value)}
            />
            <input
              type="password"
              className="text-input"
              style={{ flex: "1 1 180px", padding: "7px 12px" }}
              placeholder="Google Maps APIキー (AIza...)"
              value={googleMapsKeyInput}
              onChange={(e) => setGoogleMapsKeyInput(e.target.value)}
            />
            <input
              type="password"
              className="text-input"
              style={{ width: 130, padding: "7px 12px" }}
              placeholder="QAトークン(任意)"
              value={adminToken}
              onChange={(e) => setAdminToken(e.target.value)}
            />
            <button
              type="submit"
              className="btn btn-outline btn-sm"
              disabled={
                busy ||
                (!geminiKeyInput.trim() && !openaiKeyInput.trim() && !googleMapsKeyInput.trim())
              }
            >
              キーを保存・反映
            </button>
          </div>
        </form>

        {/* Sub-navigation Tabs */}
        <div style={{ display: "flex", flexWrap: "wrap", gap: 10, alignItems: "center" }}>
          <button
            type="button"
            className={`btn btn-sm ${activeTab === "playbook" ? "btn-primary" : "btn-outline"}`}
            onClick={() => {
              setActiveTab("playbook");
              void loadPlaybook(simCampaignId);
            }}
          >
            🎯 世代別の重点テーマ＆聞き方の狙い
          </button>
          <button
            type="button"
            className={`btn btn-sm ${activeTab === "dictionary" ? "btn-primary" : "btn-outline"}`}
            onClick={() => {
              setActiveTab("dictionary");
              void loadDictionary(simCampaignId);
            }}
          >
            📖 地域辞書管理（複数店舗の聞き分け・CSV取込: {dictPlaces.length}件）
          </button>
          <button
            type="button"
            className={`btn btn-sm ${activeTab === "prompts" ? "btn-primary" : "btn-outline"}`}
            onClick={() => setActiveTab("prompts")}
          >
            📝 プロンプト管理（3層構成）
          </button>
          <button
            type="button"
            className={`btn btn-sm ${activeTab === "sessions" ? "btn-primary" : "btn-outline"}`}
            onClick={() => {
              setActiveTab("sessions");
              void refreshList();
            }}
          >
            📊 セッション検証・ピン座標確認 ({sessions.length}件)
          </button>
          {statusMsg && (
            <span style={{ fontSize: "0.86rem", color: "var(--primary)", fontWeight: 600 }}>
              {statusMsg}
            </span>
          )}
        </div>
      </div>

      {/* =================================================================== */}
      {/* TAB 1 (DEFAULT): 超シンプル版「世代別の重点テーマ（優先順）＆聞き方の狙い」 */}
      {/* =================================================================== */}
      {activeTab === "playbook" && (() => {
        const syncNumericWeights = (
          sw: SegmentCategoryWeights,
          nextFocus: PlaybookCategoryCode[],
        ): SegmentCategoryWeights => {
          const isChildless =
            sw.segment_code === "YOUNG_ADULT_NO_KIDS" ||
            sw.segment_code === "MIDDLE_AGED_NO_KIDS" ||
            sw.segment_code === "SENIOR_60_PLUS";
          const scoreFor = (cat: PlaybookCategoryCode): number => {
            if (isChildless && cat === "education_childcare") return 0;
            if ((sw.disabled_categories || []).includes(cat)) return 0;
            const idx = nextFocus.indexOf(cat);
            if (idx === 0) return 40;
            if (idx === 1) return 34;
            if (idx === 2) return 28;
            if (idx >= 3) return 25;
            return 15;
          };
          return {
            ...sw,
            focus_categories: nextFocus,
            education_childcare: scoreFor("education_childcare"),
            daily_shopping: scoreFor("daily_shopping"),
            mobility_access: scoreFor("mobility_access"),
            leisure_dining: scoreFor("leisure_dining"),
            medical_public: scoreFor("medical_public"),
            history_culture_hobby: scoreFor("history_culture_hobby"),
            safety_impression: scoreFor("safety_impression"),
            housing_relocation: scoreFor("housing_relocation"),
          };
        };

        const toggleFocusCategory = (
          segCode: PlaybookSegmentCode,
          catKey: PlaybookCategoryCode,
        ) => {
          setSegmentWeights((prev) =>
            prev.map((sw) => {
              if (sw.segment_code !== segCode) return sw;
              const cur = sw.focus_categories || [];
              const nextFocus = cur.includes(catKey)
                ? cur.filter((c) => c !== catKey)
                : [...cur, catKey];
              return syncNumericWeights(sw, nextFocus);
            }),
          );
        };

        const moveFocusRank = (
          segCode: PlaybookSegmentCode,
          catKey: PlaybookCategoryCode,
          dir: -1 | 1,
        ) => {
          setSegmentWeights((prev) =>
            prev.map((sw) => {
              if (sw.segment_code !== segCode) return sw;
              const cur = [...(sw.focus_categories || [])];
              const idx = cur.indexOf(catKey);
              const swapIdx = idx + dir;
              if (idx < 0 || swapIdx < 0 || swapIdx >= cur.length) return sw;
              [cur[idx], cur[swapIdx]] = [cur[swapIdx], cur[idx]];
              return syncNumericWeights(sw, cur);
            }),
          );
        };

        const updateSegmentMemo = (segCode: PlaybookSegmentCode, memo: string) => {
          setSegmentWeights((prev) =>
            prev.map((sw) =>
              sw.segment_code === segCode ? { ...sw, guidance_memo: memo } : sw,
            ),
          );
        };

        const rankCircle = (n: number) => ["①", "②", "③", "④", "⑤", "⑥", "⑦"][n] || `${n + 1}`;

        return (
          <div style={{ display: "flex", flexDirection: "column", gap: 18 }}>
            {/* Card 1: 全世代共通の聞き方ゴール */}
            <div className="card">
              <div
                style={{
                  display: "flex",
                  flexWrap: "wrap",
                  justifyContent: "space-between",
                  alignItems: "center",
                  gap: 12,
                  marginBottom: 10,
                }}
              >
                <div>
                  <h2 style={{ fontSize: "1.1rem", margin: 0 }}>
                    ① AIインタビューの基本姿勢（全世代共通のゴール）
                  </h2>
                  <p style={{ margin: "4px 0 0", fontSize: "0.84rem", color: "var(--muted)" }}>
                    固定の質問文を読み上げるのではなく、出てきたお店・学校・場所・出来事に対して<strong>「良し悪し」「感情・思い」「期待・要望」</strong>をAIが毎回その場の言葉で自然に引き出します。
                  </p>
                </div>
                <div style={{ display: "flex", gap: 8 }}>
                  <button
                    type="button"
                    className="btn btn-outline btn-sm"
                    disabled={busy}
                    onClick={handleResetPlaybook}
                  >
                    🔄 初期設定に戻す
                  </button>
                  <button
                    type="button"
                    className="btn btn-primary btn-sm"
                    disabled={busy}
                    onClick={() => handleSavePlaybook()}
                  >
                    💾 設定を保存してAIへ反映
                  </button>
                </div>
              </div>
              <textarea
                className="text-input"
                rows={4}
                placeholder="全世代に共通してAIに意識してほしい聞き方のゴールを自由記述で書けます"
                value={commonGuidanceMemo}
                onChange={(e) => setCommonGuidanceMemo(e.target.value)}
              />
            </div>

            {/* Card 2: 世代ごとの ★重点テーマ（クリック選択・優先順） ＋ ワンポイント狙いメモ */}
            <div className="card">
              <h2 style={{ fontSize: "1.1rem", margin: "0 0 6px" }}>
                ② 世代ごとの「★重点テーマ（クリックした順＝優先順位）」とワンポイント狙いメモ
              </h2>
              <p style={{ margin: "0 0 14px", fontSize: "0.85rem", color: "var(--muted)" }}>
                <strong>クリックして <code>★重点①②③</code> に選んだテーマ</strong>から順番に前半で聞き、思い・感情・要望までじっくり（3〜4往復）掘り下げます。選ばれていないテーマは基本確認としてテンポよく（1〜2往復）聞きます。
              </p>

              <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
                {segmentWeights.map((sw) => {
                  const isChildless =
                    sw.segment_code === "YOUNG_ADULT_NO_KIDS" ||
                    sw.segment_code === "MIDDLE_AGED_NO_KIDS" ||
                    sw.segment_code === "SENIOR_60_PLUS";
                  const focusList = sw.focus_categories || [];

                  return (
                    <div
                      key={sw.segment_code}
                      style={{
                        border: "1.5px solid var(--border)",
                        borderRadius: 16,
                        padding: "16px 18px",
                        background: "#f8fafc",
                      }}
                    >
                      <div
                        style={{
                          display: "flex",
                          flexWrap: "wrap",
                          justifyContent: "space-between",
                          alignItems: "center",
                          gap: 8,
                          marginBottom: 10,
                        }}
                      >
                        <strong style={{ fontSize: "1rem" }}>{sw.segment_label_ja}</strong>
                        <span style={{ fontSize: "0.8rem", color: "var(--muted)" }}>
                          ボタンをクリックして ★重点 ON/OFF（選んだ順が優先順になります）
                        </span>
                      </div>

                      {/* Theme Toggle Chips */}
                      <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginBottom: 12 }}>
                        {PLAYBOOK_CATEGORY_META.map((cm) => {
                          const lockedOff = isChildless && cm.key === "education_childcare";
                          if (lockedOff) {
                            return (
                              <span
                                key={cm.key}
                                style={{
                                  padding: "7px 12px",
                                  borderRadius: 999,
                                  fontSize: "0.82rem",
                                  background: "#e2e8f0",
                                  color: "#64748b",
                                }}
                              >
                                {cm.shortLabel}（子なし世帯は対象外）
                              </span>
                            );
                          }
                          const focusIdx = focusList.indexOf(cm.key);
                          const isFocused = focusIdx >= 0;
                          return (
                            <button
                              key={cm.key}
                              type="button"
                              onClick={() => toggleFocusCategory(sw.segment_code, cm.key)}
                              style={{
                                padding: "8px 14px",
                                borderRadius: 999,
                                fontSize: "0.86rem",
                                fontWeight: isFocused ? 700 : 500,
                                cursor: "pointer",
                                border: isFocused ? `2px solid ${cm.color}` : "1px solid #cbd5e1",
                                background: isFocused ? cm.color : "#ffffff",
                                color: isFocused ? "#ffffff" : "var(--text)",
                                boxShadow: isFocused ? "0 2px 6px rgba(15,23,42,0.14)" : "none",
                                transition: "all 0.14s ease",
                              }}
                            >
                              {isFocused
                                ? `★重点${rankCircle(focusIdx)} ${cm.shortLabel}`
                                : `○ ${cm.shortLabel}`}
                            </button>
                          );
                        })}
                      </div>

                      {/* Selected Priority Order Strip (with 1-click ◀ ▶ reorder) */}
                      {focusList.length > 0 && (
                        <div
                          style={{
                            display: "flex",
                            flexWrap: "wrap",
                            alignItems: "center",
                            gap: 6,
                            fontSize: "0.82rem",
                            background: "#eff6ff",
                            border: "1px solid #bfdbfe",
                            borderRadius: 10,
                            padding: "7px 12px",
                            marginBottom: 10,
                            color: "#1e3a8a",
                          }}
                        >
                          <strong>聞く優先順：</strong>
                          {focusList.map((fKey, idx) => {
                            const meta = PLAYBOOK_CATEGORY_META.find((m) => m.key === fKey);
                            return (
                              <span
                                key={fKey}
                                style={{
                                  display: "inline-flex",
                                  alignItems: "center",
                                  gap: 4,
                                  background: "#ffffff",
                                  border: "1px solid #93c5fd",
                                  borderRadius: 999,
                                  padding: "2px 8px",
                                  fontWeight: 700,
                                }}
                              >
                                {idx > 0 && (
                                  <button
                                    type="button"
                                    className="subtle-link-btn"
                                    title="優先順位を上げる"
                                    style={{ padding: "0 3px", fontSize: "0.75rem" }}
                                    onClick={() => moveFocusRank(sw.segment_code, fKey, -1)}
                                  >
                                    ◀
                                  </button>
                                )}
                                <span>
                                  {rankCircle(idx)} {meta?.shortLabel || fKey}
                                </span>
                                {idx < focusList.length - 1 && (
                                  <button
                                    type="button"
                                    className="subtle-link-btn"
                                    title="優先順位を下げる"
                                    style={{ padding: "0 3px", fontSize: "0.75rem" }}
                                    onClick={() => moveFocusRank(sw.segment_code, fKey, 1)}
                                  >
                                    ▶
                                  </button>
                                )}
                              </span>
                            );
                          })}
                          <span style={{ color: "var(--muted)" }}>
                            ➔ その後、残りの通常テーマを確認
                          </span>
                        </div>
                      )}

                      {/* Single Simple Memo Input */}
                      <div>
                        <label
                          style={{
                            display: "block",
                            fontSize: "0.8rem",
                            fontWeight: 700,
                            color: "var(--muted)",
                            marginBottom: 4,
                          }}
                        >
                          💬 この世代で特に聞き出したい思い・要望メモ（自由記述・空欄でもOK）
                        </label>
                        <textarea
                          className="text-input"
                          rows={2}
                          placeholder="例：通学路の安心感や習い事への思い、普段の買物の本音、残したい地域の風景などを丁寧に聞いてほしい"
                          value={sw.guidance_memo || ""}
                          onChange={(e) => updateSegmentMemo(sw.segment_code, e.target.value)}
                        />
                      </div>
                    </div>
                  );
                })}
              </div>

              <div style={{ marginTop: 16, display: "flex", justifyContent: "flex-end" }}>
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={busy}
                  onClick={() => handleSavePlaybook()}
                >
                  💾 設定を保存してAIへ即時反映
                </button>
              </div>
            </div>
          </div>
        );
      })()}

      {/* =================================================================== */}
      {/* TAB 0: Standalone Area Dictionary Manager (CSV / Multi-Branch)      */}
      {/* =================================================================== */}
      {activeTab === "dictionary" && (() => {
        const brandCounts: Record<string, number> = {};
        for (const p of dictPlaces) {
          const b = (p.brand_group || "").trim();
          if (b) brandCounts[b] = (brandCounts[b] || 0) + 1;
        }
        return (
          <div>
            <div className="card">
              <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: 12, marginBottom: 12 }}>
                <div>
                  <h2 style={{ fontSize: "1.1rem", margin: 0 }}>
                    📖 単体「地域辞書」管理（複数店舗の自動聞き分け ＆ マップ参考ピン連動）
                  </h2>
                  <div style={{ fontSize: "0.84rem", color: "var(--muted)", marginTop: 4 }}>
                    Area Voice 本体と連動しなくても、CSV・スプレッドシート貼り付けや下のフォームから施設データを直接読ませることができます。
                    <br />
                    <strong>同じ「ブランド名（例：マルエツ、オーケー）」が2店舗以上ある場合</strong>、回答者が「マルエツ」とだけ答えた際にAIが自動で候補店舗を挙げて聞き返し、選択チップを表示します（1店舗のみの場合は自動確定します）。
                  </div>
                </div>
                <button
                  type="button"
                  className="btn btn-outline btn-sm"
                  onClick={() => qaApi.downloadDictionaryCsv(adminToken, simCampaignId)}
                >
                  ⬇ 現在の地域辞書をCSV出力
                </button>
              </div>

              {/* Brand Disambiguation Status Badges */}
              {Object.keys(brandCounts).length > 0 && (
                <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginBottom: 14 }}>
                  {Object.entries(brandCounts).map(([bName, cnt]) => (
                    <span
                      key={bName}
                      className={`badge ${cnt >= 2 ? "warn" : ""}`}
                      style={
                        cnt >= 2
                          ? { background: "#eff6ff", color: "#1d4ed8", border: "1px solid #93c5fd" }
                          : undefined
                      }
                    >
                      {cnt >= 2
                        ? `🔀 ${bName}：${cnt}店舗（どちらの店舗か自動聞き返しON）`
                        : `✓ ${bName}：1店舗（自動確定）`}
                    </span>
                  ))}
                </div>
              )}

              {/* Map Default Center Settings */}
              <div
                style={{
                  display: "flex",
                  flexWrap: "wrap",
                  gap: 10,
                  alignItems: "center",
                  background: "#f8fafc",
                  padding: "10px 14px",
                  borderRadius: 12,
                  marginBottom: 16,
                }}
              >
                <span style={{ fontSize: "0.83rem", fontWeight: 700 }}>🗺️ 地図モーダルの初期中心座標:</span>
                <label style={{ fontSize: "0.82rem" }}>
                  緯度{" "}
                  <input
                    type="number"
                    step="0.0001"
                    className="text-input"
                    style={{ width: 125, display: "inline-block", padding: "5px 8px" }}
                    value={dictCenterLat}
                    onChange={(e) => setDictCenterLat(Number(e.target.value))}
                  />
                </label>
                <label style={{ fontSize: "0.82rem" }}>
                  経度{" "}
                  <input
                    type="number"
                    step="0.0001"
                    className="text-input"
                    style={{ width: 125, display: "inline-block", padding: "5px 8px" }}
                    value={dictCenterLng}
                    onChange={(e) => setDictCenterLng(Number(e.target.value))}
                  />
                </label>
                <label style={{ fontSize: "0.82rem" }}>
                  ズーム{" "}
                  <input
                    type="number"
                    min={11}
                    max={18}
                    className="text-input"
                    style={{ width: 70, display: "inline-block", padding: "5px 8px" }}
                    value={dictDefaultZoom}
                    onChange={(e) => setDictDefaultZoom(Number(e.target.value))}
                  />
                </label>
                <button
                  type="button"
                  className="btn btn-outline btn-sm"
                  disabled={busy}
                  onClick={handleSaveMapCenter}
                >
                  中心座標を保存
                </button>
              </div>

              {/* CSV / Excel Paste Import Box */}
              <details
                style={{
                  background: "#f8fafc",
                  border: "1px solid var(--border)",
                  borderRadius: 14,
                  padding: "12px 16px",
                  marginBottom: 18,
                }}
              >
                <summary style={{ cursor: "pointer", fontWeight: 700, fontSize: "0.92rem" }}>
                  📥 CSVファイル取込 ／ Excel・スプレッドシート貼り付け一括インポート
                </summary>
                <div style={{ marginTop: 10 }}>
                  <div style={{ fontSize: "0.8rem", color: "var(--muted)", marginBottom: 8 }}>
                    列名サンプル: <code>name,brand_group,category,location_hint,aliases,lat,lng</code>（日本語ヘッダー「店名,ブランド,カテゴリ,場所ヒント,通称,緯度,経度」やタブ区切り貼り付けにも対応）
                  </div>
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 10, alignItems: "center", marginBottom: 8 }}>
                    <input type="file" accept=".csv,.tsv,.txt" onChange={handleCsvFileUpload} />
                    <select
                      className="text-input"
                      style={{ width: 230, padding: "6px 10px", fontSize: "0.84rem" }}
                      value={csvImportMode}
                      onChange={(e) => setCsvImportMode(e.target.value as "merge" | "replace")}
                    >
                      <option value="merge">既存辞書に追加・上書きマージ</option>
                      <option value="replace">既存辞書をすべて入れ替え</option>
                    </select>
                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      disabled={busy || !csvImportText.trim()}
                      onClick={handleImportCsv}
                    >
                      地域辞書へ取り込む
                    </button>
                  </div>
                  <textarea
                    className="text-input"
                    rows={4}
                    placeholder={
                      "name,brand_group,category,location_hint,aliases,lat,lng\nマルエツ 蒲田店,マルエツ,スーパー,蒲田駅東口・蒲田5丁目,東口のマルエツ,35.5606,139.7201\nマルエツ かまた店,マルエツ,スーパー,蒲田駅西口・西蒲田7丁目,西口のマルエツ|サンライズのマルエツ,35.5633,139.7124"
                    }
                    value={csvImportText}
                    onChange={(e) => setCsvImportText(e.target.value)}
                  />
                </div>
              </details>

              {/* Quick 1-Row Add Form */}
              <form
                onSubmit={handleAddSinglePlace}
                style={{
                  display: "flex",
                  flexWrap: "wrap",
                  gap: 8,
                  alignItems: "center",
                  marginBottom: 16,
                }}
              >
                <input
                  className="text-input"
                  style={{ flex: "1 1 180px", padding: "8px 10px" }}
                  placeholder="施設・店舗名（例：マルエツ 蒲田店）*"
                  value={newPlaceName}
                  onChange={(e) => setNewPlaceName(e.target.value)}
                  required
                />
                <input
                  className="text-input"
                  style={{ width: 140, padding: "8px 10px" }}
                  placeholder="ブランド群（例：マルエツ）"
                  value={newPlaceBrand}
                  onChange={(e) => setNewPlaceBrand(e.target.value)}
                />
                <input
                  className="text-input"
                  style={{ width: 120, padding: "8px 10px" }}
                  placeholder="カテゴリ"
                  value={newPlaceCategory}
                  onChange={(e) => setNewPlaceCategory(e.target.value)}
                />
                <input
                  className="text-input"
                  style={{ flex: "1 1 180px", padding: "8px 10px" }}
                  placeholder="場所ヒント（例：東口・蒲田5丁目）"
                  value={newPlaceHint}
                  onChange={(e) => setNewPlaceHint(e.target.value)}
                />
                <input
                  className="text-input"
                  style={{ width: 160, padding: "8px 10px" }}
                  placeholder="通称(|区切り)"
                  value={newPlaceAliases}
                  onChange={(e) => setNewPlaceAliases(e.target.value)}
                />
                <input
                  className="text-input"
                  style={{ width: 105, padding: "8px 10px" }}
                  placeholder="緯度(任意)"
                  value={newPlaceLat}
                  onChange={(e) => setNewPlaceLat(e.target.value)}
                />
                <input
                  className="text-input"
                  style={{ width: 105, padding: "8px 10px" }}
                  placeholder="経度(任意)"
                  value={newPlaceLng}
                  onChange={(e) => setNewPlaceLng(e.target.value)}
                />
                <button type="submit" className="btn btn-accent btn-sm" disabled={busy}>
                  ＋ 1件追加
                </button>
              </form>

              {/* Dictionary Table */}
              <div style={{ overflowX: "auto" }}>
                <table className="table-clean">
                  <thead>
                    <tr>
                      <th>ブランド群</th>
                      <th>店舗・施設名</th>
                      <th>カテゴリ</th>
                      <th>場所ヒント（聞き返し用）</th>
                      <th>通称・別名</th>
                      <th>座標・Googleマップ確認</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {dictPlaces.map((pl) => {
                      const bg = (pl.brand_group || "").trim();
                      const isMulti = bg && (brandCounts[bg] || 0) >= 2;
                      return (
                        <tr key={pl.place_id}>
                          <td>
                            {bg ? (
                              <span
                                className="badge"
                                style={
                                  isMulti
                                    ? { background: "#eff6ff", color: "#1d4ed8" }
                                    : undefined
                                }
                              >
                                {bg} {isMulti ? `(${brandCounts[bg]})` : ""}
                              </span>
                            ) : (
                              <span style={{ color: "var(--muted)" }}>-</span>
                            )}
                          </td>
                          <td>
                            <strong>{pl.name}</strong>
                          </td>
                          <td>{pl.category || "-"}</td>
                          <td>{pl.location_hint || "-"}</td>
                          <td style={{ fontSize: "0.8rem", color: "var(--muted)" }}>
                            {(pl.aliases || []).join(" / ") || "-"}
                          </td>
                          <td>
                            {typeof pl.lat === "number" && typeof pl.lng === "number" ? (
                              <a
                                href={`https://www.google.com/maps?q=${pl.lat},${pl.lng}`}
                                target="_blank"
                                rel="noopener noreferrer"
                                style={{ color: "var(--gemini-blue)", fontSize: "0.8rem" }}
                              >
                                🗺️ {pl.lat.toFixed(4)}, {pl.lng.toFixed(4)}
                              </a>
                            ) : (
                              <span style={{ color: "var(--muted)", fontSize: "0.8rem" }}>未設定</span>
                            )}
                          </td>
                          <td>
                            <button
                              type="button"
                              className="subtle-link-btn"
                              style={{ color: "var(--danger)" }}
                              disabled={busy}
                              onClick={() => handleDeletePlace(pl.place_id)}
                            >
                              削除
                            </button>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        );
      })()}

      {/* =================================================================== */}
      {/* TAB 1: 3-Layer Prompt Management Screen                             */}
      {/* =================================================================== */}
      {activeTab === "prompts" && (
        <form onSubmit={handleSavePromptLayers}>
          {/* Reusable Template Bank (Load / Overwrite / Save As) */}
          <div className="card" style={{ background: "#f8fafc" }}>
            <div style={{ fontWeight: 700, fontSize: "0.95rem", marginBottom: 8 }}>
              📚 プロンプトテンプレート管理（別名で保存・他物件への使い回し）
            </div>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center", marginBottom: 10 }}>
              <select
                className="text-input"
                style={{ flex: "1 1 280px" }}
                value={selectedTemplateId}
                onChange={(e) => setSelectedTemplateId(e.target.value)}
              >
                {templates.map((t) => (
                  <option key={t.template_id} value={t.template_id}>
                    {t.is_builtin ? `[標準] ${t.template_name}` : `[カスタム] ${t.template_name}`}
                  </option>
                ))}
              </select>
              <button
                type="button"
                className="btn btn-outline btn-sm"
                onClick={handleApplySelectedTemplateToEditor}
              >
                このテンプレートを編集欄に読み込む
              </button>
              {templates.find((t) => t.template_id === selectedTemplateId && !t.is_builtin) && (
                <>
                  <button
                    type="button"
                    className="btn btn-outline btn-sm"
                    disabled={busy}
                    onClick={handleOverwriteSelectedTemplate}
                  >
                    選択中テンプレートを上書き保存
                  </button>
                  <button
                    type="button"
                    className="subtle-link-btn"
                    style={{ color: "var(--danger)" }}
                    disabled={busy}
                    onClick={handleDeleteSelectedTemplate}
                  >
                    削除
                  </button>
                </>
              )}
            </div>

            <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center" }}>
              <input
                className="text-input"
                style={{ flex: "1 1 280px" }}
                placeholder="新しい名前を入力して別名保存（例：ファミリー学区厚めv2、東口タワマン用 など）"
                value={saveAsName}
                onChange={(e) => setSaveAsName(e.target.value)}
              />
              <button
                type="button"
                className="btn btn-primary btn-sm"
                disabled={busy || !saveAsName.trim()}
                onClick={handleSaveAsNewTemplate}
              >
                ＋ 別名でテンプレート保存（使い回し登録）
              </button>
            </div>
          </div>

          <div className="card">
            <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: 12, marginBottom: 16 }}>
              <div>
                <h2 style={{ fontSize: "1.1rem", margin: 0 }}>
                  3層プロンプト設計・編集（現在稼働中のプロンプト）
                </h2>
                <div style={{ fontSize: "0.83rem", color: "var(--muted)" }}>
                  「①基本プロンプト」＋「②物件タイプ別」＋「③個別物件オリジナル」の3層が順番に合成されてAIに渡されます。
                </div>
              </div>
              <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
                <input
                  className="text-input"
                  style={{ width: 220 }}
                  placeholder="設定バージョン名"
                  value={versionLabel}
                  onChange={(e) => setVersionLabel(e.target.value)}
                />
                <button type="submit" className="btn btn-accent" disabled={busy}>
                  {busy ? "保存中..." : "プロンプトを保存して反映"}
                </button>
              </div>
            </div>

            {/* 対象物件の立地条件・検証したい生活仮説メモ */}
            <div
              style={{
                marginBottom: 22,
                padding: "14px 16px",
                borderRadius: 12,
                background: "#eff6ff",
                border: "1px solid #bfdbfe",
              }}
            >
              <label style={{ fontWeight: 700, fontSize: "0.95rem", display: "block", marginBottom: 4, color: "#1e3a8a" }}>
                🏠 対象物件の立地条件・検証したい生活仮説メモ（質問の着眼点に直結）
              </label>
              <div style={{ fontSize: "0.8rem", color: "#1e40af", marginBottom: 8 }}>
                駅徒歩圏／バス便／郊外、幹線道路や坂の有無、特に住民の生活行動から確かめたい仮説（例：駅前駐輪場の空き、雨天のバス代替、水害意識など）を記入します。
              </div>
              <textarea
                className="text-input"
                rows={4}
                style={{ lineHeight: 1.55, fontFamily: "inherit", background: "#fff" }}
                placeholder="例：JR蒲田駅徒歩11分・第一京浜西側。自転車での送迎→駅→帰宅買い物の連結動線、駅前駐輪場の停めやすさ、昼夜の雰囲気差、水害・防災意識を確認したい。"
                value={propertyLocationContext}
                onChange={(e) => setPropertyLocationContext(e.target.value)}
              />
            </div>

            {/* Layer 1: Base Prompt */}
            <div style={{ marginBottom: 22 }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
                <label style={{ fontWeight: 700, fontSize: "0.95rem" }}>
                  第1層：基本プロンプト（全インタビュー共通の聞き方・場所特定・短文防止ルール）
                </label>
                {defaultLayer1 && (
                  <button
                    type="button"
                    className="subtle-link-btn"
                    onClick={() => setLayer1Base(defaultLayer1)}
                  >
                    標準の基本プロンプトに戻す
                  </button>
                )}
              </div>
              <textarea
                className="text-input"
                rows={8}
                style={{ lineHeight: 1.6, fontFamily: "inherit" }}
                value={layer1Base}
                onChange={(e) => setLayer1Base(e.target.value)}
              />
            </div>

            {/* Layer 2: Property Type Preset */}
            <div style={{ marginBottom: 22 }}>
              <label style={{ fontWeight: 700, fontSize: "0.95rem", display: "block", marginBottom: 6 }}>
                第2層：物件タイプ別プロンプト（ターゲット層に応じた重点ヒアリング方針）
              </label>
              <div className="chip-group" style={{ marginBottom: 10 }}>
                {PROPERTY_TYPE_LABELS.map((pt) => (
                  <button
                    key={pt.code}
                    type="button"
                    className={`chip ${propType === pt.code ? "selected" : ""}`}
                    onClick={() => {
                      setPropType(pt.code);
                      if (typePresets[pt.code]) {
                        setLayer2Type(typePresets[pt.code]);
                      }
                    }}
                  >
                    {pt.label}
                  </button>
                ))}
              </div>
              <textarea
                className="text-input"
                rows={5}
                style={{ lineHeight: 1.6, fontFamily: "inherit" }}
                value={layer2Type}
                onChange={(e) => setLayer2Type(e.target.value)}
              />
            </div>

            {/* Layer 3: Project-Specific Custom Prompt */}
            <div style={{ marginBottom: 18 }}>
              <label style={{ fontWeight: 700, fontSize: "0.95rem", display: "block", marginBottom: 4 }}>
                第3層：個別物件オリジナルプロンプト（対象物件の立地・学区・周辺施設・特に聞きたい仮説）
              </label>
              <div style={{ fontSize: "0.8rem", color: "var(--muted)", marginBottom: 6 }}>
                物件ごとに「○○小学校区の評判を詳しく」「駅までの○○通りと商店街の使い分けを知りたい」などの個別指示を自由に追加できます。
              </div>
              <textarea
                className="text-input"
                rows={5}
                style={{ lineHeight: 1.6, fontFamily: "inherit" }}
                placeholder="この物件ならではの重点確認ポイント・施設名・学区などを記入..."
                value={layer3Custom}
                onChange={(e) => setLayer3Custom(e.target.value)}
              />
            </div>

            {/* Automatic Safety Lock Notice */}
            <div
              style={{
                background: "var(--primary-soft)",
                borderRadius: 12,
                padding: "12px 16px",
                fontSize: "0.84rem",
                color: "var(--primary)",
              }}
            >
              <strong>🔒 自動保護されている安全制御（プロンプトを自由に書き換えても壊れません）：</strong>
              <br />
              ① イタズラ・無音・回答拒否（`こらえない`等）の自動検知＆謝礼0円終了 ／ ② 非子育て世帯への「学校・お子さん」誤質問100%ブロック ／ ③ 進行スタック・フリーズ防止 ／ ④ 個人情報の自動マスク保護 はプログラム側で自動付与されます。
            </div>
          </div>

          {/* Live Compiled Full Prompt Preview */}
          <details className="card">
            <summary style={{ cursor: "pointer", fontWeight: 700, fontSize: "0.95rem" }}>
              🔍 実際にAI（Gemini / OpenAI）へ送信される合成プロンプト全文を確認する
            </summary>
            <div style={{ marginTop: 14 }}>
              <div style={{ fontSize: "0.82rem", fontWeight: 700, color: "var(--muted)", marginBottom: 4 }}>
                [System Prompt 全文（第1層 ＋ 第2層 ＋ 第3層 ＋ 安全ロック）]
              </div>
              <pre
                style={{
                  whiteSpace: "pre-wrap",
                  background: "#f8fafc",
                  border: "1px solid var(--border)",
                  borderRadius: 10,
                  padding: 14,
                  fontSize: "0.83rem",
                  marginBottom: 14,
                }}
              >
                {compiledSysPreview}
              </pre>
              <div style={{ fontSize: "0.82rem", fontWeight: 700, color: "var(--muted)", marginBottom: 4 }}>
                [各ターンで渡される User Prompt 構造サンプル（エリア辞書・メモリ要約・Plannerゴール）]
              </div>
              <pre
                style={{
                  whiteSpace: "pre-wrap",
                  background: "#f8fafc",
                  border: "1px solid var(--border)",
                  borderRadius: 10,
                  padding: 14,
                  fontSize: "0.83rem",
                  margin: 0,
                }}
              >
                {compiledUsrPreview}
              </pre>
            </div>
          </details>
        </form>
      )}

      {/* =================================================================== */}
      {/* TAB 2: Session Inspector & Automated Simulator                      */}
      {/* =================================================================== */}
      {activeTab === "sessions" && (
        <>
          <div className="card" style={{ padding: "14px 20px" }}>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 10, alignItems: "center", justifyContent: "space-between" }}>
              <span style={{ fontSize: "0.88rem", fontWeight: 600 }}>
                自動品質ゲート検査（単身・子育て対象学区・長期居住シニア・曖昧発話・短文スキップの5ペルソナ完走検証）
              </span>
              <button className="btn btn-outline btn-sm" disabled={busy} onClick={handleRunPersonas}>
                5ペルソナ一括自動完走テストを実行
              </button>
            </div>

            {simResult && (
              <div style={{ marginTop: 12, overflowX: "auto" }}>
                <table className="table-clean">
                  <thead>
                    <tr>
                      <th>ペルソナ</th>
                      <th>最終状態</th>
                      <th>回答数</th>
                      <th>抽出Episode</th>
                      <th>重複質問</th>
                      <th>属性違反</th>
                      <th>深掘り超過</th>
                      <th>品質判定</th>
                      <th>ログ確認</th>
                    </tr>
                  </thead>
                  <tbody>
                    {simResult.items.map((it) => (
                      <tr key={it.session_id}>
                        <td>{it.persona_label}</td>
                        <td>{it.final_state}</td>
                        <td>{it.respondent_turns}</td>
                        <td>{it.extracted_episodes_count}</td>
                        <td>{it.duplicate_question_count}</td>
                        <td>{it.attribute_violation_count}</td>
                        <td>{it.max_followup_exceeded_count}</td>
                        <td>
                          <span className={`badge ${it.passed_quality_gate ? "" : "warn"}`}>
                            {it.passed_quality_gate ? "PASS" : "CHECK"}
                          </span>
                        </td>
                        <td>
                          <button
                            className="btn btn-outline btn-sm"
                            onClick={() => loadSessionDetail(it.session_id)}
                          >
                            詳細を見る
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          <div className="qa-grid">
            <div className="card" style={{ maxHeight: "76vh", overflowY: "auto" }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10 }}>
                <h3 style={{ fontSize: "0.98rem", margin: 0 }}>直近セッション一覧 ({sessions.length})</h3>
                <button className="btn btn-outline btn-sm" onClick={refreshList}>更新</button>
              </div>
              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                {sessions.map((s) => {
                  const sid = String(s.session_id);
                  const isSelected = selectedSession?.session_id === sid;
                  return (
                    <button
                      key={sid}
                      type="button"
                      onClick={() => loadSessionDetail(sid)}
                      style={{
                        textAlign: "left",
                        padding: "10px 12px",
                        borderRadius: 10,
                        border: isSelected ? "2px solid var(--gemini-blue)" : "1px solid var(--border)",
                        background: isSelected ? "var(--gemini-soft)" : "#fff",
                        cursor: "pointer",
                      }}
                    >
                      <div style={{ display: "flex", justifyContent: "space-between", fontSize: "0.8rem" }}>
                        <strong>{String(s.anonymous_respondent_id)}</strong>
                        <span className="badge">{String(s.state)}</span>
                      </div>
                      <div style={{ fontSize: "0.78rem", color: "var(--muted)", marginTop: 3 }}>
                        {String(s.campaign_id)} / 回答 {String(s.respondent_turn_count)} ターン
                        {s.persona_code ? ` / ${String(s.persona_code)}` : ""}
                      </div>
                    </button>
                  );
                })}
              </div>
            </div>

            <div className="card" style={{ maxHeight: "76vh", overflowY: "auto" }}>
              {!selectedSession ? (
                <div style={{ color: "var(--muted)", fontSize: "0.92rem" }}>
                  左の一覧からセッションを選択すると、会話ログ・AIの判断理由を確認し、気になる質問に改善フラグを記録できます。
                </div>
              ) : (
                <div>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 12 }}>
                    <div>
                      <h3 style={{ fontSize: "1.02rem", margin: 0 }}>
                        {selectedSession.anonymous_respondent_id}（{selectedSession.area_name}）
                      </h3>
                      <div style={{ fontSize: "0.8rem", color: "var(--muted)" }}>
                        状態: {selectedSession.state} / 世帯: {selectedSession.profile?.household_type || "-"} / 居住形態:{" "}
                        {selectedSession.profile?.housing_type || "-"} / エリア:{" "}
                        {selectedSession.profile?.residence_zone || "-"}
                        {selectedSession.profile?.school_district
                          ? ` / 学区: ${selectedSession.profile.school_district}`
                          : ""}
                      </div>
                    </div>
                    <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                      {selectedSession.reward_summary.followup_interview_eligible && (
                        <span className="badge warn">
                          {selectedSession.reward_summary.followup_interview_opt_in
                            ? `5,000円個別面談 応募済 (${selectedSession.reward_summary.followup_preferred_format || ""})`
                            : "5,000円個別面談 対象学区"}
                        </span>
                      )}
                      <span className="badge">記録フラグ {sessionFlags.length} 件</span>
                    </div>
                  </div>

                  {flagTurn && (
                    <form
                      onSubmit={handleSaveFlag}
                      style={{
                        border: "2px solid var(--accent)",
                        background: "var(--accent-soft)",
                        borderRadius: 12,
                        padding: 14,
                        marginBottom: 16,
                      }}
                    >
                      <strong style={{ fontSize: "0.9rem" }}>
                        Turn #{flagTurn.turn_seq} への質問文フィードバック記録
                      </strong>
                      <div style={{ fontSize: "0.84rem", margin: "4px 0 10px" }}>「{flagTurn.scrubbed_text}」</div>
                      <div className="chip-group" style={{ marginBottom: 10 }}>
                        {ISSUE_TAG_OPTIONS.map((tag) => (
                          <button
                            key={tag.code}
                            type="button"
                            className={`chip ${selectedTags.includes(tag.code) ? "selected" : ""}`}
                            onClick={() =>
                              setSelectedTags((prev) =>
                                prev.includes(tag.code)
                                  ? prev.filter((t) => t !== tag.code)
                                  : [...prev, tag.code],
                              )
                            }
                          >
                            {tag.label}
                          </button>
                        ))}
                      </div>
                      <div style={{ display: "flex", gap: 8, marginBottom: 8 }}>
                        <input
                          className="text-input"
                          style={{ width: 160 }}
                          value={reviewerName}
                          onChange={(e) => setReviewerName(e.target.value)}
                          placeholder="レビュアー名"
                        />
                        <select
                          className="text-input"
                          style={{ width: 150 }}
                          value={severity}
                          onChange={(e) => setSeverity(e.target.value)}
                        >
                          <option value="MINOR">MINOR (軽微・改善案)</option>
                          <option value="MAJOR">MAJOR (不自然・重複)</option>
                          <option value="CRITICAL">CRITICAL (重大)</option>
                          <option value="GOOD">GOOD (良い質問例)</option>
                        </select>
                      </div>
                      <input
                        className="text-input"
                        placeholder="どう言い換えると自然か・気になった点などをメモ"
                        value={commentText}
                        onChange={(e) => setCommentText(e.target.value)}
                      />
                      <div style={{ display: "flex", gap: 8, marginTop: 10 }}>
                        <button type="submit" className="btn btn-primary btn-sm" disabled={busy}>
                          フラグを保存
                        </button>
                        <button
                          type="button"
                          className="btn btn-outline btn-sm"
                          onClick={() => setFlagTurn(null)}
                        >
                          キャンセル
                        </button>
                      </div>
                    </form>
                  )}

                  <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                    {selectedSession.turns.map((t) => (
                      <div
                        key={t.turn_id}
                        style={{
                          border: "1px solid var(--border)",
                          borderRadius: 10,
                          padding: "10px 12px",
                          background: t.role === "INTERVIEWER" ? "#fff" : "#f8fafc",
                        }}
                      >
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                          <div style={{ fontSize: "0.78rem", color: "var(--muted)", display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                            <strong>#{t.turn_seq} {t.role}</strong>
                            {t.planner_decision?.question_id && (
                              <span
                                style={{
                                  background: "#dbeafe",
                                  color: "#1e40af",
                                  fontWeight: 700,
                                  padding: "1px 7px",
                                  borderRadius: 999,
                                  fontSize: "0.74rem",
                                }}
                              >
                                {t.planner_decision.question_id}
                              </span>
                            )}
                            <span>
                              ｜ topic: <code>{t.topic_code}</code>
                              {t.slot_focus ? <> / slot: <code>{t.slot_focus}</code></> : null}
                            </span>
                          </div>
                          {t.role === "INTERVIEWER" && (
                            <button
                              type="button"
                              className="btn btn-outline btn-sm"
                              onClick={() => setFlagTurn(t)}
                            >
                              文言フラグを付ける
                            </button>
                          )}
                        </div>
                        <div style={{ marginTop: 6, fontSize: "0.93rem" }}>{t.scrubbed_text}</div>
                        {(t.map_pins && t.map_pins.length > 0
                          ? t.map_pins
                          : t.map_pin
                            ? [t.map_pin]
                            : []
                        ).map((pObj, pIdx) => (
                          <div
                            key={`${pIdx}-${pObj.lat}-${pObj.lng}`}
                            style={{
                              marginTop: 8,
                              padding: "8px 12px",
                              borderRadius: 10,
                              background: "#eff6ff",
                              border: "1px solid #bfdbfe",
                              fontSize: "0.82rem",
                              display: "flex",
                              flexWrap: "wrap",
                              gap: 12,
                              alignItems: "center",
                            }}
                          >
                            <span>
                              📍{" "}
                              <strong>
                                {(t.map_pins?.length || 0) > 1 ? `ピン${pIdx + 1}: ` : ""}
                                {pObj.label || "回答者マップピン指定"}
                              </strong>
                              （{pObj.lat.toFixed(5)}, {pObj.lng.toFixed(5)}）
                            </span>
                            <a
                              href={`https://www.google.com/maps?q=${pObj.lat},${pObj.lng}`}
                              target="_blank"
                              rel="noopener noreferrer"
                              style={{ color: "#1d4ed8", fontWeight: 700 }}
                            >
                              🗺️ Googleマップで確認 ↗
                            </a>
                            <a
                              href={`https://www.google.com/maps/@?api=1&map_action=pano&viewpoint=${pObj.lat},${pObj.lng}`}
                              target="_blank"
                              rel="noopener noreferrer"
                              style={{ color: "#0f766e", fontWeight: 700 }}
                            >
                              🚶 ストリートビューで現地確認 ↗
                            </a>
                          </div>
                        ))}
                        {t.planner_decision && (
                          <div style={{ marginTop: 6, fontSize: "0.76rem", color: "var(--muted)" }}>
                            Planner: <code>{t.planner_decision.action}</code> — {t.planner_decision.rationale_ja}
                            {t.llm_telemetry && (
                              <>
                                {" "}
                                ｜ Model: <code>{t.llm_telemetry.provider}/{t.llm_telemetry.model}</code> (
                                {t.llm_telemetry.latency_ms}ms)
                              </>
                            )}
                          </div>
                        )}
                      </div>
                    ))}
                  </div>

                  {selectedSession.episodes.length > 0 && (
                    <div style={{ marginTop: 20 }}>
                      <h4 style={{ fontSize: "0.95rem", margin: "0 0 10px" }}>
                        📍 抽出済み地域インサイト・座標リンク一覧（{selectedSession.episodes.length}件）
                      </h4>
                      <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                        {selectedSession.episodes.map((ep) => (
                          <div
                            key={ep.episode_id}
                            style={{
                              border: "1px solid var(--border)",
                              borderRadius: 10,
                              padding: "10px 12px",
                              fontSize: "0.85rem",
                              background: "#f8fafc",
                            }}
                          >
                            <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center", marginBottom: 4 }}>
                              <span className="badge">{ep.topic_code}</span>
                              {ep.candidate_place_name && (
                                <span className="badge warn">📍 {ep.candidate_place_name}</span>
                              )}
                              {typeof ep.lat === "number" && typeof ep.lng === "number" && (
                                <>
                                  <a
                                    href={`https://www.google.com/maps?q=${ep.lat},${ep.lng}`}
                                    target="_blank"
                                    rel="noopener noreferrer"
                                    style={{ fontSize: "0.8rem", color: "#1d4ed8", fontWeight: 700 }}
                                  >
                                    🗺️ Googleマップ ({ep.lat.toFixed(4)}, {ep.lng.toFixed(4)}) ↗
                                  </a>
                                  <a
                                    href={`https://www.google.com/maps/@?api=1&map_action=pano&viewpoint=${ep.lat},${ep.lng}`}
                                    target="_blank"
                                    rel="noopener noreferrer"
                                    style={{ fontSize: "0.8rem", color: "#0f766e", fontWeight: 700 }}
                                  >
                                    🚶 ストリートビュー ↗
                                  </a>
                                </>
                              )}
                            </div>
                            <div>{ep.self_contained_voice_text}</div>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>
          </div>
        </>
      )}
    </div>
  );
};
