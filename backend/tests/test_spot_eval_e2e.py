from __future__ import annotations

import os
from typing import Any, Dict, List

import httpx
import pytest
from fastapi.testclient import TestClient

os.environ["INTERVIEW_DB_BACKEND"] = "sqlite"
os.environ["INTERVIEW_SQLITE_PATH"] = ":memory:"
os.environ["GEMINI_API_KEY"] = ""
os.environ["OPENAI_API_KEY"] = ""

from app.core.config import settings
from app.main import create_app
from app.services.interview_orchestrator import InterviewOrchestrator
from app.services.llm_gateway import MultiLLMGateway
from app.services.repository import InterviewRepository
from app.services.sheets_export_service import SheetsExportService
from app.api.deps import get_orchestrator


def _build_isolated_client() -> tuple[TestClient, InterviewRepository]:
    repo = InterviewRepository(backend_mode="sqlite", sqlite_path=":memory:")
    gw = MultiLLMGateway(
        primary_provider="deterministic",
        secondary_provider="deterministic",
        gemini_api_key="",
        openai_api_key="",
        transport=httpx.MockTransport(lambda req: httpx.Response(503)),
    )
    orch = InterviewOrchestrator(repo=repo, gateway=gw)
    app = create_app()
    app.dependency_overrides[get_orchestrator] = lambda: orch
    return TestClient(app), repo


def test_attribute_themes_and_high_school_local_gate() -> None:
    client, _ = _build_isolated_client()

    # 1. 単身世帯：子育て・学校テーマが出ないこと
    s1 = client.post("/api/v2/sessions/start", json={"public_slug": "kamata-spot-v1"}).json()["session_id"]
    client.post(f"/api/v2/sessions/{s1}/consent", json={})
    v1 = client.post(
        f"/api/v2/sessions/{s1}/profile",
        json={
            "age_band": "20S",
            "gender": "MALE",
            "household_type": "SINGLE",
            "residence_zone": "蒲田駅東口",
            "housing_type": "RENTAL_MANSION",
            "residence_years_band": "Y1_3",
            "work_style": "OFFICE_WORKER",
            "mobility_modes": ["WALK", "TRAIN"],
        },
    ).json()
    codes1 = [t["topic_code"] for t in v1["spot_survey"]["themes"]]
    assert "SCHOOL_EDUCATION" not in codes1
    assert "LESSONS_CRAM" not in codes1
    assert "CHILDCARE_PARKS_DINING" not in codes1
    assert "COMMUTE" in codes1
    assert "HOUSING_AND_RELOCATION" in codes1

    # 2. 高校生以上＋過去に周辺の小中学校へ通学あり：学校・習い事テーマが出ること
    s2 = client.post("/api/v2/sessions/start", json={"public_slug": "kamata-spot-v1"}).json()["session_id"]
    client.post(f"/api/v2/sessions/{s2}/consent", json={})
    v2 = client.post(
        f"/api/v2/sessions/{s2}/profile",
        json={
            "age_band": "50S",
            "gender": "FEMALE",
            "household_type": "FAMILY_WITH_CHILDREN",
            "children_count": 1,
            "child_school_stages": ["HIGH_SCHOOL_PLUS"],
            "attended_local_school_in_past": True,
            "past_local_schools": ["蒲田中学校"],
            "residence_zone": "蒲田駅西口",
            "housing_type": "OWNED_MANSION",
            "residence_years_band": "GE_10",
            "work_style": "PART_TIME",
            "mobility_modes": ["BICYCLE"],
        },
    ).json()
    codes2 = [t["topic_code"] for t in v2["spot_survey"]["themes"]]
    assert "SCHOOL_EDUCATION" in codes2
    assert "LESSONS_CRAM" in codes2


