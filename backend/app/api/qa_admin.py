from __future__ import annotations

import csv
import io
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.api.deps import get_orchestrator, require_qa_admin
from app.core.config import settings
from app.core.errors import ErrorCode, InterviewAppError
from app.schemas.interview import (
    AreaDictionaryCsvImportRequest,
    AreaDictionaryUpdateRequest,
    AreaPlaceBriefItem,
    CampaignCreateRequest,
    CampaignRecord,
    DEFAULT_PROMPT_LAYER1_BASE,
    OutboxRecord,
    PROPERTY_TYPE_PROMPT_PRESETS,
    PersonaBatchRunResponse,
    PersonaSimulationRunRequest,
    PlannerDecision,
    PromptTemplateRecord,
    PromptTemplateSaveRequest,
    PropertyTypeCode,
    RespondentProfileInput,
    SessionView,
    SessionWorkingMemory,
    SlotFocus,
    TopicCode,
    TurnFlagCreateRequest,
    TurnFlagRecord,
)
from app.services.interview_orchestrator import InterviewOrchestrator
from app.services.interview_playbook import (
    CATEGORY_LABELS_JA,
    SEGMENT_LABELS_JA,
    InterviewPlaybookConfig,
    ensure_complete_playbook,
    export_playbook_items_csv,
    import_playbook_items_csv,
)
from app.services.persona_simulator import PERSONA_CATALOG, run_persona_simulations
from app.services.planner_and_prompts import build_v5_theme_dialogue_prompts

router = APIRouter(
    prefix="/qa",
    tags=["Employee QA & Diagnostics"],
    dependencies=[Depends(require_qa_admin)],
)


class LocalLLMKeySetupRequest(BaseModel):
    gemini_api_key: Optional[str] = Field(default=None, max_length=300)
    openai_api_key: Optional[str] = Field(default=None, max_length=300)
    google_maps_api_key: Optional[str] = Field(default=None, max_length=300)
    primary_provider: str = Field(default="gemini", max_length=20)


def _persist_keys_outside_workspace(
    gemini_key: str,
    openai_key: str,
    primary: str,
    google_maps_key: Optional[str] = None,
) -> bool:
    """Googleドライブ同期外の ~/.config/areavoice/interview_v2.env に安全保存する（失敗時はメモリ反映のみ）."""
    try:
        cfg_dir = Path.home() / ".config" / "areavoice"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        env_file = cfg_dir / "interview_v2.env"
        existing: Dict[str, str] = {}
        if env_file.is_file():
            for line in env_file.read_text(encoding="utf-8").splitlines():
                s = line.strip()
                if s and not s.startswith("#") and "=" in s:
                    k, v = s.split("=", 1)
                    existing[k.strip()] = v.strip()
        if gemini_key:
            existing["GEMINI_API_KEY"] = gemini_key
        if openai_key:
            existing["OPENAI_API_KEY"] = openai_key
        if google_maps_key is not None and google_maps_key != "":
            existing["GOOGLE_MAPS_API_KEY"] = google_maps_key
        existing["LLM_PRIMARY_PROVIDER"] = primary
        lines = [f"{k}={v}" for k, v in existing.items()]
        env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.chmod(env_file, 0o600)
        return True
    except OSError:
        return False


