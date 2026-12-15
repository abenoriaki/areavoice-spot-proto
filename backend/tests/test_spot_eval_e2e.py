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


_VARIED_COMMENTS = [
    "小児科の先生が穏やかで、子どもが怖がらずに診察を受けられるので本当に助かっています",
    "週末は家族で少し遠出して大型店に行き、まとめ買いとランチを楽しむのが定番になっています",
    "犬の散歩コースとして毎朝歩いていて、顔なじみの飼い主さんと立ち話をするのが楽しみです",
    "春になると川沿いの桜並木がとてもきれいで、毎年家族で写真を撮りに出かけています",
    "夜になると街灯が少なく人通りも減るので、子どもを一人で歩かせるのは正直不安があります",
    "保育園の待機は思ったより短かったものの、病児保育の空きが少ないのが共働きには悩みどころ",
    "朝の電車はかなり混みますが、乗り換えが一回で済むので通勤自体はそれほど苦になりません",
    "実家が近くにあって子どもの急な発熱でも頼れることが、ここに決めた一番の理由でした",
    "駅前の喫茶店は静かで長居しやすく、仕事帰りに一人でほっとする時間を過ごしています",
    "地元の神社のお祭りは子ども神輿もあって、地域の人と知り合えるきっかけになっています",
    "避難所の場所は知っていますが、実際にどんな備蓄があるのか分からず少し心配しています",
    "学校の先生は熱心ですが、連絡帳と配布物が多くて共働きだと追いつかないことがあります",
    "公園の遊具が新しくなって子どもが喜んでいる一方で、日陰が少なく夏場は使いにくいです",
    "商店街の個人店が減ってきているので、昔ながらの雰囲気が残るよう応援したい気持ちです",
    "家の近くに大きな病院があるのは安心ですが、土日に開いている診療所が少ないと感じます",
    "放課後に子どもが安心して過ごせる居場所がもう少し増えると、働く親としてはありがたいです",
]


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
    long_comment = "連絡先090-1234-5678のお惣菜屋さんで、味は良いけれど夕方にはよく売り切れてしまいます"
    ev = client.post(
        f"/api/v2/sessions/{sid}/spot/evaluate",
        json={
            "client_turn_id": "turn-ok-1",
            "card_id": unpinned["card_id"],
            "topic_code": "SHOPPING_EVERYDAY",
            "spot_name": "佐藤精肉店",
            "rating": "CLOUDY",
            "comment": long_comment,
        },
    ).json()
    theme_pts = {t["topic_code"]: t["theme_points"] for t in ev["spot_survey"]["themes"]}
    assert sum(theme_pts.values()) == 30
    assert ev["spot_survey"]["earned_points"] == theme_pts["SHOPPING_EVERYDAY"]
    assert "090-1234-5678" not in ev["spot_survey"]["entries"][0]["comment_text"]
    # 普段のお買い物は追い質問の対象外（☁️なので☔ルールにも当たらない）
    assert ev["spot_survey"]["pending_followup"] is None

    # 同じ client_turn_id の再送ではポイントが二重加算されないこと
    dup = client.post(
        f"/api/v2/sessions/{sid}/spot/evaluate",
        json={
            "client_turn_id": "turn-ok-1",
            "card_id": unpinned["card_id"],
            "topic_code": "SHOPPING_EVERYDAY",
            "spot_name": "佐藤精肉店",
            "rating": "CLOUDY",
            "comment": long_comment,
        },
    ).json()
    assert dup["spot_survey"]["earned_points"] == theme_pts["SHOPPING_EVERYDAY"]

    # 同じテーマに2件目を足してもポイントは増えない
    extra = client.post(
        f"/api/v2/sessions/{sid}/spot/map-tap",
        json={"topic_code": "SHOPPING_EVERYDAY", "lat": 35.5631, "lng": 139.7151},
    ).json()
    extra_card = next(
        c for c in extra["spot_survey"]["draft_cards"]
        if c["topic_code"] == "SHOPPING_EVERYDAY" and not c.get("saved_entry_id")
    )
    ev2 = client.post(
        f"/api/v2/sessions/{sid}/spot/evaluate",
        json={
            "client_turn_id": "turn-ok-2",
            "card_id": extra_card["card_id"],
            "topic_code": "SHOPPING_EVERYDAY",
            "spot_name": "駅前の八百屋さん",
            "rating": "SUNNY",
            "comment": "旬の野菜が安く手に入り、店主さんが料理の仕方まで教えてくれるのが楽しいです",
        },
    ).json()
    assert ev2["spot_survey"]["earned_points"] == theme_pts["SHOPPING_EVERYDAY"]

    # 全テーマに答える前の完了は拒否されること
    early_comp = client.post(f"/api/v2/sessions/{sid}/spot/complete", json={})
    assert early_comp.status_code == 400

    # 残りのテーマに1件ずつ答える（地図テーマは地図タップ、自由回答テーマは質問カード）
    cur_view = ev2
    seq = 10
    for idx, th in enumerate(ev2["spot_survey"]["themes"]):
        if th["topic_code"] == "SHOPPING_EVERYDAY":
            continue
        seq += 1
        comment = _VARIED_COMMENTS[idx % len(_VARIED_COMMENTS)]
        if th["mode"] == "ITEM_CARDS":
            cur_view = client.post(f"/api/v2/sessions/{sid}/spot/theme", json={"topic_code": th["topic_code"]}).json()
            card = next(
                c for c in cur_view["spot_survey"]["draft_cards"]
                if c["topic_code"] == th["topic_code"] and not c.get("saved_entry_id")
            )
            name = card["spot_name"]
        else:
            cur_view = client.post(
                f"/api/v2/sessions/{sid}/spot/map-tap",
                json={"topic_code": th["topic_code"], "lat": 35.56 + idx * 0.001, "lng": 139.71 + idx * 0.001},
            ).json()
            card = next(
                c for c in cur_view["spot_survey"]["draft_cards"]
                if c["topic_code"] == th["topic_code"] and not c.get("saved_entry_id")
            )
            name = f"テストの場所{idx}"
        cur_view = client.post(
            f"/api/v2/sessions/{sid}/spot/evaluate",
            json={
                "client_turn_id": f"turn-all-{seq}",
                "card_id": card["card_id"],
                "topic_code": th["topic_code"],
                "spot_name": name,
                "rating": "RAINY" if th["topic_code"] == "SAFETY_DISASTER" else "SUNNY",
                "comment": comment,
            },
        ).json()
        assert "spot_survey" in cur_view, cur_view
        fup = cur_view["spot_survey"]["pending_followup"]
        if th["topic_code"] in ("SAFETY_DISASTER", "ELEMENTARY_SCHOOL_FREE", "CHILDCARE_OVERALL", "REASON_FOR_LIVING"):
            assert fup is not None, th["topic_code"]
        if fup:
            before = cur_view["spot_survey"]["earned_points"]
            cur_view = client.post(
                f"/api/v2/sessions/{sid}/spot/followup",
                json={
                    "client_turn_id": f"turn-all-fup-{seq}",
                    "followup_id": fup["followup_id"],
                    "answer_text": "平日の夕方に子どもと通るときに特にそう感じていて、具体的には信号が短いのが心配です",
                },
            ).json()
            # 追い質問はポイントなし
            assert cur_view["spot_survey"]["earned_points"] == before

    # 全テーマに答えると、ちょうど30pt
    assert cur_view["spot_survey"]["earned_points"] == 30

    # 完了処理 → 500円ギフト eligible ＆ 蒲田小なので 5,000円個別面談案内 eligible！
    done_view = client.post(f"/api/v2/sessions/{sid}/spot/complete", json={}).json()
    assert done_view["state"] == "COMPLETED"
    assert done_view["reward_summary"]["eligible"] is True
    # 同じ質問で2か所目を評価しているので、基本500円＋ボーナス50円
    assert done_view["reward_summary"]["base_amount_yen"] == 500
    assert done_view["reward_summary"]["bonus_amount_yen"] == 50
    assert done_view["reward_summary"]["earned_amount_yen"] == 550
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
                "comment": _VARIED_COMMENTS[i + 1],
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


