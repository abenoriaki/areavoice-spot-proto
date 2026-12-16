"""さくら環境調査システム連携（地域辞書）と、辞書にない支店の Google 補完のテスト."""

from __future__ import annotations

import time

import pytest

from app.services import sakura_dictionary, spot_eval_service
from tests.test_spot_eval_e2e import _build_isolated_client

# さくらブリッジ（areavoice_bridge.php?action=export）が返す形のサンプル
BRIDGE_EXPORT_SAMPLE = {
    "project_id": "PROJ-KAMATA-01",
    "property_data": {"name": "AREAVOICE（エレフロッグ）蒲田1丁目"},
    "places": [
        {
            "place_id": "PLACE-SAKURA-0012-F00031",
            "name": "マルエツ 梅屋敷店",
            "category": "商業・飲食",
            "latitude": 35.5668,
            "longitude": 139.7262,
            "geometry_type": "Point",
            "importance_level": "LEVEL_1",
            "aliases": [],
            "verified_fact_note": "種別: スーパー / 営業時間: 9:00-24:00",
        },
        {
            "place_id": "PLACE-SAKURA-0012-F00032",
            "name": "大田区立東蒲小学校",
            "category": "教育・子育て",
            "latitude": 35.5641,
            "longitude": 139.7255,
            "importance_level": "LEVEL_1",
            "verified_fact_note": "種別: 小学校",
        },
        {"place_id": "X", "name": "", "latitude": 1, "longitude": 1},
        {"place_id": "Y", "name": "座標なし施設"},
    ],
    "bridge_diagnostics": {"sakura_project_name": "AREAVOICE（エレフロッグ）蒲田1丁目"},
}


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    sakura_dictionary.reset_cache_for_tests()
    monkeypatch.delenv("SAKURA_BRIDGE_SOURCE_URL", raising=False)
    yield
    sakura_dictionary.reset_cache_for_tests()


def _fake_fetch_ok(brands):
    places = sakura_dictionary.convert_bridge_places(BRIDGE_EXPORT_SAMPLE, brands)
    sakura_dictionary._cache.places = places
    sakura_dictionary._cache.fetched_at = time.time()
    sakura_dictionary._cache.last_attempt_at = time.time()


def test_convert_bridge_places_builds_aliases_and_skips_bad_rows() -> None:
    items = sakura_dictionary.convert_bridge_places(BRIDGE_EXPORT_SAMPLE, ["マルエツ"])
    assert [i.name for i in items] == ["マルエツ 梅屋敷店", "大田区立東蒲小学校"]
    maru = items[0]
    assert maru.brand_group == "マルエツ"
    assert "梅屋敷のマルエツ" in maru.aliases and "マルエツ梅屋敷店" in maru.aliases
    assert maru.category == "スーパー"
    assert items[1].category == "教育・学校"


def test_url_must_be_https_and_token_not_in_url(monkeypatch) -> None:
    monkeypatch.setenv("SAKURA_BRIDGE_SOURCE_URL", "http://example.com/bridge.php")
    with pytest.raises(ValueError):
        sakura_dictionary._validated_source_url()
    monkeypatch.setenv("SAKURA_BRIDGE_SOURCE_URL", "https://example.com/b.php?token=abc&project_id=12")
    url = sakura_dictionary._validated_source_url()
    assert "token" not in url and "action=export" in url and "project_id=12" in url


def test_not_configured_uses_builtin_only() -> None:
    client, repo = _build_isolated_client()
    camp = repo.get_campaign("CAMP-KAMATA-SPOT-V1")
    # さくら未設定なら、内蔵の辞書＋環境調査の施設表だけ（さくらには取りにいかない）
    eff = sakura_dictionary.effective_known_places(camp.area_brief.known_places)
    expected = sakura_dictionary.merge_survey_places(
        list(camp.area_brief.known_places), list(sakura_dictionary.survey_file_places())
    )
    assert len(eff) == len(expected) > len(camp.area_brief.known_places)
    assert sakura_dictionary._cache.last_attempt_at == 0


def test_sakura_places_are_used_for_matching(monkeypatch) -> None:
    monkeypatch.setenv("SAKURA_BRIDGE_SOURCE_URL", "https://example.com/areavoice_bridge.php?project_id=12")
    monkeypatch.setattr(sakura_dictionary, "_fetch_now", _fake_fetch_ok)
    client, _repo = _build_isolated_client()
    sid = client.post("/api/v2/sessions/start", json={"public_slug": "kamata-spot-v1"}).json()["session_id"]
    client.post(f"/api/v2/sessions/{sid}/consent", json={})
    client.post(f"/api/v2/sessions/{sid}/profile", json={"age_band": "40S", "gender": "MALE", "household_type": "COUPLE"})
    view = client.post(
        f"/api/v2/sessions/{sid}/spot/parse",
        json={"topic_code": "SHOPPING_EVERYDAY", "raw_input": "梅屋敷のマルエツ"},
    ).json()
    card = [c for c in view["spot_survey"]["draft_cards"] if c["topic_code"] == "SHOPPING_EVERYDAY"][-1]
    assert card["spot_name"] == "マルエツ 梅屋敷店"
    assert card["match_status"] == "MATCHED"


