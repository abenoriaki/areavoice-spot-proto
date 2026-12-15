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
    assert "ELEMENTARY_SCHOOL_FREE" not in codes1
    assert "JUNIOR_HIGH_SCHOOL_FREE" not in codes1
    assert "CHILDCARE_PARKS_DINING" not in codes1
    assert "PET_SERVICES" not in codes1
    assert "COMMUTE_FREE" in codes1
    assert "REASON_FOR_LIVING" in codes1
    assert "MEDICAL_CLINICS" in codes1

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
    assert "JUNIOR_HIGH_SCHOOL_FREE" in codes2
    assert "ELEMENTARY_SCHOOL_FREE" not in codes2
    jh_theme = next(t for t in v2["spot_survey"]["themes"] if t["topic_code"] == "JUNIOR_HIGH_SCHOOL_FREE")
    assert "通っていた" in jh_theme["prompt_ja"]

    # 3. 小学生のみ＋ペットあり：小学校・ペットは出て、中学校は出ないこと（ランダム間引きなし）
    s3 = client.post("/api/v2/sessions/start", json={"public_slug": "kamata-spot-v1"}).json()["session_id"]
    client.post(f"/api/v2/sessions/{s3}/consent", json={})
    r3 = client.post(
        f"/api/v2/sessions/{s3}/profile",
        json={
            "age_band": "30S",
            "gender": "FEMALE",
            "household_type": "FAMILY_WITH_CHILDREN",
            "children_count": 1,
            "child_school_stages": ["ELEMENTARY"],
            "elementary_schools": ["蒲田小学校"],
            "work_style": "OFFICE_WORKER",
            "has_pets": True,
        },
    )
    assert r3.status_code == 200
    codes3 = [t["topic_code"] for t in r3.json()["spot_survey"]["themes"]]
    for must in ("PET_SERVICES", "COMMUTE_FREE", "CHILDCARE_OVERALL", "ELEMENTARY_SCHOOL_FREE", "CHILDCARE_PARKS_DINING"):
        assert must in codes3
    assert "JUNIOR_HIGH_SCHOOL_FREE" not in codes3