def test_theme_points_split_30_for_every_persona() -> None:
    from app.schemas.interview import RespondentProfileInput
    from app.services.spot_eval_service import allocate_theme_points, build_spot_themes

    personas = [
        dict(age_band="30S", gender="FEMALE", household_type="FAMILY_WITH_CHILDREN", children_count=1,
             child_school_stages=["ELEMENTARY"], elementary_schools=["蒲田小学校"], work_style="OFFICE_WORKER", has_pets=True),
        dict(age_band="20S", gender="MALE", household_type="SINGLE", work_style="OFFICE_WORKER"),
        dict(age_band="60S", gender="MALE", household_type="COUPLE"),
    ]
    for p in personas:
        themes = build_spot_themes(RespondentProfileInput(**p))
        allocate_theme_points(themes)
        assert sum(t.theme_points for t in themes) == 30
        assert max(t.theme_points for t in themes) - min(t.theme_points for t in themes) <= 1


def test_short_copy_and_duplicate_answers_are_rejected() -> None:
    client, _repo = _build_isolated_client()
    sid = client.post("/api/v2/sessions/start", json={"public_slug": "kamata-spot-v1"}).json()["session_id"]
    client.post(f"/api/v2/sessions/{sid}/consent", json={})
    client.post(f"/api/v2/sessions/{sid}/profile", json={"age_band": "40S", "gender": "MALE", "household_type": "COUPLE"})

    def add_and_eval(name, lat, comment, turn):
        v = client.post(f"/api/v2/sessions/{sid}/spot/map-tap", json={"topic_code": "SHOPPING_EVERYDAY", "lat": lat, "lng": 139.716}).json()
        card = [
            c for c in v["spot_survey"]["draft_cards"]
            if c["topic_code"] == "SHOPPING_EVERYDAY" and not c.get("saved_entry_id")
        ][-1]
        return client.post(
            f"/api/v2/sessions/{sid}/spot/evaluate",
            json={"client_turn_id": turn, "card_id": card["card_id"], "topic_code": "SHOPPING_EVERYDAY",
                  "spot_name": name, "rating": "SUNNY", "comment": comment},
        ), card

    short, card = add_and_eval("八百屋さん", 35.561, "安くて良い", "turn-short")
    assert short.status_code == 400 and "30文字" in short.json()["user_message"]
    ok = client.post(
        f"/api/v2/sessions/{sid}/spot/evaluate",
        json={"client_turn_id": "turn-ok-a", "card_id": card["card_id"], "topic_code": "SHOPPING_EVERYDAY",
              "spot_name": "八百屋さん", "rating": "SUNNY", "comment": _VARIED_COMMENTS[0]},
    )
    assert ok.status_code == 200
    copy, _ = add_and_eval("魚屋さん", 35.562, _VARIED_COMMENTS[0] + "。", "turn-copy")
    assert copy.status_code == 400 and "同じ内容" in copy.json()["user_message"]
    dup, _ = add_and_eval("八百屋さん", 35.563, _VARIED_COMMENTS[3], "turn-dup")
    assert dup.status_code == 400 and "すでに登録" in dup.json()["user_message"], dup.json()