def test_unknown_branch_of_known_chain_asks_google(monkeypatch) -> None:
    """辞書にない支店でも、Google の候補が辞書の別店舗より先に出る."""
    calls = []

    async def fake_google(query, lat, lng, key, **kw):
        calls.append(query)
        return [{"place_id": "G1", "name": "マルエツ 大森西店", "address": "大田区大森西9-9-9", "lat": 35.5735, "lng": 139.7275}]

    monkeypatch.setattr(spot_eval_service, "search_google_place_candidates", fake_google)
    monkeypatch.setattr(spot_eval_service.settings, "GOOGLE_MAPS_API_KEY", "test-key")
    client, _repo = _build_isolated_client()
    sid = client.post("/api/v2/sessions/start", json={"public_slug": "kamata-spot-v1"}).json()["session_id"]
    client.post(f"/api/v2/sessions/{sid}/consent", json={})
    client.post(f"/api/v2/sessions/{sid}/profile", json={"age_band": "40S", "gender": "MALE", "household_type": "COUPLE"})
    view = client.post(
        f"/api/v2/sessions/{sid}/spot/parse",
        json={"topic_code": "SHOPPING_EVERYDAY", "raw_input": "マルエツ大森西店"},
    ).json()
    card = [c for c in view["spot_survey"]["draft_cards"] if c["topic_code"] == "SHOPPING_EVERYDAY"][-1]
    assert calls == ["マルエツ大森西店"]
    assert card["match_status"] == "AMBIGUOUS"
    assert card["candidates"][0]["name"] == "マルエツ 大森西店"
    assert len(card["candidates"]) >= 2  # 辞書の別のマルエツも残る

    # チェーン名だけ（「マルエツ」）なら Google は呼ばない
    calls.clear()
    client.post(
        f"/api/v2/sessions/{sid}/spot/parse",
        json={"topic_code": "SHOPPING_EVERYDAY", "raw_input": "マルエツ"},
    )
    assert calls == []


def test_csv_import_accepts_data_master_headers() -> None:
    """データマスター（06_PLACE_MASTER）と同じ見出しのCSVを、そのまま辞書に取り込める."""
    client, repo = _build_isolated_client()
    csv_text = (
        "place_id,正式名称,place_type,住所/範囲,緯度,経度,通称\n"
        "PLACE-MARUETSU-UMEYASHIKI,マルエツ 梅屋敷店,スーパー,大田区蒲田1-1-7,35.5668,139.7262,梅屋敷のマルエツ|マルエツ梅屋敷\n"
    )
    res = client.post(
        "/api/v2/qa/dictionary/CAMP-KAMATA-SPOT-V1/import-csv",
        json={"csv_text": csv_text, "mode": "merge"},
    )
    assert res.status_code == 200, res.json()
    camp = repo.get_campaign("CAMP-KAMATA-SPOT-V1")
    hit = next(p for p in camp.area_brief.known_places if p.place_id == "PLACE-MARUETSU-UMEYASHIKI")
    assert hit.name == "マルエツ 梅屋敷店" and hit.lat == 35.5668 and "梅屋敷のマルエツ" in hit.aliases
    assert hit.category == "スーパー" and hit.location_hint == "大田区蒲田1-1-7"


def test_survey_facility_table_is_in_dictionary() -> None:
    """環境調査の施設表（蒲田1丁目）の施設が辞書に入り、名前・呼び方で1件に決まる."""
    from app.services import spot_eval_service as svc

    _client, repo = _build_isolated_client()
    camp = repo.get_campaign("CAMP-KAMATA-SPOT-V1")
    eff = sakura_dictionary.effective_known_places(camp.area_brief.known_places)
    assert len(sakura_dictionary.survey_file_places()) == 99
    assert all(p.lat and p.lng for p in sakura_dictionary.survey_file_places())
    for q, expect in [
        ("マルエツ梅屋敷店", "マルエツ 梅屋敷店"),
        ("梅屋敷のマルエツ", "マルエツ 梅屋敷店"),
        ("まいばすけっと蒲田1丁目店", "まいばすけっと 蒲田1丁目店"),
        ("蒲田小", "大田区立蒲田小学校"),
        ("東邦大学病院", "東邦大学医療センター大森病院"),
        ("グランデュオ", "グランデュオ蒲田"),
        ("呑川", "呑川緑道"),
    ]:
        status, hit, _ = svc._match_place_against_dictionary(q, eff, True)
        assert status == "MATCHED" and hit is not None and hit.name == expect, (q, status, hit)