@pytest.mark.anyio
async def test_full_30pt_flow_pii_scrub_billing_guard_and_sheets_export() -> None:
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
        json={"topic_code": "SHOPPING_EVERYDAY", "raw_input": "オーケーサガン店とマルエツと佐藤精肉店"},
    ).json()
    shop_cards = [c for c in parsed["spot_survey"]["draft_cards"] if c["topic_code"] == "SHOPPING_EVERYDAY"]
    assert [c["match_status"] for c in shop_cards] == ["MATCHED", "AMBIGUOUS", "NEEDS_PIN"]

    # 未ピン状態での保存は400で拒否されること
    unpinned = shop_cards[2]
    bad = client.post(
        f"/api/v2/sessions/{sid}/spot/evaluate",
        json={
            "client_turn_id": "turn-unpinned",
            "card_id": unpinned["card_id"],
            "topic_code": "SHOPPING_EVERYDAY",
            "spot_name": "佐藤精肉店",
            "rating": "CLOUDY",
            "comment": "お惣菜は美味しいけれど夕方は売り切れが多いです",
        },
    )
    assert bad.status_code == 400

    # 追い質問は「テーマ内のカードをすべて評価し終えてから」出るので、ほかの未評価カードは削除しておく
    for c in parsed["spot_survey"]["draft_cards"]:
        if c["topic_code"] == "SHOPPING_EVERYDAY" and c["card_id"] != unpinned["card_id"]:
            client.post(f"/api/v2/sessions/{sid}/spot/delete-card", json={"card_id": c["card_id"]})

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
            "topic_code": "SHOPPING_EVERYDAY",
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
            "topic_code": "SHOPPING_EVERYDAY",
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

    # 30pt未満での完了は拒否されること
    early_comp = client.post(f"/api/v2/sessions/{sid}/spot/complete", json={})
    assert early_comp.status_code == 400

    # 通学校カード・街の雰囲気カード＋追い質問で30ptまで積み上げる
    # 自由回答カードはテーマを開いた時に作られるので、自由回答テーマを順に開いてカードを集める
    cur_view = after_fup
    for th in after_fup["spot_survey"]["themes"]:
        if th["mode"] == "ITEM_CARDS":
            cur_view = client.post(
                f"/api/v2/sessions/{sid}/spot/theme", json={"topic_code": th["topic_code"]}
            ).json()
    preset_cards = [
        c
        for c in cur_view["spot_survey"]["draft_cards"]
        if c["entry_kind"] == "ITEM_EVAL"
    ]
    seq = 2
    for pc in preset_cards:
        if cur_view["spot_survey"]["earned_points"] >= 30:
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
        if cur_view["spot_survey"]["pending_followup"] and cur_view["spot_survey"]["earned_points"] < 30:
            seq += 1
            cur_view = client.post(
                f"/api/v2/sessions/{sid}/spot/followup",
                json={
                    "client_turn_id": f"turn-preset-fup-{seq}",
                    "followup_id": cur_view["spot_survey"]["pending_followup"]["followup_id"],
                    "answer_text": "アプリ連絡は便利になりましたが保護者会の日程調整は少し大変です",
                },
            ).json()

    # 自由回答だけで足りない分は、地図タップで追加したスポットの評価で積み上げる
    extra_spots = [
        (f"散歩コース{i}", 35.5600 + i * 0.001, 139.7150 + i * 0.001) for i in range(1, 16)
    ]
    for name, lat, lng in extra_spots:
        if cur_view["spot_survey"]["earned_points"] >= 30:
            break
        cur_view = client.post(
            f"/api/v2/sessions/{sid}/spot/map-tap",
            json={"topic_code": "SEASON_NATURE", "spot_name": name, "lat": lat, "lng": lng},
        ).json()
        card = next(
            c for c in cur_view["spot_survey"]["draft_cards"]
            if c["spot_name"] == name and not c.get("saved_entry_id")
        )
        seq += 1
        cur_view = client.post(
            f"/api/v2/sessions/{sid}/spot/evaluate",
            json={
                "client_turn_id": f"turn-map-{seq}",
                "card_id": card["card_id"],
                "topic_code": "SEASON_NATURE",
                "spot_name": name,
                "rating": "SUNNY",
                "comment": "春の桜がきれいで、散歩していると季節を感じられる好きな場所です",
            },
        ).json()
        if cur_view["spot_survey"]["pending_followup"] and cur_view["spot_survey"]["earned_points"] < 30:
            seq += 1
            cur_view = client.post(
                f"/api/v2/sessions/{sid}/spot/followup",
                json={
                    "client_turn_id": f"turn-map-fup-{seq}",
                    "followup_id": cur_view["spot_survey"]["pending_followup"]["followup_id"],
                    "answer_text": "週末の朝によく歩きます。ベンチがもう少しあると嬉しいです",
                },
            ).json()

    assert cur_view["spot_survey"]["earned_points"] >= 30
    item_pts = {e["points_awarded"] for e in cur_view["spot_survey"]["entries"] if e["entry_kind"] == "ITEM_EVAL"}
    spot_pts = {e["points_awarded"] for e in cur_view["spot_survey"]["entries"] if e["entry_kind"] == "SPOT_EVAL"}
    assert item_pts == {2} and spot_pts == {1}

    # 完了処理 → 500円ギフト eligible ＆ 蒲田小なので 5,000円個別面談案内 eligible！
    done_view = client.post(f"/api/v2/sessions/{sid}/spot/complete", json={}).json()
    assert done_view["state"] == "COMPLETED"
    assert done_view["reward_summary"]["eligible"] is True
    assert done_view["reward_summary"]["earned_amount_yen"] == 500
    assert done_view["reward_summary"]["followup_interview_eligible"] is True

    # 完了後にAI課金系エンドポイントを叩くと409で遮断されること（課金爆発防御）
    blocked = client.post(
        f"/api/v2/sessions/{sid}/spot/parse",
        json={"topic_code": "SHOPPING_EVERYDAY", "raw_input": "東急ストア"},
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


def test_split_raw_spot_mentions_handles_spaces_and_concatenation() -> None:
    from app.services.spot_eval_service import split_raw_spot_mentions

    known = ["マルエツ", "オーケー", "西友"]
    assert split_raw_spot_mentions("マルエツ オーケー 西友", known) == ["マルエツ", "オーケー", "西友"]
    assert split_raw_spot_mentions("マルエツ　オーケー", known) == ["マルエツ", "オーケー"]
    assert split_raw_spot_mentions("マルエツオーケー", known) == ["マルエツ", "オーケー"]
    assert split_raw_spot_mentions("マルエツ、オーケーとかよく行きます", known) == ["マルエツ", "オーケー"]
    assert split_raw_spot_mentions("まいばすけっと 蒲田駅前店", known) == ["まいばすけっと 蒲田駅前店"]
    assert split_raw_spot_mentions("大田区立 蒲田小学校", known) == ["大田区立 蒲田小学校"]


def test_unknown_spot_uses_google_places_when_key_is_set(monkeypatch) -> None:
    import app.services.spot_eval_service as svc

    client, _repo = _build_isolated_client()
    monkeypatch.setattr(svc.settings, "GOOGLE_MAPS_API_KEY", "test-key")

    async def fake_search(query, lat, lng, key, **kw):
        if query == "ひまわり歯科":
            return [{"place_id": "gplace:abc", "name": "ひまわり歯科医院", "address": "東京都大田区蒲田5丁目", "lat": 35.562, "lng": 139.716}]
        if query == "スタバ":
            return [
                {"place_id": "gplace:s1", "name": "スターバックス 蒲田東口店", "address": "蒲田4丁目", "lat": 35.561, "lng": 139.718},
                {"place_id": "gplace:s2", "name": "スターバックス グランデュオ蒲田店", "address": "蒲田7丁目", "lat": 35.562, "lng": 139.716},
            ]
        return []

    monkeypatch.setattr(svc, "search_google_place_candidates", fake_search)
    sid = client.post("/api/v2/sessions/start", json={"public_slug": "kamata-spot-v1"}).json()["session_id"]
    client.post(f"/api/v2/sessions/{sid}/consent", json={})
    client.post(f"/api/v2/sessions/{sid}/profile", json={"age_band": "30S", "gender": "FEMALE", "household_type": "SINGLE"})
    view = client.post(
        f"/api/v2/sessions/{sid}/spot/parse",
        json={"topic_code": "MEDICAL_CLINICS", "raw_input": "ひまわり歯科 スタバ 謎の店"},
    ).json()
    cards = {c["raw_mention"]: c for c in view["spot_survey"]["draft_cards"] if c["entry_kind"] == "SPOT_EVAL"}
    assert cards["ひまわり歯科"]["match_status"] == "MATCHED"
    assert cards["ひまわり歯科"]["spot_name"] == "ひまわり歯科医院"
    assert cards["ひまわり歯科"]["lat"] == 35.562
    assert cards["スタバ"]["match_status"] == "AMBIGUOUS"
    assert len(cards["スタバ"]["candidates"]) == 2
    assert cards["謎の店"]["match_status"] == "NEEDS_PIN"


def test_collapse_same_site_candidates() -> None:
    from app.services.spot_eval_service import _collapse_same_site

    hospital = [
        {"place_id": "1", "name": "東邦大学医療センター大森病院３号館地下", "address": "", "lat": 35.5636, "lng": 139.7303},
        {"place_id": "2", "name": "東邦大学医療センター大森病院救命救急センター", "address": "", "lat": 35.5640, "lng": 139.7310},
        {"place_id": "3", "name": "東邦大学医療センター大森病院1号館", "address": "", "lat": 35.5633, "lng": 139.7300},
    ]
    assert [c["name"] for c in _collapse_same_site(hospital)] == ["東邦大学医療センター大森病院"]
    # 近くにあるチェーンの別店舗はまとめない
    seven = [
        {"place_id": "1", "name": "セブン-イレブン 大森西3丁目店", "address": "", "lat": 35.5630, "lng": 139.7300},
        {"place_id": "2", "name": "セブン-イレブン 大森西5丁目店", "address": "", "lat": 35.5645, "lng": 139.7310},
    ]
    assert len(_collapse_same_site(seven)) == 2



def test_followup_waits_until_all_cards_in_theme_are_rated() -> None:
    client, _repo = _build_isolated_client()
    sid = client.post("/api/v2/sessions/start", json={"public_slug": "kamata-spot-v1"}).json()["session_id"]
    client.post(f"/api/v2/sessions/{sid}/consent", json={})
    client.post(f"/api/v2/sessions/{sid}/profile", json={"age_band": "40S", "gender": "MALE", "household_type": "COUPLE"})
    view = client.post(
        f"/api/v2/sessions/{sid}/spot/parse",
        json={"topic_code": "SHOPPING_EVERYDAY", "raw_input": "西友、オーケー"},
    ).json()
    cards = [c for c in view["spot_survey"]["draft_cards"] if c["topic_code"] == "SHOPPING_EVERYDAY"]
    for i, c in enumerate(cards):
        if c.get("lat") is None:
            client.post(f"/api/v2/sessions/{sid}/spot/pin", json={"card_id": c["card_id"], "lat": 35.562, "lng": 139.716 + i * 0.001})
    ratings = ["SUNNY", "RAINY"]
    for i, c in enumerate(cards):
        view = client.post(
            f"/api/v2/sessions/{sid}/spot/evaluate",
            json={
                "client_turn_id": f"turn-wait-{i}",
                "card_id": c["card_id"],
                "topic_code": "SHOPPING_EVERYDAY",
                "spot_name": c["spot_name"],
                "rating": ratings[i],
                "comment": "品揃えは良いけれど夕方はレジがとても混みます",
            },
        ).json()
        assert "spot_survey" in view, view
        if i < len(cards) - 1:
            assert view["spot_survey"]["pending_followup"] is None
    fup = view["spot_survey"]["pending_followup"]
    assert fup is not None
    # ☔の回答が優先して追い質問の対象になる
    assert fup["spot_name"] == cards[1]["spot_name"]


def test_test_memo_is_saved_as_qa_flag() -> None:
    client, repo = _build_isolated_client()
    sid = client.post("/api/v2/sessions/start", json={"public_slug": "kamata-spot-v1"}).json()["session_id"]
    client.post(f"/api/v2/sessions/{sid}/consent", json={})
    client.post(f"/api/v2/sessions/{sid}/profile", json={"age_band": "40S", "gender": "MALE", "household_type": "COUPLE"})
    client.post(f"/api/v2/sessions/{sid}/spot/parse", json={"topic_code": "SHOPPING_EVERYDAY", "raw_input": "西友"})
    r = client.post(
        f"/api/v2/sessions/{sid}/test-memo",
        json={"comment_text": "候補の並び順が分かりにくい", "topic_label": "普段のお買い物"},
    )
    assert r.status_code == 200, r.text
    flags = [f for f in repo.list_turn_flags() if f["session_id"] == sid]
    assert flags and flags[0]["comment_text"].startswith("[普段のお買い物] 候補の並び順")