@router.post("/llm-keys")
async def configure_local_llm_keys(
    request: Request,
    req: LocalLLMKeySetupRequest,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    forwarded = request.headers.get("cf-connecting-ip") or request.headers.get("x-forwarded-for")
    if forwarded or (settings.ENVIRONMENT or "development").strip().lower() not in ("development", "dev", "local"):
        raise InterviewAppError(
            ErrorCode.UNAUTHORIZED_QA_ACCESS,
            "APIキーの変更は手元のMac（http://127.0.0.1:8010/qa）からのみ行えます。",
            status_code=403,
        )

    g_key = (req.gemini_api_key or "").strip()
    o_key = (req.openai_api_key or "").strip()
    m_key = (req.google_maps_api_key or "").strip() if req.google_maps_api_key is not None else None
    primary = (req.primary_provider or "gemini").strip().lower()
    if primary not in ("gemini", "openai"):
        primary = "gemini"

    if g_key:
        orch.gateway.gemini_api_key = g_key
    if o_key:
        orch.gateway.openai_api_key = o_key
    if m_key is not None and m_key != "":
        settings.GOOGLE_MAPS_API_KEY = m_key
    orch.gateway.primary_provider = primary
    orch.gateway.secondary_provider = "openai" if primary == "gemini" else "gemini"

    persisted = _persist_keys_outside_workspace(
        gemini_key=orch.gateway.gemini_api_key,
        openai_key=orch.gateway.openai_api_key,
        primary=primary,
        google_maps_key=settings.GOOGLE_MAPS_API_KEY if m_key else None,
    )

    _, telemetry = await orch.gateway.generate_interviewer_question(
        system_prompt="あなたは接続確認アシスタントです。",
        user_prompt="「接続テストOKです！」と1文だけ返してください。",
        deterministic_fallback_fn=lambda: "FALLBACK",
    )
    connected = telemetry.provider in ("gemini", "openai")
    return {
        "connected": connected,
        "active_provider": telemetry.provider,
        "model": telemetry.model,
        "latency_ms": telemetry.latency_ms,
        "primary_failure_code": telemetry.primary_failure_code,
        "persisted_to_home_config": persisted,
        "google_maps_configured": bool((settings.GOOGLE_MAPS_API_KEY or "").strip()),
        "llm_gateway": orch.gateway.get_diagnostics(),
    }


@router.get("/diagnostics")
def get_qa_diagnostics(
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    outbox_items = orch.repo.list_outbox(limit=50)
    pending_cnt = sum(1 for o in outbox_items if o.sync_status != "SUCCEEDED")
    return {
        "db_backend": orch.repo.backend_mode,
        "campaigns_count": len(orch.repo.list_campaigns()),
        "outbox_pending_or_retryable": pending_cnt,
        "google_maps_configured": bool((settings.GOOGLE_MAPS_API_KEY or "").strip()),
        "llm_gateway": orch.gateway.get_diagnostics(),
    }


class PromptLayersUpdateRequest(BaseModel):
    prompt_version_label: str = Field(default="v2.3-custom", max_length=80)
    property_type_code: PropertyTypeCode = "FAMILY_RESIDENCE"
    property_location_context: Optional[str] = Field(default=None, max_length=2000)
    prompt_layer1_base: str = Field(..., min_length=20, max_length=4000)
    prompt_layer2_type: str = Field(..., min_length=10, max_length=4000)
    prompt_layer3_project_custom: str = Field(default="", max_length=4000)


def _build_prompt_layers_payload(camp: CampaignRecord) -> Dict[str, Any]:
    pol = camp.interview_policy
    sample_profile = RespondentProfileInput(
        age_band="30S",
        residence_zone=camp.area_brief.zones[0] if camp.area_brief.zones else "",
        housing_type="OWNED_MANSION",
        residence_years_band="Y3_10",
        work_style="HYBRID_REMOTE",
        household_type="FAMILY_WITH_CHILDREN" if pol.property_type_code == "FAMILY_RESIDENCE" else "COUPLE",
        children_count=1 if pol.property_type_code == "FAMILY_RESIDENCE" else 0,
        child_school_stages=["ELEMENTARY"] if pol.property_type_code == "FAMILY_RESIDENCE" else [],
        school_district=(
            camp.area_brief.target_school_districts[0]
            if (pol.property_type_code == "FAMILY_RESIDENCE" and camp.area_brief.target_school_districts)
            else ""
        ),
        mobility_modes=["WALK", "BICYCLE"],
    )
    compiled_sys, compiled_usr = build_v5_theme_dialogue_prompts(
        area_name=camp.area_name,
        area_brief=camp.area_brief,
        profile=sample_profile,
        memory=SessionWorkingMemory(),
        all_turns=[],
        active_topic_str=TopicCode.SHOPPING_ERRANDS.value,
        topic_followup_count=0,
        bonus_accepted=False,
        policy=pol,
    )
    return {
        "campaign_id": camp.campaign_id,
        "area_name": camp.area_name,
        "title": camp.title,
        "prompt_version_label": pol.prompt_version_label,
        "property_type_code": pol.property_type_code,
        "property_location_context": pol.property_location_context,
        "prompt_layer1_base": pol.prompt_layer1_base,
        "prompt_layer2_type": pol.prompt_layer2_type,
        "prompt_layer3_project_custom": pol.prompt_layer3_project_custom,
        "default_layer1_base": DEFAULT_PROMPT_LAYER1_BASE,
        "property_type_presets": PROPERTY_TYPE_PROMPT_PRESETS,
        "compiled_system_prompt_preview": compiled_sys,
        "compiled_user_prompt_preview": compiled_usr,
    }


@router.get("/prompts/{campaign_id}")
def get_campaign_prompt_layers(
    campaign_id: str,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    camp = orch.repo.get_campaign(campaign_id)
    if camp is None:
        raise InterviewAppError(ErrorCode.CAMPAIGN_NOT_OPEN, "キャンペーンが見つかりません。", 404)
    return _build_prompt_layers_payload(camp)


@router.put("/prompts/{campaign_id}")
def update_campaign_prompt_layers(
    campaign_id: str,
    req: PromptLayersUpdateRequest,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    camp = orch.repo.get_campaign(campaign_id)
    if camp is None:
        raise InterviewAppError(ErrorCode.CAMPAIGN_NOT_OPEN, "キャンペーンが見つかりません。", 404)

    next_loc_ctx = (
        req.property_location_context
        if req.property_location_context is not None
        else camp.interview_policy.property_location_context
    )
    updated_policy = camp.interview_policy.model_copy(
        update={
            "prompt_version_label": req.prompt_version_label.strip() or "v2.3-custom",
            "property_type_code": req.property_type_code,
            "property_location_context": next_loc_ctx,
            "prompt_layer1_base": req.prompt_layer1_base,
            "prompt_layer2_type": req.prompt_layer2_type,
            "prompt_layer3_project_custom": req.prompt_layer3_project_custom,
        }
    )
    saved = orch.repo.upsert_campaign(
        CampaignCreateRequest(
            campaign_id=camp.campaign_id,
            project_id=camp.project_id,
            area_id=camp.area_id,
            area_name=camp.area_name,
            title=camp.title,
            description=camp.description,
            public_slug=camp.public_slug,
            area_brief=camp.area_brief,
            interview_policy=updated_policy,
        )
    )
    return _build_prompt_layers_payload(saved)


@router.get("/prompt-templates", response_model=List[PromptTemplateRecord])
def list_saved_prompt_templates(
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> List[PromptTemplateRecord]:
    orch.repo.ensure_default_prompt_templates()
    return orch.repo.list_prompt_templates()


@router.post("/prompt-templates", response_model=PromptTemplateRecord)
def save_or_clone_prompt_template(
    req: PromptTemplateSaveRequest,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> PromptTemplateRecord:
    return orch.repo.save_prompt_template(req, is_builtin=False)


@router.delete("/prompt-templates/{template_id}")
def remove_saved_prompt_template(
    template_id: str,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> Dict[str, str]:
    orch.repo.delete_prompt_template(template_id)
    return {"deleted_template_id": template_id}


class PlaybookCsvImportRequest(BaseModel):
    csv_text: str = Field(..., min_length=1, max_length=500000)
    mode: str = Field(default="merge", pattern="^(merge|replace)$")


def _build_playbook_payload(camp: CampaignRecord) -> Dict[str, Any]:
    pb = ensure_complete_playbook(camp.interview_policy.playbook_config)
    return {
        "campaign_id": camp.campaign_id,
        "area_name": camp.area_name,
        "title": camp.title,
        "playbook_config": pb.model_dump(mode="json"),
        "segment_labels": SEGMENT_LABELS_JA,
        "category_labels": CATEGORY_LABELS_JA,
    }


@router.get("/playbook/{campaign_id}")
def get_campaign_playbook(
    campaign_id: str,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    camp = orch.repo.get_campaign(campaign_id)
    if camp is None:
        raise InterviewAppError(ErrorCode.CAMPAIGN_NOT_OPEN, "キャンペーンが見つかりません。", 404)
    return _build_playbook_payload(camp)


@router.put("/playbook/{campaign_id}")
def update_campaign_playbook(
    campaign_id: str,
    req: InterviewPlaybookConfig,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    camp = orch.repo.get_campaign(campaign_id)
    if camp is None:
        raise InterviewAppError(ErrorCode.CAMPAIGN_NOT_OPEN, "キャンペーンが見つかりません。", 404)
    complete_pb = ensure_complete_playbook(req)
    updated_policy = camp.interview_policy.model_copy(update={"playbook_config": complete_pb})
    saved = orch.repo.upsert_campaign(
        CampaignCreateRequest(
            campaign_id=camp.campaign_id,
            project_id=camp.project_id,
            area_id=camp.area_id,
            area_name=camp.area_name,
            title=camp.title,
            description=camp.description,
            public_slug=camp.public_slug,
            area_brief=camp.area_brief,
            interview_policy=updated_policy,
        )
    )
    return _build_playbook_payload(saved)


@router.post("/playbook/{campaign_id}/reset-defaults")
def reset_campaign_playbook_defaults(
    campaign_id: str,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    camp = orch.repo.get_campaign(campaign_id)
    if camp is None:
        raise InterviewAppError(ErrorCode.CAMPAIGN_NOT_OPEN, "キャンペーンが見つかりません。", 404)
    default_pb = ensure_complete_playbook(None)
    updated_policy = camp.interview_policy.model_copy(update={"playbook_config": default_pb})
    saved = orch.repo.upsert_campaign(
        CampaignCreateRequest(
            campaign_id=camp.campaign_id,
            project_id=camp.project_id,
            area_id=camp.area_id,
            area_name=camp.area_name,
            title=camp.title,
            description=camp.description,
            public_slug=camp.public_slug,
            area_brief=camp.area_brief,
            interview_policy=updated_policy,
        )
    )
    return _build_playbook_payload(saved)


@router.get("/playbook/{campaign_id}/export.csv")
def export_campaign_playbook_csv(
    campaign_id: str,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> Response:
    camp = orch.repo.get_campaign(campaign_id)
    if camp is None:
        raise InterviewAppError(ErrorCode.CAMPAIGN_NOT_OPEN, "キャンペーンが見つかりません。", 404)
    pb = ensure_complete_playbook(camp.interview_policy.playbook_config)
    csv_str = export_playbook_items_csv(pb)
    return Response(
        content=csv_str,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="areavoice_playbook_{campaign_id}.csv"'
        },
    )


@router.post("/playbook/{campaign_id}/import-csv")
def import_campaign_playbook_csv(
    campaign_id: str,
    req: PlaybookCsvImportRequest,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    camp = orch.repo.get_campaign(campaign_id)
    if camp is None:
        raise InterviewAppError(ErrorCode.CAMPAIGN_NOT_OPEN, "キャンペーンが見つかりません。", 404)
    cur_pb = ensure_complete_playbook(camp.interview_policy.playbook_config)
    merged_items, imported_cnt = import_playbook_items_csv(
        req.csv_text, existing_items=cur_pb.items, mode=req.mode
    )
    next_pb = cur_pb.model_copy(update={"items": merged_items})
    updated_policy = camp.interview_policy.model_copy(update={"playbook_config": next_pb})
    saved = orch.repo.upsert_campaign(
        CampaignCreateRequest(
            campaign_id=camp.campaign_id,
            project_id=camp.project_id,
            area_id=camp.area_id,
            area_name=camp.area_name,
            title=camp.title,
            description=camp.description,
            public_slug=camp.public_slug,
            area_brief=camp.area_brief,
            interview_policy=updated_policy,
        )
    )
    res = _build_playbook_payload(saved)
    res["imported_count"] = imported_cnt
    return res


@router.get("/dictionary/{campaign_id}")
def get_campaign_area_dictionary(
    campaign_id: str,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    camp = orch.repo.get_campaign(campaign_id)
    if camp is None:
        raise InterviewAppError(ErrorCode.CAMPAIGN_NOT_OPEN, "キャンペーンが見つかりません。", 404)
    return {
        "campaign_id": camp.campaign_id,
        "area_name": camp.area_name,
        "center_lat": camp.area_brief.center_lat,
        "center_lng": camp.area_brief.center_lng,
        "default_zoom": camp.area_brief.default_zoom,
        "known_places": [p.model_dump(mode="json") for p in camp.area_brief.known_places],
    }


@router.get("/dictionary/{campaign_id}/sakura")
def get_sakura_dictionary_status(
    campaign_id: str,
    refresh: bool = False,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    """さくら環境調査システムとの連携状況（取得件数・最終取得時刻・エラー）を確認する.

    refresh=true で今すぐ取り直す。読み取りのみで、データベースには書き込まない。
    """
    from app.services import sakura_dictionary

    camp = orch.repo.get_campaign(campaign_id)
    if camp is None:
        raise InterviewAppError(ErrorCode.CAMPAIGN_NOT_OPEN, "キャンペーンが見つかりません。", 404)
    base = list(camp.area_brief.known_places)
    merged = sakura_dictionary.effective_known_places(base, force_refresh=refresh)
    base_ids = {p.place_id for p in base}
    added = [p for p in merged if p.place_id not in base_ids]
    return {
        **sakura_dictionary.status_snapshot(),
        "builtin_count": len(base),
        "added_from_sakura_count": len(added),
        "effective_count": len(merged),
        "added_from_sakura": [
            {"name": p.name, "brand_group": p.brand_group, "category": p.category, "lat": p.lat, "lng": p.lng}
            for p in added[:300]
        ],
    }


@router.put("/dictionary/{campaign_id}")
def update_campaign_area_dictionary(
    campaign_id: str,
    req: AreaDictionaryUpdateRequest,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    camp = orch.repo.get_campaign(campaign_id)
    if camp is None:
        raise InterviewAppError(ErrorCode.CAMPAIGN_NOT_OPEN, "キャンペーンが見つかりません。", 404)
    updated_brief = camp.area_brief.model_copy(
        update={
            "center_lat": req.center_lat,
            "center_lng": req.center_lng,
            "default_zoom": req.default_zoom,
            "known_places": req.known_places,
        }
    )
    saved = orch.repo.update_campaign_area_brief(camp.campaign_id, updated_brief)
    return {
        "campaign_id": saved.campaign_id,
        "area_name": saved.area_name,
        "center_lat": saved.area_brief.center_lat,
        "center_lng": saved.area_brief.center_lng,
        "default_zoom": saved.area_brief.default_zoom,
        "known_places": [p.model_dump(mode="json") for p in saved.area_brief.known_places],
    }


def _parse_float_opt(val: str) -> Optional[float]:
    s = (val or "").strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


@router.post("/dictionary/{campaign_id}/import-csv")
def import_campaign_area_dictionary_csv(
    campaign_id: str,
    req: AreaDictionaryCsvImportRequest,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    camp = orch.repo.get_campaign(campaign_id)
    if camp is None:
        raise InterviewAppError(ErrorCode.CAMPAIGN_NOT_OPEN, "キャンペーンが見つかりません。", 404)

    cleaned_text = req.csv_text.lstrip("\ufeff").strip()
    if not cleaned_text:
        raise InterviewAppError(ErrorCode.VALIDATION_ERROR, "CSVデータが空です。", 400)

    first_line = cleaned_text.splitlines()[0]
    delimiter = "\t" if ("\t" in first_line and first_line.count("\t") >= first_line.count(",")) else ","
    reader = list(csv.reader(io.StringIO(cleaned_text), delimiter=delimiter))
    if not reader:
        raise InterviewAppError(ErrorCode.VALIDATION_ERROR, "読み取れる行がありません。", 400)

    header_map: Dict[str, int] = {}
    first_cells = [c.strip().lower() for c in reader[0]]
    header_keywords = {
        "place_id": ("place_id", "id", "施設id", "店舗id"),
        "name": ("name", "名称", "正式名称", "施設名", "店名", "店舗名", "スポット名"),
        "brand_group": ("brand_group", "brand", "ブランド", "ブランド名", "チェーン", "チェーン名"),
        "category": ("category", "カテゴリ", "種別", "業種", "place_type", "施設種別"),
        "location_hint": ("location_hint", "hint", "場所ヒント", "エリア", "住所", "住所/範囲", "位置ヒント", "目印"),
        "aliases": ("aliases", "alias", "alias_text", "通称", "別名", "表記ゆれ", "呼び方"),
        "lat": ("lat", "latitude", "緯度"),
        "lng": ("lng", "lon", "longitude", "経度"),
    }
    has_header = False
    for idx, cell in enumerate(first_cells):
        for field_key, kws in header_keywords.items():
            if cell in kws and field_key not in header_map:
                header_map[field_key] = idx
                has_header = True

    data_rows = reader[1:] if has_header else reader
    imported_items: List[AreaPlaceBriefItem] = []

    for r_idx, row in enumerate(data_rows, start=1):
        if not any(c.strip() for c in row):
            continue

        def _col(key: str, fallback_idx: int) -> str:
            if has_header:
                c_i = header_map.get(key, -1)
                return row[c_i].strip() if 0 <= c_i < len(row) else ""
            return row[fallback_idx].strip() if 0 <= fallback_idx < len(row) else ""

        if has_header:
            pid = _col("place_id", -1)
            name = _col("name", 0)
            brand = _col("brand_group", -1)
            cat = _col("category", -1)
            hint = _col("location_hint", -1)
            aliases_raw = _col("aliases", -1)
            lat_val = _parse_float_opt(_col("lat", -1))
            lng_val = _parse_float_opt(_col("lng", -1))
        else:
            # ヘッダーなし貼り付け時: 店名, ブランド, カテゴリ, 場所ヒント, 通称(|区切り), 緯度, 経度
            pid = ""
            name = _col("name", 0)
            brand = _col("brand_group", 1)
            cat = _col("category", 2)
            hint = _col("location_hint", 3)
            aliases_raw = _col("aliases", 4)
            lat_val = _parse_float_opt(_col("lat", 5))
            lng_val = _parse_float_opt(_col("lng", 6))

        if not name:
            continue
        if not pid:
            pid = f"DICT-{camp.area_id[-6:]}-{r_idx:03d}-{abs(hash(name)) % 1000:03d}"

        alias_list = [
            a.strip()
            for a in aliases_raw.replace("、", "|").replace(";", "|").replace(",", "|").split("|")
            if a.strip()
        ]
        imported_items.append(
            AreaPlaceBriefItem(
                place_id=pid,
                name=name,
                brand_group=brand,
                category=cat or "スーパー・施設",
                location_hint=hint,
                aliases=alias_list,
                lat=lat_val,
                lng=lng_val,
                importance_level="LEVEL_1",
            )
        )

    if not imported_items:
        raise InterviewAppError(
            ErrorCode.VALIDATION_ERROR,
            "有効な施設・店舗行が見つかりませんでした（最低限『name（店名）』列が必要です）。",
            400,
        )

    if req.mode == "replace":
        merged_places = imported_items
    else:
        existing_map: Dict[str, AreaPlaceBriefItem] = {
            p.place_id: p for p in camp.area_brief.known_places
        }
        by_name_id: Dict[str, str] = {p.name: p.place_id for p in camp.area_brief.known_places}
        for it in imported_items:
            target_id = by_name_id.get(it.name) or it.place_id
            it_fixed = it.model_copy(update={"place_id": target_id})
            existing_map[target_id] = it_fixed
        merged_places = list(existing_map.values())

    updated_brief = camp.area_brief.model_copy(update={"known_places": merged_places})
    saved = orch.repo.update_campaign_area_brief(camp.campaign_id, updated_brief)
    return {
        "campaign_id": saved.campaign_id,
        "imported_count": len(imported_items),
        "total_count": len(saved.area_brief.known_places),
        "known_places": [p.model_dump(mode="json") for p in saved.area_brief.known_places],
    }


@router.get("/dictionary/{campaign_id}/export.csv")
def export_campaign_area_dictionary_csv(
    campaign_id: str,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> Response:
    camp = orch.repo.get_campaign(campaign_id)
    if camp is None:
        raise InterviewAppError(ErrorCode.CAMPAIGN_NOT_OPEN, "キャンペーンが見つかりません。", 404)

    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf)
    writer.writerow(
        ["place_id", "name", "brand_group", "category", "location_hint", "aliases", "lat", "lng"]
    )
    for p in camp.area_brief.known_places:
        writer.writerow(
            [
                p.place_id,
                p.name,
                p.brand_group,
                p.category,
                p.location_hint,
                "|".join(p.aliases),
                "" if p.lat is None else p.lat,
                "" if p.lng is None else p.lng,
            ]
        )
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="area_dictionary_{camp.campaign_id}.csv"'
        },
    )


@router.get("/pins/export.csv")
def export_pinned_coordinates_csv(
    campaign_id: Optional[str] = Query(default=None),
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> Response:
    """回答者が地図上でピン指定した箇所および座標付き抽出エピソードの一覧を Googleマップ確認URL付きでCSV出力する."""
    sessions = orch.repo.list_recent_sessions(campaign_id=campaign_id, limit=200)
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf)
    writer.writerow(
        [
            "record_type",
            "created_at",
            "campaign_id",
            "session_id",
            "anonymous_respondent_id",
            "topic_code",
            "pin_source_or_kind",
            "place_or_pin_label",
            "respondent_text",
            "lat",
            "lng",
            "google_maps_url",
            "street_view_url",
        ]
    )

    for s in sessions:
        sid = str(s["session_id"])
        cid = str(s["campaign_id"])
        anon_id = str(s["anonymous_respondent_id"])
        turns = orch.repo.list_turns(sid)
        for t in turns:
            t_pins = t.map_pins if t.map_pins else ([t.map_pin] if t.map_pin else [])
            for p_idx, p_obj in enumerate(t_pins, start=1):
                lat_f = p_obj.lat
                lng_f = p_obj.lng
                writer.writerow(
                    [
                        "TURN_MAP_PIN",
                        t.created_at,
                        cid,
                        sid,
                        anon_id,
                        t.topic_code,
                        p_obj.pin_kind,
                        p_obj.label or f"回答者ピン指定地点#{p_idx}",
                        t.scrubbed_text,
                        f"{lat_f:.6f}",
                        f"{lng_f:.6f}",
                        f"https://www.google.com/maps?q={lat_f:.6f},{lng_f:.6f}",
                        f"https://www.google.com/maps/@?api=1&map_action=pano&viewpoint={lat_f:.6f},{lng_f:.6f}",
                    ]
                )
        episodes = orch.repo.list_episodes(sid)
        for ep in episodes:
            if ep.lat is not None and ep.lng is not None:
                writer.writerow(
                    [
                        "EXTRACTED_EPISODE",
                        ep.created_at,
                        cid,
                        sid,
                        anon_id,
                        ep.topic_code,
                        ep.pin_source or ep.place_confidence,
                        ep.candidate_place_name or "座標特定スポット",
                        ep.self_contained_voice_text,
                        f"{ep.lat:.6f}",
                        f"{ep.lng:.6f}",
                        f"https://www.google.com/maps?q={ep.lat:.6f},{ep.lng:.6f}",
                        f"https://www.google.com/maps/@?api=1&map_action=pano&viewpoint={ep.lat:.6f},{ep.lng:.6f}",
                    ]
                )

    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="interview_v2_map_pins.csv"'},
    )


@router.get("/campaigns", response_model=List[CampaignRecord])
def list_all_campaigns_qa(
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> List[CampaignRecord]:
    return orch.repo.list_campaigns()


@router.post("/campaigns", response_model=CampaignRecord)
def upsert_campaign_qa(
    req: CampaignCreateRequest,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> CampaignRecord:
    return orch.repo.upsert_campaign(req)


@router.get("/sessions")
def list_recent_sessions_qa(
    campaign_id: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> List[Dict[str, Any]]:
    rows = orch.repo.list_recent_sessions(campaign_id=campaign_id, limit=limit)
    results: List[Dict[str, Any]] = []
    for r in rows:
        results.append(
            {
                "session_id": str(r["session_id"]),
                "campaign_id": str(r["campaign_id"]),
                "anonymous_respondent_id": str(r["anonymous_respondent_id"]),
                "is_employee_simulation": bool(r.get("is_employee_simulation")),
                "persona_code": r.get("persona_code"),
                "state": str(r["state"]),
                "turn_state": str(r["turn_state"]),
                "respondent_turn_count": int(r.get("respondent_turn_count") or 0),
                "active_topic_code": str(r["active_topic_code"]),
                "bonus_accepted": bool(r.get("bonus_accepted")),
                "started_at": str(r["started_at"]),
                "completed_at": str(r["completed_at"]) if r.get("completed_at") else None,
                "last_active_at": str(r["last_active_at"]),
            }
        )
    return results


@router.get("/sessions/{session_id}")
def get_session_inspector_qa(
    session_id: str,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> Dict[str, Any]:
    view: SessionView = orch.build_session_view(session_id)
    all_flags = orch.repo.list_turn_flags(campaign_id=view.campaign_id)
    session_flags = [f for f in all_flags if str(f.get("session_id")) == session_id]
    return {
        "session": view.model_dump(mode="json"),
        "flags": session_flags,
    }


@router.post("/sessions/{session_id}/flags", response_model=TurnFlagRecord)
def create_turn_evaluation_flag(
    session_id: str,
    req: TurnFlagCreateRequest,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> TurnFlagRecord:
    orch.repo.get_session_raw(session_id)
    return orch.repo.add_turn_flag(
        session_id=session_id,
        turn_id=req.turn_id,
        reviewer_name=req.reviewer_name,
        issue_tags=list(req.issue_tags),
        severity=req.severity,
        comment_text=req.comment_text,
    )


@router.get("/flags")
def list_qa_flags(
    campaign_id: Optional[str] = Query(default=None),
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> List[Dict[str, Any]]:
    return orch.repo.list_turn_flags(campaign_id=campaign_id)


@router.get("/flags/export.csv")
def export_qa_flags_csv(
    campaign_id: Optional[str] = Query(default=None),
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> Response:
    flags = orch.repo.list_turn_flags(campaign_id=campaign_id)
    buf = io.StringIO()
    buf.write("\ufeff")  # Excel文字化け防止用 UTF-8 BOM
    writer = csv.writer(buf)
    writer.writerow(
        [
            "created_at",
            "campaign_id",
            "session_id",
            "anonymous_respondent_id",
            "persona_code",
            "turn_seq",
            "topic_code",
            "slot_focus",
            "severity",
            "issue_tags",
            "reviewer_name",
            "question_text",
            "comment_text",
        ]
    )
    for f in flags:
        tags_val = f.get("issue_tags") or []
        tags_str = "|".join(tags_val) if isinstance(tags_val, list) else str(tags_val)
        writer.writerow(
            [
                f.get("created_at", ""),
                f.get("campaign_id", ""),
                f.get("session_id", ""),
                f.get("anonymous_respondent_id", ""),
                f.get("persona_code") or "",
                f.get("turn_seq", ""),
                f.get("topic_code", ""),
                f.get("slot_focus") or "",
                f.get("severity", ""),
                tags_str,
                f.get("reviewer_name", ""),
                f.get("question_text", ""),
                f.get("comment_text", ""),
            ]
        )
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="interview_v2_qa_flags.csv"'},
    )


@router.get("/personas")
def list_persona_catalog() -> List[Dict[str, Any]]:
    return [
        {
            "persona_code": p.persona_code,
            "label_ja": p.label_ja,
            "profile": p.profile.model_dump(mode="json"),
        }
        for p in PERSONA_CATALOG.values()
    ]


@router.post("/simulations/run", response_model=PersonaBatchRunResponse)
async def run_qa_persona_simulations(
    req: PersonaSimulationRunRequest,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> PersonaBatchRunResponse:
    return await run_persona_simulations(req=req, orch=orch)


@router.get("/outbox", response_model=List[OutboxRecord])
def list_intake_outbox(
    limit: int = Query(default=50, ge=1, le=200),
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> List[OutboxRecord]:
    return orch.repo.list_outbox(limit=limit)


@router.post("/outbox/{session_id}/sync", response_model=OutboxRecord)
async def manual_sync_outbox_session(
    session_id: str,
    orch: InterviewOrchestrator = Depends(get_orchestrator),
) -> OutboxRecord:
    return await orch.intake_service.dispatch_outbox_session(session_id)