@pytest.mark.anyio
async def test_full_15pt_flow_pii_scrub_billing_guard_and_sheets_export() -> None:
    client, repo = _build_isolated_client()
    captured_webhooks: List[Dict[str, Any]] = []

    def _mock_gas(request: httpx.Request) -> httpx.Response:
        import json as _json

        captured_webhooks.append(_json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"ok": True, "written": 15})

    s = client.post("/api/v2/sessions/start", json={"public_slug": "kamata-spot-v1"}).json()
    sid = s["session_id"]
    client.post(f"/api/v2/sessions/{sid}/consent", json={})
    prof = client.post(
        f"/api/v2/sessions/{sid}/profile",
        json={
            "age_band": "30S",
            "gender": "FEMALE",
            "household_type": "FAMILY_WITH_CHILDREN",
            "children_count": 1,
            "child_school_stages": ["ELEMENTARY"],
            "elementary_children_count": 1,
            "elementary_schools": ["蒲田小学校"],
            "residence_zone": "蒲田駅西口",
            "housing_type": "OWNED_MANSION",
            "residence_years_band": "Y3_10",
            "work_style": "OFFICE_WORKER",
            "mobility_modes": ["WALK", "BICYCLE"],
        },
    ).json()
    assert prof["spot_survey"]["earned_points"] == 0

    # まとめて入力：辞書一致 + 複数店舗チェーン + 未登録個人店
    parsed = client.post(
        f"/api/v2/sessions/{sid}/spot/parse",
        json={"topic_code": "SHOPPING_ERRANDS", "raw_input": "オーケーサガン店とマルエツと佐藤精肉店"},
    ).json()
    shop_cards = [c for c in parsed["spot_survey"]["draft_cards"] if c["topic_code"] == "SHOPPING_ERRANDS"]
    assert [c["match_status"] for c in shop_cards] == ["MATCHED", "AMBIGUOUS", "NEEDS_PIN"]

    # 未ピン状態での保存は400で拒否されること
    unpinned = shop_cards[2]
    bad = client.post(
        f"/api/v2/sessions/{sid}/spot/evaluate",
        json={
            "client_turn_id": "turn-unpinned",
            "card_id": unpinned["card_id"],
            "topic_code": "SHOPPING_ERRANDS",
            "spot_name": "佐藤精肉店",
            "rating": "CLOUDY",
            "comment": "お惣菜は美味しいけれど夕方は売り切れが多いです",
        },
    )
    assert bad.status_code == 400

    # 地図ピン指定後に保存（電話番号PII混入テストも兼ねる）→ +1pt ＆ 冪等リプレイ防止
    client.post(
        f"/api/v2/sessions/{sid}/spot/pin",
        json={"card_id": unpinned["card_id"], "spot_name": "佐藤精肉店", "lat": 35.5629, "lng": 139.7145},
    )
    ev = client.post(
        f"/api/v2/sessions/{sid}/spot/evaluate",
        json={
            "client_turn_id": "turn-ok-1",
            "card_id": unpinned["card_id"],
            "topic_code": "SHOPPING_ERRANDS",
            "spot_name": "佐藤精肉店",
            "rating": "CLOUDY",
            "comment": "連絡先090-1234-5678のお惣菜屋で味は良いが夕方売り切れる",
        },
    ).json()
    assert ev["spot_survey"]["earned_points"] == 1
    assert "090-1234-5678" not in ev["spot_survey"]["entries"][0]["comment_text"]

    # 同じ client_turn_id の再送ではポイントが二重加算されないこと
    dup = client.post(
        f"/api/v2/sessions/{sid}/spot/evaluate",
        json={
            "client_turn_id": "turn-ok-1",
            "card_id": unpinned["card_id"],
            "topic_code": "SHOPPING_ERRANDS",
            "spot_name": "佐藤精肉店",
            "rating": "CLOUDY",
            "comment": "連絡先090-1234-5678のお惣菜屋で味は良いが夕方売り切れる",
        },
    ).json()
    assert dup["spot_survey"]["earned_points"] == 1

    # AI追い質問へ回答 → +1pt（合計2pt）
    fup_id = ev["spot_survey"]["pending_followup"]["followup_id"]
    after_fup = client.post(
        f"/api/v2/sessions/{sid}/spot/followup",
        json={
            "client_turn_id": "turn-fup-1",
            "followup_id": fup_id,
            "answer_text": "平日の夕方は避けて土曜のお昼前に買いに行くようにしています",
        },
    ).json()
    assert after_fup["spot_survey"]["earned_points"] == 2

    # 15pt未満での完了は拒否されること
    early_comp = client.post(f"/api/v2/sessions/{sid}/spot/complete", json={})
    assert early_comp.status_code == 400

    # 通学校カード・街の雰囲気カード＋追い質問で15ptまで積み上げる
    preset_cards = [
        c
        for c in after_fup["spot_survey"]["draft_cards"]
        if c["entry_kind"] == "ITEM_EVAL"
    ]
    seq = 2
    cur_view = after_fup
    for pc in preset_cards:
        if cur_view["spot_survey"]["earned_points"] >= 15:
            break
        seq += 1
        cur_view = client.post(
            f"/api/v2/sessions/{sid}/spot/evaluate",
            json={
                "client_turn_id": f"turn-preset-{seq}",
                "card_id": pc["card_id"],
                "topic_code": pc["topic_code"],
                "spot_name": pc["spot_name"],
                "rating": "SUNNY" if seq % 2 == 0 else "CLOUDY",
                "comment": "先生方が丁寧で安心感がある一方、行事や連絡面では改善余地も感じます",
            },
        ).json()
        if cur_view["spot_survey"]["pending_followup"] and cur_view["spot_survey"]["earned_points"] < 15:
            seq += 1
            cur_view = client.post(
                f"/api/v2/sessions/{sid}/spot/followup",
                json={
                    "client_turn_id": f"turn-preset-fup-{seq}",
                    "followup_id": cur_view["spot_survey"]["pending_followup"]["followup_id"],
                    "answer_text": "アプリ連絡は便利になりましたが保護者会の日程調整は少し大変です",
                },
            ).json()

    assert cur_view["spot_survey"]["earned_points"] >= 15

    # 完了処理 → 500円ギフト eligible ＆ 蒲田小なので 5,000円個別面談案内 eligible！
    done_view = client.post(f"/api/v2/sessions/{sid}/spot/complete", json={}).json()
    assert done_view["state"] == "COMPLETED"
    assert done_view["reward_summary"]["eligible"] is True
    assert done_view["reward_summary"]["earned_amount_yen"] == 500
    assert done_view["reward_summary"]["followup_interview_eligible"] is True

    # 完了後にAI課金系エンドポイントを叩くと409で遮断されること（課金爆発防御）
    blocked = client.post(
        f"/api/v2/sessions/{sid}/spot/parse",
        json={"topic_code": "SHOPPING_ERRANDS", "raw_input": "東急ストア"},
    )
    assert blocked.status_code == 409

    # スプレッドシート書き出し検証（30列・スポット評価列・ポイント種別列・PII非混入）
    orig_url, orig_sec = settings.SHEETS_WEBHOOK_URL, settings.SHEETS_WEBHOOK_SECRET
    settings.SHEETS_WEBHOOK_URL = "https://script.google.com/macros/s/mock/exec"
    settings.SHEETS_WEBHOOK_SECRET = "test-secret"
    try:
        exporter = SheetsExportService(repo=repo, transport=httpx.MockTransport(_mock_gas))
        outcome = await exporter.export_session(sid)
        assert outcome == "COMPLETED"
        assert len(captured_webhooks) == 1
        sent = captured_webhooks[0]
        assert len(sent["columns"]) == 30
        assert sent["columns"][-2:] == ["スポット評価", "ポイント種別"]
        assert len(sent["rows"]) >= 15
        assert sent["rows"][0][8] == "スポット評価アンケート"
        assert "090-1234-5678" not in str(sent["rows"])
    finally:
        settings.SHEETS_WEBHOOK_URL = orig_url
        settings.SHEETS_WEBHOOK_SECRET = orig_sec