def test_bonus_points_for_extra_spots() -> None:
    """2か所目以降は+1ボーナスpt（質問ごとに3ptまで）。2か所目以降は15文字でOK。"""
    client, _repo = _build_isolated_client()
    sid = client.post("/api/v2/sessions/start", json={"public_slug": "kamata-spot-v1"}).json()["session_id"]
    client.post(f"/api/v2/sessions/{sid}/consent", json={})
    client.post(f"/api/v2/sessions/{sid}/profile", json={"age_band": "40S", "gender": "MALE", "household_type": "COUPLE"})
    extra = ["駅に近くて帰りに寄りやすいお店です。", "品ぞろえが少ないけど店員さんが優しい。", "朝早くから開いていて便利だと思います。", "パンがおいしくて休日によく買います。", "夜遅くまで開いていてとても助かります。"]
    last = None
    for i in range(5):
        v = client.post(f"/api/v2/sessions/{sid}/spot/map-tap", json={"topic_code": "SHOPPING_EVERYDAY", "lat": 35.561 + i * 0.002, "lng": 139.716}).json()
        card = [c for c in v["spot_survey"]["draft_cards"] if c["topic_code"] == "SHOPPING_EVERYDAY" and not c.get("saved_entry_id")][-1]
        comment = _VARIED_COMMENTS[0] if i == 0 else extra[i]
        r = client.post(
            f"/api/v2/sessions/{sid}/spot/evaluate",
            json={"client_turn_id": f"turn-b{i}", "card_id": card["card_id"], "topic_code": "SHOPPING_EVERYDAY",
                  "spot_name": f"お店{i}", "rating": "SUNNY", "comment": comment},
        )
        assert r.status_code == 200, r.json()
        last = r.json()
    sp = last["spot_survey"]
    # 5か所評価 → 追加4か所だが、1つの質問の上限は3pt
    assert sp["bonus_points"] == 3
    assert sp["bonus_yen_per_point"] == 50
