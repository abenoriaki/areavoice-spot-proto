from __future__ import annotations

import contextlib
import datetime
import hashlib
import hmac
import json
from pathlib import Path
import queue
import secrets
import sqlite3
import threading
import time
from typing import Any, Dict, Iterator, List, Optional, Tuple
import uuid

from app.core.config import settings
from app.core.errors import ErrorCode, InterviewAppError
from app.schemas.interview import (
    AreaBrief,
    AreaPlaceBriefItem,
    CampaignCreateRequest,
    CampaignRecord,
    DEFAULT_PROMPT_LAYER1_BASE,
    ExtractedEpisodeRecord,
    InputModality,
    InterviewPolicy,
    LLMTelemetry,
    MapPinData,
    OutboxRecord,
    PROPERTY_TYPE_PROMPT_PRESETS,
    PlannerDecision,
    PromptTemplateRecord,
    PromptTemplateSaveRequest,
    RespondentProfileInput,
    RewardSummary,
    SessionState,
    SessionWorkingMemory,
    TurnFlagRecord,
    TurnRecord,
    TurnState,
)


# エリア外・無効回答の連続で打ち切ったセッション（失格）は、完了扱いでも書き出し・本体送信・人数に含めない（12/9 監査）
_PG_NOT_DISQUALIFIED = (
    "COALESCE((s.working_memory_json->>'disqualified_out_of_area')::boolean, false) = false AND COALESCE((s.working_memory_json->>'disqualified_by_invalid')::boolean, false) = false"
)
_LITE_NOT_DISQUALIFIED = (
    "COALESCE(json_extract(s.working_memory_json, '$.disqualified_out_of_area'), 0) = 0 AND COALESCE(json_extract(s.working_memory_json, '$.disqualified_by_invalid'), 0) = 0"
)


def utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def hash_resume_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _encrypt_local_vault_bytes(plain_text: str, secret_key: str) -> bytes:
    """ローカルSQLite検証用の簡易HMAC-XOR封緘（本番PostgreSQLでは pgcrypto pgp_sym_encrypt を使用）."""
    data = (plain_text or "").encode("utf-8")
    nonce = secrets.token_bytes(16)
    stream = bytearray()
    counter = 0
    while len(stream) < len(data):
        block = hmac.new(
            secret_key.encode("utf-8"),
            nonce + counter.to_bytes(4, "big"),
            hashlib.sha256,
        ).digest()
        stream.extend(block)
        counter += 1
    cipher = bytes(a ^ b for a, b in zip(data, stream[: len(data)]))
    return nonce + cipher


DEFAULT_KAMATA_CAMPAIGN = CampaignCreateRequest(
    campaign_id="CAMP-KAMATA-SPOT-V1",
    project_id="PROJ-KAMATA-01",
    area_id="AREA-KAMATA",
    area_name="蒲田・梅屋敷エリア",
    title="蒲田・梅屋敷 暮らしのスポット評価インタビュー",
    description="ご近所のお店・公園・通学校・街の雰囲気などを☀️晴れ・☁️曇り・☔雨で評価し、理由やAIからの一言追い質問にお答えいただくアンケートです（目安15〜20ポイントで達成）。",
    public_slug="kamata-spot-v1",
    area_brief=AreaBrief(
        area_summary="JR蒲田駅・東急線・京急蒲田駅・梅屋敷駅周辺の商業集積と住宅街・文教生活圏",
        center_lat=35.5625,
        center_lng=139.7160,
        default_zoom=16,
        stations=["JR蒲田駅（西口）", "JR蒲田駅（東口）", "東急池上線・多摩川線 蒲田駅", "京急蒲田駅", "梅屋敷駅", "蓮沼駅"],
        zones=["蒲田駅西口", "蒲田駅東口", "梅屋敷周辺", "京急蒲田駅周辺", "新蒲田周辺", "その他"],
        target_school_districts=[
            "蒲田小学校・蒲田中学校区",
        ],
        nearby_school_districts=[
            "南蒲小学校・御園中学校区",
            "新宿小学校区",
            "相生小学校区",
            "道塚小学校区",
            "東蒲小学校区",
            "出雲小学校区",
            "志茂田小学校・志茂田中学校区",
            "その他の近隣学区・学区名は不明",
        ],
        elementary_school_options=[
            "蒲田小学校",
            "南蒲小学校",
            "新宿小学校",
            "相生小学校",
            "道塚小学校",
            "東蒲小学校",
            "出雲小学校",
            "志茂田小学校",
            "私立の小学校",
            "その他",
        ],
        junior_high_school_options=[
            "蒲田中学校",
            "御園中学校",
            "私立の中学校",
            "その他",
        ],
        known_places=[
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-01",
                name="JR蒲田駅 西口広場・グランデュオ蒲田・東急プラザ",
                category="交通・駅ビル",
                location_hint="JR蒲田駅直結・西蒲田7丁目",
                lat=35.5625,
                lng=139.7160,
                aliases=["蒲田駅西口", "グランデュオ", "グランデュオ蒲田", "東急プラザ", "東急ストア"],
                importance_level="LEVEL_1",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-02",
                name="サンライズ蒲田・バーボンロード周辺",
                category="商業・商店街",
                location_hint="JR蒲田駅西口アーケード",
                lat=35.5632,
                lng=139.7138,
                aliases=["サンライズ", "サンライズ商店街", "サンライズ蒲田", "バーボンロード"],
                importance_level="LEVEL_1",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-03",
                name="京急蒲田商店街あすと・ウィングキッチン京急蒲田",
                category="商業・商店街",
                location_hint="京急蒲田駅西口・蒲田4丁目",
                lat=35.5608,
                lng=139.7236,
                aliases=["あすと", "あすと商店街", "ウィングキッチン", "京急蒲田駅"],
                importance_level="LEVEL_1",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-04",
                name="ぷらもーる梅屋敷商店街",
                category="商業・商店街",
                location_hint="京急梅屋敷駅西側・蒲田2丁目",
                lat=35.5694,
                lng=139.7265,
                aliases=["梅屋敷商店街", "ぷらもーる"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-05",
                name="西六郷公園（タイヤ公園）",
                category="公園・子育て",
                location_hint="JR線路沿い・西六郷1丁目",
                lat=35.5529,
                lng=139.7126,
                aliases=["タイヤ公園", "西六郷公園"],
                importance_level="LEVEL_1",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-05B",
                name="蒲田本町一丁目公園・アロマスクエア周辺",
                category="公園・子育て",
                location_hint="蒲田本町1丁目・蒲田5丁目",
                lat=35.5579,
                lng=139.7215,
                aliases=["アロマスクエア", "蒲田本町公園", "相生児童公園"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-06",
                name="ライフ 西蒲田店",
                brand_group="ライフ",
                category="スーパー",
                location_hint="西蒲田6丁目・環八北側",
                lat=35.5656,
                lng=139.7088,
                aliases=["ライフ西蒲田店", "ライフ西蒲田", "西蒲田のライフ"],
                importance_level="LEVEL_1",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-07A",
                name="マルエツ 蒲田店",
                brand_group="マルエツ",
                category="スーパー",
                location_hint="蒲田駅東口・蒲田5丁目（京急蒲田寄り）",
                lat=35.5606,
                lng=139.7201,
                aliases=["マルエツ蒲田店", "東口のマルエツ", "蒲田5丁目のマルエツ"],
                importance_level="LEVEL_1",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-07B",
                name="マルエツ かまた店",
                brand_group="マルエツ",
                category="スーパー",
                location_hint="蒲田駅西口・西蒲田7丁目（サンライズ奥）",
                lat=35.5633,
                lng=139.7124,
                aliases=["マルエツかまた店", "マルエツ西蒲田店", "西口のマルエツ", "サンライズのマルエツ"],
                importance_level="LEVEL_1",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-07C",
                name="マルエツ 新糀谷店",
                brand_group="マルエツ",
                category="スーパー",
                location_hint="東蒲田・萩中寄り",
                lat=35.5574,
                lng=139.7365,
                aliases=["マルエツ新糀谷店", "新糀谷のマルエツ"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-08",
                name="西友 蒲田中央店",
                brand_group="西友",
                category="スーパー",
                location_hint="蒲田駅東口・蒲田5丁目",
                lat=35.5618,
                lng=139.7185,
                aliases=["せいゆう", "西友", "SEIYU", "西友蒲田"],
                importance_level="LEVEL_1",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-09A",
                name="オーケー 梅屋敷店",
                brand_group="オーケー",
                category="スーパー",
                location_hint="梅屋敷駅近く・大森西6丁目",
                lat=35.5708,
                lng=139.7279,
                aliases=["オーケー梅屋敷店", "オーケー梅屋敷", "梅屋敷のオーケー"],
                importance_level="LEVEL_1",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-09B",
                name="オーケー サガン店",
                brand_group="オーケー",
                category="スーパー",
                location_hint="京急蒲田あすと内・蒲田4丁目",
                lat=35.5605,
                lng=139.7222,
                aliases=["オーケーサガン店", "オーケーサガン", "あすとのオーケー", "京急蒲田のオーケー"],
                importance_level="LEVEL_1",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-09C",
                name="オーケー 仲六郷店",
                brand_group="オーケー",
                category="スーパー",
                location_hint="雑色・仲六郷2丁目",
                lat=35.5495,
                lng=139.7153,
                aliases=["オーケー仲六郷店", "オーケー仲六郷", "仲六郷のオーケー"],
                importance_level="LEVEL_1",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-12A",
                name="まいばすけっと 西蒲田7丁目店",
                brand_group="まいばすけっと",
                category="スーパー",
                location_hint="蒲田駅西口・工学院通り側",
                lat=35.5642,
                lng=139.7145,
                aliases=["まいばすけっと西蒲田7丁目", "西口のまいばす"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-12B",
                name="まいばすけっと 蒲田5丁目店",
                brand_group="まいばすけっと",
                category="スーパー",
                location_hint="蒲田駅東口・区役所通り側",
                lat=35.5596,
                lng=139.7198,
                aliases=["まいばすけっと蒲田5丁目", "東口のまいばす"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-12C",
                name="まいばすけっと 京急蒲田駅前店",
                brand_group="まいばすけっと",
                category="スーパー",
                location_hint="京急蒲田駅周辺・南蒲田1丁目",
                lat=35.5599,
                lng=139.7248,
                aliases=["まいばすけっと京急蒲田", "京急蒲田のまいばす"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-10",
                name="大田区立蒲田小学校・南蒲小学校・御園中学校周辺",
                category="教育・学校",
                location_hint="蒲田1〜5丁目・西蒲田・新蒲田学区",
                lat=35.5591,
                lng=139.7226,
                aliases=["蒲田小学校", "蒲田小", "南蒲小学校", "新宿小学校", "相生小学校", "蒲田中学校", "御園中学校"],
                importance_level="LEVEL_1",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-11",
                name="東邦大学医療センター大森病院・牧田総合病院",
                category="医療・病院",
                location_hint="大森西6丁目・西蒲田8丁目",
                lat=35.5601,
                lng=139.7155,
                aliases=["東邦医大", "東邦大学病院", "牧田総合病院"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-13",
                name="ベニースーパー 西蒲田店",
                brand_group="ベニースーパー",
                category="スーパー",
                location_hint="西蒲田7丁目・蓮沼駅寄り",
                lat=35.5653,
                lng=139.7098,
                aliases=["ベニースーパー", "ベニー"],
                importance_level="LEVEL_1",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-14A",
                name="マツモトキヨシ 蒲田駅西口店",
                brand_group="マツモトキヨシ",
                category="ドラッグストア",
                location_hint="サンライズ蒲田入口・西蒲田7丁目",
                lat=35.5629,
                lng=139.7148,
                aliases=["西口のマツキヨ", "サンライズのマツキヨ"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-14B",
                name="マツモトキヨシ 京急蒲田あすと店",
                brand_group="マツモトキヨシ",
                category="ドラッグストア",
                location_hint="京急蒲田商店街あすと内・蒲田4丁目",
                lat=35.5607,
                lng=139.7231,
                aliases=["あすとのマツキヨ", "京急蒲田のマツキヨ"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-15",
                name="ココカラファイン 蒲田西口店（旧セイジョー）",
                brand_group="ココカラファイン",
                category="ドラッグストア",
                location_hint="サンライズ蒲田内・西蒲田7丁目",
                lat=35.5631,
                lng=139.7135,
                aliases=["セイジョー", "ココカラファイン蒲田"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-16A",
                name="大田区立蒲田駅前図書館",
                brand_group="図書館",
                category="公共施設・図書館",
                location_hint="JR蒲田駅東口・蒲田5丁目",
                lat=35.5609,
                lng=139.7189,
                aliases=["蒲田駅前図書館", "駅前の図書館"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-16B",
                name="大田区立蒲田図書館",
                brand_group="図書館",
                category="公共施設・図書館",
                location_hint="東蒲田1丁目・京急蒲田北側",
                lat=35.5651,
                lng=139.7262,
                aliases=["蒲田図書館", "東蒲田の図書館"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-16C",
                name="大田区役所 本庁舎・カムカム新蒲田",
                category="公共施設・児童館",
                location_hint="蒲田5丁目（JR東口駅前）・新蒲田1丁目",
                lat=35.5613,
                lng=139.7161,
                aliases=["大田区役所", "カムカム新蒲田", "新蒲田児童館"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-17A",
                name="JR蒲田駅東口地下自転車駐車場（東口駅前駐輪場）",
                brand_group="駅前駐輪場",
                category="駐輪場",
                location_hint="JR蒲田駅東口駅前・蒲田5丁目",
                lat=35.5621,
                lng=139.7171,
                aliases=["東口地下駐輪場", "東口駅前駐輪場"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-17B",
                name="JR蒲田駅西口自転車駐車場（すずらん通り・ユザワヤ横側）",
                brand_group="駅前駐輪場",
                category="駐輪場",
                location_hint="JR蒲田駅西口・西蒲田7〜8丁目",
                lat=35.5616,
                lng=139.7146,
                aliases=["西口駐輪場", "ユザワヤ横の駐輪場"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-17C",
                name="京急蒲田駅周辺駐輪場（あすと・高架下駐輪場）",
                brand_group="駅前駐輪場",
                category="駐輪場",
                location_hint="京急蒲田駅周辺・蒲田4丁目",
                lat=35.5604,
                lng=139.7242,
                aliases=["京急蒲田駐輪場", "高架下駐輪場"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-18A",
                name="煮干しつけ麺 宮元・ラーメン潤 蒲田店",
                category="飲食店・ラーメン",
                location_hint="西蒲田7丁目（西口）／蒲田5丁目（東口）",
                lat=35.5605,
                lng=139.7136,
                aliases=["宮元", "ラーメン潤", "西口の有名ラーメン店"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-18B",
                name="歓迎（ホアンヨン）・你好（ニーハオ）・とんかつ檍（あおき）",
                category="飲食店・名店",
                location_hint="蒲田駅東口・西口・あすと周辺",
                lat=35.5612,
                lng=139.7192,
                aliases=["歓迎", "你好", "金春", "とんかつ檍", "丸一"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-19A",
                name="東急ストア 蒲田店",
                brand_group="東急ストア",
                category="スーパー",
                location_hint="蒲田駅直結1階・西蒲田7丁目",
                lat=35.5621,
                lng=139.7155,
                aliases=["東急ストア蒲田店", "1階の東急ストア"],
                importance_level="LEVEL_1",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-19A2",
                name="東急ストア プラザ蒲田店",
                brand_group="東急ストア",
                category="スーパー",
                location_hint="東急プラザ蒲田 地下1階・西蒲田7丁目",
                lat=35.5618,
                lng=139.7151,
                aliases=["東急ストアプラザ蒲田店", "東急プラザ地下の東急ストア", "プラザ蒲田店"],
                importance_level="LEVEL_1",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-19B",
                name="ドン・キホーテ 蒲田駅前店",
                brand_group="ドン・キホーテ",
                category="ディスカウント・日用品",
                location_hint="蒲田駅西口駅前・西蒲田7丁目",
                lat=35.5628,
                lng=139.7149,
                aliases=["ドンキ蒲田", "西口のドンキ"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-20A",
                name="本蒲田児童公園",
                category="公園・子育て",
                location_hint="蒲田3丁目・京急蒲田北側住宅街",
                lat=35.5641,
                lng=139.7232,
                aliases=["本蒲田公園"],
                importance_level="LEVEL_1",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-20B",
                name="鶴渡公園（つるわたしこうえん）",
                category="公園・子育て",
                location_hint="大森西5丁目・梅屋敷駅西側",
                lat=35.5718,
                lng=139.7224,
                aliases=["鶴渡公園"],
                importance_level="LEVEL_1",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-20C",
                name="稗田神社（ひえだじんじゃ）",
                category="寺社・歴史文化",
                location_hint="蒲田3丁目・梅屋敷と京急蒲田の間",
                lat=35.5649,
                lng=139.7239,
                aliases=["稗田神社"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-21",
                name="ささだ小児科クリニック",
                category="医療・小児科",
                location_hint="西蒲田7丁目・蒲田駅西口",
                lat=35.5639,
                lng=139.7131,
                aliases=["ささだ小児科"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-22A",
                name="コメダ珈琲店 JR蒲田駅東口店",
                brand_group="コメダ珈琲店",
                category="カフェ・喫茶店",
                location_hint="蒲田駅東口駅前・蒲田5丁目",
                lat=35.5622,
                lng=139.7176,
                aliases=["東口のコメダ"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-22B",
                name="コメダ珈琲店 蒲田西口店",
                brand_group="コメダ珈琲店",
                category="カフェ・喫茶店",
                location_hint="蒲田駅西口・サンライズ入口近く",
                lat=35.5629,
                lng=139.7146,
                aliases=["西口のコメダ"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-23A",
                name="サイゼリヤ JR蒲田駅西口店",
                brand_group="サイゼリヤ",
                category="ファミレス・外食",
                location_hint="蒲田駅西口駅前・西蒲田7丁目",
                lat=35.5627,
                lng=139.7150,
                aliases=["西口のサイゼリヤ", "西口サイゼ"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-23B",
                name="サイゼリヤ 蒲田東口店",
                brand_group="サイゼリヤ",
                category="ファミレス・外食",
                location_hint="蒲田駅東口・蒲田5丁目",
                lat=35.5617,
                lng=139.7181,
                aliases=["東口のサイゼリヤ", "東口サイゼ"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-24A",
                name="喫茶 琵琶湖",
                category="カフェ・純喫茶",
                location_hint="梅屋敷ぷらもーる商店街内・蒲田2丁目",
                lat=35.5695,
                lng=139.7268,
                aliases=["琵琶湖", "びわこ", "喫茶琵琶湖"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-24B",
                name="喫茶チェリー",
                category="カフェ・純喫茶",
                location_hint="蒲田駅東口・蒲田5丁目",
                lat=35.5619,
                lng=139.7186,
                aliases=["チェリー"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-25A",
                name="ゆ〜シティー蒲田",
                category="温浴・黒湯銭湯",
                location_hint="蒲田1丁目（東口北側）",
                lat=35.5655,
                lng=139.7195,
                aliases=["ゆ〜シティー", "ゆーシティー蒲田"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-25B",
                name="改正湯",
                category="温浴・黒湯銭湯",
                location_hint="西蒲田5丁目（西口側）",
                lat=35.5668,
                lng=139.7112,
                aliases=["西蒲田の黒湯銭湯"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-26",
                name="ティップネス 蒲田",
                category="スポーツ・習い事",
                location_hint="蒲田駅東口・蒲田5丁目",
                lat=35.5631,
                lng=139.7180,
                aliases=["ティップネス蒲田", "ティップネス"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-27A",
                name="タリーズコーヒー グランデュオ蒲田店",
                brand_group="タリーズコーヒー",
                category="カフェ・喫茶店",
                location_hint="グランデュオ蒲田 西館・JR蒲田駅直結",
                lat=35.5624,
                lng=139.7158,
                aliases=["グランデュオのタリーズ", "駅ビルのタリーズ"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-27B",
                name="タリーズコーヒー 東急プラザ蒲田店",
                brand_group="タリーズコーヒー",
                category="カフェ・喫茶店",
                location_hint="東急プラザ蒲田 2階・4階（蒲田駅西口直結）",
                lat=35.5619,
                lng=139.7152,
                aliases=["東急プラザのタリーズ"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-28",
                name="成城石井 グランデュオ蒲田店",
                brand_group="成城石井",
                category="スーパー",
                location_hint="グランデュオ蒲田 西館地下1階",
                lat=35.5624,
                lng=139.7156,
                aliases=["成城石井", "グランデュオの成城石井"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-29A",
                name="マクドナルド JR蒲田駅東口店",
                brand_group="マクドナルド",
                category="ファストフード・外食",
                location_hint="蒲田駅東口駅前・蒲田5丁目",
                lat=35.5621,
                lng=139.7175,
                aliases=["東口のマクドナルド", "東口のマック", "東口のマクド"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-29B",
                name="マクドナルド 蒲田西口店",
                brand_group="マクドナルド",
                category="ファストフード・外食",
                location_hint="蒲田駅西口・サンライズ蒲田入口近く",
                lat=35.5629,
                lng=139.7145,
                aliases=["西口のマクドナルド", "西口のマック", "西口のマクド"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-29C",
                name="マクドナルド 京急蒲田あすと店",
                brand_group="マクドナルド",
                category="ファストフード・外食",
                location_hint="京急蒲田商店街あすと内・蒲田4丁目",
                lat=35.5607,
                lng=139.7232,
                aliases=["京急蒲田のマクドナルド", "あすとのマック", "あすとのマクド"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-30",
                name="梅屋敷さわもとクリニック",
                category="医療・クリニック",
                location_hint="梅屋敷・大森西6丁目（東邦医大通り周辺）",
                lat=35.5698,
                lng=139.7255,
                aliases=["さわもとクリニック", "澤本クリニック"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-31",
                name="蒲田リハビリテーション病院",
                category="医療・病院",
                location_hint="大森西・新田橋近く",
                lat=35.5712,
                lng=139.7208,
                aliases=["蒲田リハ病院", "リハビリテーション病院"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-32A",
                name="歓迎（ホアンヨン）本店",
                brand_group="歓迎（ホアンヨン）",
                category="飲食店・中華・餃子",
                location_hint="蒲田5丁目・JR蒲田駅東口（あやめ橋・区役所前近く）",
                lat=35.5612,
                lng=139.7192,
                aliases=["歓迎本店", "ホアンヨン本店", "東口の歓迎", "東口のホアンヨン"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-32B",
                name="歓迎（ホアンヨン）西口店",
                brand_group="歓迎（ホアンヨン）",
                category="飲食店・中華・餃子",
                location_hint="西蒲田7丁目・JR蒲田駅西口（サンライズ周辺）",
                lat=35.5626,
                lng=139.7141,
                aliases=["歓迎西口店", "西口の歓迎", "西口のホアンヨン"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-33A",
                name="御園公園・御園神社周辺",
                category="公園・寺社",
                location_hint="西蒲田7〜8丁目（蓮沼・御園中学校近く）",
                lat=35.5621,
                lng=139.7099,
                aliases=["御園公園", "みその公園", "御園神社"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-33B",
                name="仲六郷・雑色駅周辺の公園（仲六郷公園・西六郷公園等）",
                category="公園・子育て",
                location_hint="仲六郷・京急雑色駅周辺",
                lat=35.5498,
                lng=139.7142,
                aliases=["雑色公園", "仲六郷公園"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-34",
                name="コジマ×ビックカメラ 蒲田店",
                category="家電・日用品",
                location_hint="西蒲田8丁目・環八通り沿い",
                lat=35.5582,
                lng=139.7138,
                aliases=["コジマ蒲田店", "ビックカメラコジマ蒲田"],
                importance_level="LEVEL_2",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-KAMATA-35",
                name="名代 富士そば 蒲田店",
                brand_group="富士そば",
                category="そば・外食",
                location_hint="JR蒲田駅西口・東口駅前",
                lat=35.5625,
                lng=139.7151,
                aliases=["富士そば", "名代富士そば"],
                importance_level="LEVEL_2",
            ),
        ],
    ),
    interview_policy=InterviewPolicy(
        standard_target_turns=36,
        bonus_additional_turns=6,
        hard_max_turns=64,
        max_followups_per_topic=2,
        base_reward_yen=500,
        bonus_stage_enabled=False,
        bonus_reward_yen=0,
        min_substantive_turns_for_base=15,
        min_substantive_chars_total=120,
        followup_interview_enabled=True,
        followup_interview_incentive_yen=5000,
        prompt_version_label="蒲田v0.5（小刻み1要素対話・切り口バリエーション強化・対象外早期終了）",
        property_type_code="FAMILY_RESIDENCE",
        property_location_context=(
            "・立地条件：JR蒲田駅・京急蒲田駅・梅屋敷駅の生活圏が重なる平坦な住宅・商業混在エリア（第一京浜・環八・踏切・商店街動線あり）。\n"
            "・検証したい生活仮説：①子育て・教育環境（学校の雰囲気・取り組み・通学見守り箇所・避ける道・習い事）、②普段の買い物と商店街・お惣菜等の使い分け、③公園・緑道（季節の魅力）と地元のお気に入り飲食店、④自転車・徒歩の通りやすさ・危険交差点・駅前駐輪場・昼夜ギャップ、⑤暮らしやすい点と『ここは不便・心配』な点。"
        ),
        prompt_layer3_project_custom=(
            "【対象エリア地理・学区メモ：蒲田・梅屋敷パイロット調査】\n"
            "・JR蒲田駅（西口・東口）、京急蒲田駅（あすと側）、梅屋敷駅（ぷらもーる側）の生活圏の重なりと境目を意識する。\n"
            "・第一京浜や環八、踏切、東邦医大通り、商店街脇道など、時間帯や同行者によって歩きやすさ・安心感が変わる地点は必要に応じて地図ピン機能も活用する。\n"
            "・子育て世帯では対象学区（蒲田小学校・蒲田中学校）および周辺校・保育園・公園・放課後の実態を中立に確認する。"
        ),
    ),
)

DEFAULT_SHIMOKITA_CAMPAIGN = CampaignCreateRequest(
    campaign_id="CAMP-SHIMOKITA-SPOT-V1",
    project_id="PROJ-SHIMOKITA-01",
    area_id="AREA-SHIMOKITAZAWA",
    area_name="下北沢・代沢エリア",
    title="下北沢・代沢エリア 暮らしのスポット評価インタビュー",
    description="普段使い分けている複数のお買い物施設や緑道、学校・公園・外食・治安、地域の課題やニーズをお聞かせください。",
    public_slug="shimokita-spot-v1",
    area_brief=AreaBrief(
        area_summary="小田急線・京王井の頭線 下北沢駅周辺の線路跡再開発街区と緑道・住宅街",
        center_lat=35.6616,
        center_lng=139.6682,
        default_zoom=16,
        stations=["下北沢駅（東口・中央口）", "下北沢駅（南西口）", "世田谷代田駅", "東北沢駅", "池ノ上駅"],
        zones=["北沢2丁目（駅周辺）", "代沢・北沢川緑道側", "代田・BONUS TRACK側", "北沢3〜5丁目（東北沢側）", "その他"],
        target_school_districts=["下北沢小学校・北沢中学校区", "代沢小学校・富士中学校区"],
        nearby_school_districts=["池之上小学校区", "東大原小学校区", "その他の近隣学区・学区名は不明"],
        elementary_school_options=[
            "下北沢小学校",
            "代沢小学校",
            "池之上小学校",
            "東大原小学校",
            "私立の小学校",
            "その他",
        ],
        junior_high_school_options=[
            "北沢中学校",
            "富士中学校",
            "私立の中学校",
            "その他",
        ],
        known_places=[
            AreaPlaceBriefItem(
                place_id="PLACE-SHIMOKITA-01",
                name="下北沢駅・ミカン下北",
                category="交通・商業",
                location_hint="下北沢駅東口・北沢2丁目",
                lat=35.6616,
                lng=139.6682,
                aliases=["ミカン", "ミカン下北", "下北沢駅"],
                importance_level="LEVEL_1",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-SHIMOKITA-01B",
                name="オオゼキ 下北沢店",
                brand_group="オオゼキ",
                category="スーパー",
                location_hint="下北沢駅東口駅前・北沢2丁目",
                lat=35.6613,
                lng=139.6675,
                aliases=["オオゼキ下北沢", "下北のオオゼキ"],
                importance_level="LEVEL_1",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-SHIMOKITA-01C",
                name="ピーコックストア 下北澤店",
                brand_group="ピーコック",
                category="スーパー",
                location_hint="下北沢駅北側・北沢2丁目",
                lat=35.6625,
                lng=139.6679,
                aliases=["ピーコック下北沢", "ピーコック"],
                importance_level="LEVEL_1",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-SHIMOKITA-02",
                name="BONUS TRACK・下北線路街",
                category="商業・遊歩道",
                location_hint="世田谷代田寄り・代田2丁目",
                lat=35.6584,
                lng=139.6637,
                aliases=["ボーナストラック", "線路街", "遊歩道", "reload"],
                importance_level="LEVEL_1",
            ),
            AreaPlaceBriefItem(
                place_id="PLACE-SHIMOKITA-03",
                name="北沢川緑道・羽根木公園周辺",
                category="自然・公園",
                location_hint="代沢・代田エリア",
                lat=35.6569,
                lng=139.6585,
                aliases=["緑道", "北沢川緑道", "桜並木", "羽根木公園"],
                importance_level="LEVEL_1",
            ),
        ],
    ),
    interview_policy=InterviewPolicy(
        standard_target_turns=36,
        bonus_additional_turns=6,
        hard_max_turns=64,
        max_followups_per_topic=2,
        base_reward_yen=500,
        bonus_stage_enabled=False,
        bonus_reward_yen=0,
        min_substantive_turns_for_base=15,
        min_substantive_chars_total=120,
        followup_interview_enabled=True,
        followup_interview_incentive_yen=5000,
        prompt_version_label="下北沢v0.4（🎤音声対話テンポ重視・500円完結・重点テーマ優先）",
        property_type_code="FAMILY_RESIDENCE",
        property_location_context=(
            "・立地条件：下北沢駅徒歩圏と代沢・世田谷代田の閑静な住宅街・緑道エリアの境界立地（狭隘道路・坂道あり）。\n"
            "・検証したい生活仮説：駅周辺の商業混雑と住宅街の静けさのギャップ、自転車・徒歩の走りやすさと狭隘路の安全性、駅前駐輪場、防災（木密・道幅）・防犯意識、休日の過ごし方とおすすめ飲食店。"
        ),
        prompt_layer3_project_custom=(
            "【対象エリア地理・学区メモ：下北沢・代沢エリア】\n"
            "・下北沢駅周辺の商業街区（オオゼキ・ピーコック・ミカン下北等）と、代沢・世田谷代田・東北沢側の住宅街・緑道エリアの使い分けを意識する。\n"
            "・狭隘道路や自転車・歩行者交錯箇所、夜間人通りの少ない路地などは必要に応じて地図ピン機能も案内して特定する。\n"
            "・対象学区（下北沢小・代沢小・北沢中・富士中）や北沢川緑道・羽根木公園での実態を中立に確認する。"
        ),
    ),
)


class InterviewRepository:
    """SQLite WAL (即時ローカル稼働) & PostgreSQL (本番Supabase/Neon) 対応リポジトリ.

    重要不変条件:
    1. `interview_turns` は `(session_id, client_turn_id)` の一意制約で二重保存を100%阻止する。
    2. 謝礼連絡先PIIは業務テーブルへ一切保存せず、隔離Vaultへ片方向書込のみ行う。
    """

    def __init__(self, sqlite_path: Optional[str] = None, backend_mode: Optional[str] = None) -> None:
        self.backend_mode = (backend_mode or settings.INTERVIEW_DB_BACKEND or "sqlite").lower()
        raw_path = sqlite_path or settings.INTERVIEW_SQLITE_PATH
        self._lock = threading.RLock()
        self._pg_pool: "queue.LifoQueue[Tuple[Any, float]]" = queue.LifoQueue(maxsize=6)
        self._campaign_cache: Dict[str, Tuple[CampaignRecord, float]] = {}

        if self.backend_mode == "postgres":
            if not settings.DATABASE_URL:
                raise RuntimeError("INTERVIEW_DB_BACKEND=postgres には DATABASE_URL が必要です。")
            self._sqlite_path: Optional[Path] = None
            self._vault_sqlite_path: Optional[Path] = None
        else:
            if raw_path == ":memory:":
                # 共有インメモリURIを使って同一インスタンス内で分離検証可能にする
                uid = uuid.uuid4().hex[:8]
                self._sqlite_uri = f"file:interview_main_{uid}?mode=memory&cache=shared"
                self._vault_uri = f"file:interview_vault_{uid}?mode=memory&cache=shared"
                self._keepalive_main = sqlite3.connect(self._sqlite_uri, uri=True, check_same_thread=False)
                self._keepalive_vault = sqlite3.connect(self._vault_uri, uri=True, check_same_thread=False)
                self._sqlite_path = None
                self._vault_sqlite_path = None
            else:
                p_obj = Path(raw_path).expanduser()
                if not p_obj.is_absolute():
                    # カレントディレクトリに依存せず常に areavoice-interview-v2/backend 配下へ解決する
                    backend_root = Path(__file__).resolve().parents[2]
                    resolved = (backend_root / p_obj).resolve()
                else:
                    resolved = p_obj.resolve()
                resolved.parent.mkdir(parents=True, exist_ok=True)
                self._sqlite_path = resolved
                self._vault_sqlite_path = resolved.parent / f"{resolved.stem}_reward_vault_isolated.sqlite3"
                self._sqlite_uri = ""
                self._vault_uri = ""
            self._init_sqlite_schemas()
            self.ensure_default_campaigns()
            self.ensure_default_prompt_templates()

    def _connect_sqlite(self) -> sqlite3.Connection:
        if self._sqlite_path is not None:
            conn = sqlite3.connect(str(self._sqlite_path), timeout=15.0, check_same_thread=False)
            conn.execute("PRAGMA journal_mode=WAL;")
        else:
            conn = sqlite3.connect(self._sqlite_uri, uri=True, timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _connect_vault_sqlite(self) -> sqlite3.Connection:
        if self._vault_sqlite_path is not None:
            conn = sqlite3.connect(str(self._vault_sqlite_path), timeout=15.0, check_same_thread=False)
            conn.execute("PRAGMA journal_mode=WAL;")
        else:
            conn = sqlite3.connect(self._vault_uri, uri=True, timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    @contextlib.contextmanager
    def _connect_postgres(self) -> Iterator[Any]:
        """PostgreSQL (Neon) への TLS 接続をプール再利用し、1操作ごとの海外往復ハンドシェイク遅延を解消する."""
        import psycopg
        from psycopg.rows import dict_row

        conn: Any = None
        now = time.monotonic()
        while True:
            try:
                cand, last_ts = self._pg_pool.get_nowait()
            except queue.Empty:
                break
            if getattr(cand, "closed", True) or getattr(cand, "broken", True):
                try:
                    cand.close()
                except Exception:
                    pass
                continue
            if now - last_ts > 20.0:
                try:
                    cand.execute("SELECT 1")
                    cand.rollback()
                except Exception:
                    try:
                        cand.close()
                    except Exception:
                        pass
                    continue
            conn = cand
            break

        if conn is None:
            conn = psycopg.connect(settings.DATABASE_URL, row_factory=dict_row)

        try:
            yield conn
            if not getattr(conn, "closed", True) and not getattr(conn, "broken", True):
                conn.commit()
                try:
                    self._pg_pool.put_nowait((conn, time.monotonic()))
                except queue.Full:
                    conn.close()
        except Exception:
            try:
                if not getattr(conn, "closed", True) and not getattr(conn, "broken", True):
                    conn.rollback()
                    try:
                        self._pg_pool.put_nowait((conn, time.monotonic()))
                    except queue.Full:
                        conn.close()
                else:
                    conn.close()
            except Exception:
                try:
                    conn.close()
                except Exception:
                    pass
            raise

    def _init_sqlite_schemas(self) -> None:
        with self._lock:
            with self._connect_sqlite() as conn:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS interview_campaigns (
                        campaign_id TEXT PRIMARY KEY,
                        tenant_id TEXT NOT NULL,
                        project_id TEXT NOT NULL,
                        area_id TEXT NOT NULL,
                        area_name TEXT NOT NULL,
                        title TEXT NOT NULL,
                        description TEXT NOT NULL DEFAULT '',
                        public_slug TEXT NOT NULL UNIQUE,
                        status TEXT NOT NULL DEFAULT 'OPEN',
                        area_brief_json TEXT NOT NULL DEFAULT '{}',
                        interview_policy_json TEXT NOT NULL DEFAULT '{}',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS prompt_templates (
                        template_id TEXT PRIMARY KEY,
                        template_name TEXT NOT NULL,
                        property_type_code TEXT NOT NULL DEFAULT 'FAMILY_RESIDENCE',
                        prompt_layer1_base TEXT NOT NULL,
                        prompt_layer2_type TEXT NOT NULL,
                        prompt_layer3_project_custom TEXT NOT NULL DEFAULT '',
                        is_builtin INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS interview_sessions (
                        session_id TEXT PRIMARY KEY,
                        campaign_id TEXT NOT NULL REFERENCES interview_campaigns(campaign_id),
                        tenant_id TEXT NOT NULL,
                        project_id TEXT NOT NULL,
                        anonymous_respondent_id TEXT NOT NULL UNIQUE,
                        resume_token_hash TEXT NOT NULL UNIQUE,
                        is_employee_simulation INTEGER NOT NULL DEFAULT 0,
                        persona_code TEXT,
                        state TEXT NOT NULL,
                        turn_state TEXT NOT NULL,
                        consent_version TEXT,
                        consented_at TEXT,
                        current_turn_seq INTEGER NOT NULL DEFAULT 0,
                        respondent_turn_count INTEGER NOT NULL DEFAULT 0,
                        active_topic_code TEXT NOT NULL,
                        topic_followup_count INTEGER NOT NULL DEFAULT 0,
                        bonus_accepted INTEGER NOT NULL DEFAULT 0,
                        working_memory_json TEXT NOT NULL DEFAULT '{}',
                        reward_summary_json TEXT NOT NULL DEFAULT '{}',
                        last_error_code TEXT,
                        last_error_diagnostic_json TEXT,
                        started_at TEXT NOT NULL,
                        completed_at TEXT,
                        last_active_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS respondent_profiles (
                        session_id TEXT PRIMARY KEY REFERENCES interview_sessions(session_id) ON DELETE CASCADE,
                        age_band TEXT NOT NULL DEFAULT 'UNKNOWN',
                        gender TEXT NOT NULL DEFAULT 'UNKNOWN',
                        residence_zone TEXT NOT NULL DEFAULT '',
                        residence_years_band TEXT NOT NULL DEFAULT 'UNKNOWN',
                        relation_to_area TEXT NOT NULL DEFAULT 'CURRENT_RESIDENT',
                        housing_type TEXT NOT NULL DEFAULT 'UNKNOWN',
                        household_type TEXT NOT NULL DEFAULT 'UNKNOWN',
                        children_count INTEGER,
                        child_school_stages_json TEXT NOT NULL DEFAULT '[]',
                        elementary_children_count INTEGER NOT NULL DEFAULT 0,
                        elementary_schools_json TEXT NOT NULL DEFAULT '[]',
                        junior_high_children_count INTEGER NOT NULL DEFAULT 0,
                        junior_high_schools_json TEXT NOT NULL DEFAULT '[]',
                        school_district TEXT NOT NULL DEFAULT '',
                        work_style TEXT NOT NULL DEFAULT 'UNKNOWN',
                        mobility_modes_json TEXT NOT NULL DEFAULT '[]',
                        active_time_bands_json TEXT NOT NULL DEFAULT '[]',
                        has_pets BOOLEAN,
                        recruitment_channel TEXT NOT NULL DEFAULT 'DIRECT',
                        updated_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS interview_turns (
                        turn_id TEXT PRIMARY KEY,
                        session_id TEXT NOT NULL REFERENCES interview_sessions(session_id) ON DELETE CASCADE,
                        turn_seq INTEGER NOT NULL,
                        role TEXT NOT NULL,
                        client_turn_id TEXT NOT NULL,
                        topic_code TEXT NOT NULL,
                        slot_focus TEXT,
                        input_modality TEXT NOT NULL DEFAULT 'TEXT',
                        raw_text TEXT NOT NULL,
                        scrubbed_text TEXT NOT NULL,
                        pii_masked INTEGER NOT NULL DEFAULT 0,
                        prompt_injection_flags_json TEXT NOT NULL DEFAULT '[]',
                        map_pin_json TEXT NOT NULL DEFAULT '{}',
                        planner_decision_json TEXT NOT NULL DEFAULT '{}',
                        llm_telemetry_json TEXT NOT NULL DEFAULT '{}',
                        created_at TEXT NOT NULL,
                        UNIQUE (session_id, client_turn_id),
                        UNIQUE (session_id, turn_seq)
                    );

                    CREATE TABLE IF NOT EXISTS extracted_episodes (
                        episode_id TEXT PRIMARY KEY,
                        session_id TEXT NOT NULL REFERENCES interview_sessions(session_id) ON DELETE CASCADE,
                        episode_index INTEGER NOT NULL,
                        topic_code TEXT NOT NULL,
                        source_turn_ids_json TEXT NOT NULL DEFAULT '[]',
                        self_contained_voice_text TEXT NOT NULL,
                        raw_quotes_json TEXT NOT NULL DEFAULT '[]',
                        candidate_place_id TEXT,
                        candidate_place_name TEXT,
                        place_confidence TEXT NOT NULL DEFAULT 'UNKNOWN',
                        place_vernacular_text TEXT NOT NULL DEFAULT '',
                        experience_type TEXT NOT NULL DEFAULT 'DIRECT_EXPERIENCE',
                        fact_voice_type TEXT NOT NULL DEFAULT 'VOICE',
                        sentiment TEXT NOT NULL DEFAULT 'NEUTRAL',
                        emotions_json TEXT NOT NULL DEFAULT '[]',
                        conditions_json TEXT NOT NULL DEFAULT '{}',
                        behaviors_json TEXT NOT NULL DEFAULT '[]',
                        needs_json TEXT NOT NULL DEFAULT '[]',
                        variation_signals_json TEXT NOT NULL DEFAULT '[]',
                        extractor_telemetry_json TEXT NOT NULL DEFAULT '{}',
                        created_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS turn_evaluation_flags (
                        flag_id TEXT PRIMARY KEY,
                        session_id TEXT NOT NULL REFERENCES interview_sessions(session_id) ON DELETE CASCADE,
                        turn_id TEXT NOT NULL REFERENCES interview_turns(turn_id) ON DELETE CASCADE,
                        reviewer_name TEXT NOT NULL,
                        issue_tags_json TEXT NOT NULL DEFAULT '[]',
                        severity TEXT NOT NULL DEFAULT 'MINOR',
                        comment_text TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS intake_outbox (
                        outbox_id TEXT PRIMARY KEY,
                        session_id TEXT NOT NULL UNIQUE REFERENCES interview_sessions(session_id) ON DELETE CASCADE,
                        idempotency_key TEXT NOT NULL UNIQUE,
                        target_endpoint TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        sync_status TEXT NOT NULL DEFAULT 'PENDING',
                        attempt_count INTEGER NOT NULL DEFAULT 0,
                        remote_session_id TEXT,
                        last_http_status INTEGER,
                        last_error_code TEXT,
                        next_retry_at TEXT NOT NULL,
                        synced_at TEXT,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS sheet_exports (
                        session_id TEXT PRIMARY KEY REFERENCES interview_sessions(session_id) ON DELETE CASCADE,
                        exported_status TEXT NOT NULL DEFAULT 'NONE',
                        exported_turn_count INTEGER NOT NULL DEFAULT 0,
                        attempt_count INTEGER NOT NULL DEFAULT 0,
                        last_error_code TEXT,
                        exported_at TEXT,
                        updated_at TEXT NOT NULL
                    );
                    """
                )

                existing_cols = {
                    str(r["name"])
                    for r in conn.execute("PRAGMA table_info(respondent_profiles)").fetchall()
                }
                if "school_district" not in existing_cols:
                    conn.execute(
                        "ALTER TABLE respondent_profiles ADD COLUMN school_district TEXT NOT NULL DEFAULT ''"
                    )
                if "housing_type" not in existing_cols:
                    conn.execute(
                        "ALTER TABLE respondent_profiles ADD COLUMN housing_type TEXT NOT NULL DEFAULT 'UNKNOWN'"
                    )
                if "work_style" not in existing_cols:
                    conn.execute(
                        "ALTER TABLE respondent_profiles ADD COLUMN work_style TEXT NOT NULL DEFAULT 'UNKNOWN'"
                    )
                if "gender" not in existing_cols:
                    conn.execute(
                        "ALTER TABLE respondent_profiles ADD COLUMN gender TEXT NOT NULL DEFAULT 'UNKNOWN'"
                    )
                if "elementary_children_count" not in existing_cols:
                    conn.execute(
                        "ALTER TABLE respondent_profiles ADD COLUMN elementary_children_count INTEGER NOT NULL DEFAULT 0"
                    )
                if "elementary_schools_json" not in existing_cols:
                    conn.execute(
                        "ALTER TABLE respondent_profiles ADD COLUMN elementary_schools_json TEXT NOT NULL DEFAULT '[]'"
                    )
                if "junior_high_children_count" not in existing_cols:
                    conn.execute(
                        "ALTER TABLE respondent_profiles ADD COLUMN junior_high_children_count INTEGER NOT NULL DEFAULT 0"
                    )
                if "junior_high_schools_json" not in existing_cols:
                    conn.execute(
                        "ALTER TABLE respondent_profiles ADD COLUMN junior_high_schools_json TEXT NOT NULL DEFAULT '[]'"
                    )
                if "has_pets" not in existing_cols:
                    conn.execute("ALTER TABLE respondent_profiles ADD COLUMN has_pets BOOLEAN")

                turn_cols = {
                    str(r["name"])
                    for r in conn.execute("PRAGMA table_info(interview_turns)").fetchall()
                }
                if "map_pin_json" not in turn_cols:
                    conn.execute(
                        "ALTER TABLE interview_turns ADD COLUMN map_pin_json TEXT NOT NULL DEFAULT '{}'"
                    )

            # 物理的に別ファイル（または別インメモリ空間）へ謝礼Vaultを分離
            with self._connect_vault_sqlite() as vconn:
                vconn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS reward_claims (
                        claim_id TEXT PRIMARY KEY,
                        session_id TEXT NOT NULL UNIQUE,
                        campaign_id TEXT NOT NULL,
                        anonymous_respondent_id TEXT NOT NULL,
                        contact_cipher BLOB NOT NULL,
                        delivery_note_cipher BLOB NOT NULL,
                        reward_tier TEXT NOT NULL,
                        reward_amount_yen INTEGER NOT NULL,
                        payout_status TEXT NOT NULL DEFAULT 'PENDING',
                        created_at TEXT NOT NULL
                    );
                    -- 12/8 謝礼は「1つのメールアドレスにつき1キャンペーン1回」：メールアドレスそのものではなく鍵付きハッシュで重複を判定する
                    CREATE TABLE IF NOT EXISTS reward_email_index (
                        campaign_id TEXT NOT NULL,
                        email_hash TEXT NOT NULL,
                        session_id TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        PRIMARY KEY (campaign_id, email_hash)
                    );
                    """
                )

    def ensure_default_campaigns(self) -> None:
        for req in (DEFAULT_KAMATA_CAMPAIGN, DEFAULT_SHIMOKITA_CAMPAIGN):
            if not req.campaign_id:
                continue
            existing = self.get_campaign(req.campaign_id)
            if existing is None:
                self.upsert_campaign(req)
                continue

            existing_place_ids = {p.place_id for p in existing.area_brief.known_places}
            req_by_id = {p.place_id: p for p in req.area_brief.known_places}
            missing_new_defaults = any(pid not in existing_place_ids for pid in req_by_id)
            has_legacy_merged_bath = (
                "PLACE-KAMATA-24" in existing_place_ids or "PLACE-KAMATA-25" in existing_place_ids
            )
            needs_dict_upgrade = (
                "PLACE-KAMATA-07" in existing_place_ids
                or "PLACE-KAMATA-09" in existing_place_ids
                or all(p.lat is None for p in existing.area_brief.known_places)
            )
            needs_place_incremental_merge = missing_new_defaults or has_legacy_merged_bath
            needs_policy_upgrade = (
                req.campaign_id == "CAMP-KAMATA-V2"
                and not existing.interview_policy.prompt_layer3_project_custom.strip()
            )
            needs_shimokita_label_fix = (
                req.campaign_id == "CAMP-SHIMOKITA-V2"
                and existing.interview_policy.prompt_version_label.startswith("蒲田")
            )
            needs_layer1_upgrade = (
                "【お礼の連発禁止】" not in existing.interview_policy.prompt_layer1_base
                and existing.interview_policy.prompt_layer1_base.startswith(
                    "あなたは地域理解プラットフォーム Area Voice の熟練インタビュアーです。"
                )
            )
            needs_7part_turns_upgrade = existing.interview_policy.hard_max_turns < 62
            needs_school_options_upgrade = (
                bool(req.area_brief.elementary_school_options)
                and not existing.area_brief.elementary_school_options
            ) or (
                bool(req.area_brief.junior_high_school_options)
                and not existing.area_brief.junior_high_school_options
            )
            needs_kamata_target_school_narrowing = (
                req.campaign_id == "CAMP-KAMATA-V2"
                and list(existing.area_brief.target_school_districts)
                != list(req.area_brief.target_school_districts)
            )

            if (
                needs_dict_upgrade
                or needs_place_incremental_merge
                or needs_policy_upgrade
                or needs_shimokita_label_fix
                or needs_layer1_upgrade
                or needs_7part_turns_upgrade
                or needs_school_options_upgrade
                or needs_kamata_target_school_narrowing
            ):
                updated_pol = existing.interview_policy
                pol_updates: Dict[str, Any] = {}
                if needs_policy_upgrade or needs_shimokita_label_fix:
                    pol_updates["prompt_version_label"] = req.interview_policy.prompt_version_label
                    pol_updates["prompt_layer3_project_custom"] = (
                        req.interview_policy.prompt_layer3_project_custom
                    )
                if needs_layer1_upgrade:
                    pol_updates["prompt_layer1_base"] = DEFAULT_PROMPT_LAYER1_BASE
                if needs_7part_turns_upgrade:
                    pol_updates["standard_target_turns"] = max(
                        36, existing.interview_policy.standard_target_turns
                    )
                    pol_updates["hard_max_turns"] = max(64, existing.interview_policy.hard_max_turns)
                if pol_updates:
                    updated_pol = existing.interview_policy.model_copy(update=pol_updates)

                if needs_dict_upgrade:
                    target_brief = req.area_brief
                elif needs_place_incremental_merge:
                    merged_places: List[AreaPlaceBriefItem] = []
                    seen_pids: set[str] = set()
                    for ex_p in existing.area_brief.known_places:
                        if ex_p.place_id in ("PLACE-KAMATA-24", "PLACE-KAMATA-25"):
                            continue
                        if ex_p.place_id == "PLACE-KAMATA-19A" and "PLACE-KAMATA-19A" in req_by_id:
                            merged_places.append(req_by_id["PLACE-KAMATA-19A"])
                        else:
                            merged_places.append(ex_p)
                        seen_pids.add(ex_p.place_id)
                    for def_p in req.area_brief.known_places:
                        if def_p.place_id not in seen_pids:
                            merged_places.append(def_p)
                            seen_pids.add(def_p.place_id)
                    target_brief = existing.area_brief.model_copy(update={"known_places": merged_places})
                else:
                    target_brief = existing.area_brief

                if needs_school_options_upgrade:
                    target_brief = target_brief.model_copy(
                        update={
                            "elementary_school_options": list(req.area_brief.elementary_school_options),
                            "junior_high_school_options": list(req.area_brief.junior_high_school_options),
                        }
                    )
                if needs_kamata_target_school_narrowing:
                    target_brief = target_brief.model_copy(
                        update={
                            "target_school_districts": list(req.area_brief.target_school_districts),
                            "nearby_school_districts": list(req.area_brief.nearby_school_districts),
                        }
                    )

                self.upsert_campaign(
                    CampaignCreateRequest(
                        campaign_id=existing.campaign_id,
                        project_id=existing.project_id,
                        area_id=existing.area_id,
                        area_name=existing.area_name,
                        title=existing.title,
                        description=existing.description,
                        public_slug=existing.public_slug,
                        area_brief=target_brief,
                        interview_policy=updated_pol,
                    )
                )

    def ensure_default_prompt_templates(self) -> None:
        builtins = [
            (
                "PTPL-STD-FAMILY",
                "標準プリセット：ファミリー物件（子育て・学区・買物複数店舗）",
                "FAMILY_RESIDENCE",
                DEFAULT_PROMPT_LAYER1_BASE,
                PROPERTY_TYPE_PROMPT_PRESETS["FAMILY_RESIDENCE"],
                "",
            ),
            (
                "PTPL-STD-COMPACT",
                "標準プリセット：駅近コンパクト・単身DINKS向け",
                "URBAN_COMPACT",
                DEFAULT_PROMPT_LAYER1_BASE,
                PROPERTY_TYPE_PROMPT_PRESETS["URBAN_COMPACT"],
                "",
            ),
            (
                "PTPL-STD-GENERAL",
                "標準プリセット：一般・多世代向けバランス型",
                "GENERAL_RESIDENTIAL",
                DEFAULT_PROMPT_LAYER1_BASE,
                PROPERTY_TYPE_PROMPT_PRESETS["GENERAL_RESIDENTIAL"],
                "",
            ),
        ]
        existing_map = {t.template_id: t for t in self.list_prompt_templates()}
        for tid, name, ptype, l1, l2, l3 in builtins:
            ex_t = existing_map.get(tid)
            if ex_t is None or (ex_t.is_builtin and "【お礼の連発禁止】" not in ex_t.prompt_layer1_base):
                self.save_prompt_template(
                    PromptTemplateSaveRequest(
                        template_id=tid,
                        template_name=name,
                        property_type_code=ptype,  # type: ignore[arg-type]
                        prompt_layer1_base=l1,
                        prompt_layer2_type=l2,
                        prompt_layer3_project_custom=l3,
                    ),
                    is_builtin=True,
                )

    def list_prompt_templates(self) -> List[PromptTemplateRecord]:
        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                rows = conn.execute(
                    "SELECT * FROM public.prompt_templates ORDER BY is_builtin DESC, updated_at DESC"
                ).fetchall()
                return [self._row_to_prompt_template(dict(r)) for r in rows]

        with self._lock, self._connect_sqlite() as conn:
            rows = conn.execute(
                "SELECT * FROM prompt_templates ORDER BY is_builtin DESC, updated_at DESC"
            ).fetchall()
            return [self._row_to_prompt_template(dict(r)) for r in rows]

    def save_prompt_template(
        self, req: PromptTemplateSaveRequest, is_builtin: bool = False
    ) -> PromptTemplateRecord:
        now = utc_now_iso()
        tid = (req.template_id or f"PTPL-{uuid.uuid4().hex[:8].upper()}").strip()

        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                row = conn.execute(
                    """
                    INSERT INTO public.prompt_templates (
                        template_id, template_name, property_type_code,
                        prompt_layer1_base, prompt_layer2_type, prompt_layer3_project_custom,
                        is_builtin, created_at, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, now(), now())
                    ON CONFLICT (template_id) DO UPDATE SET
                        template_name = EXCLUDED.template_name,
                        property_type_code = EXCLUDED.property_type_code,
                        prompt_layer1_base = EXCLUDED.prompt_layer1_base,
                        prompt_layer2_type = EXCLUDED.prompt_layer2_type,
                        prompt_layer3_project_custom = EXCLUDED.prompt_layer3_project_custom,
                        updated_at = now()
                    RETURNING *
                    """,
                    (
                        tid,
                        req.template_name.strip(),
                        req.property_type_code,
                        req.prompt_layer1_base,
                        req.prompt_layer2_type,
                        req.prompt_layer3_project_custom,
                        is_builtin,
                    ),
                ).fetchone()
                conn.commit()
                return self._row_to_prompt_template(dict(row))

        with self._lock, self._connect_sqlite() as conn:
            conn.execute(
                """
                INSERT INTO prompt_templates (
                    template_id, template_name, property_type_code,
                    prompt_layer1_base, prompt_layer2_type, prompt_layer3_project_custom,
                    is_builtin, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(template_id) DO UPDATE SET
                    template_name = excluded.template_name,
                    property_type_code = excluded.property_type_code,
                    prompt_layer1_base = excluded.prompt_layer1_base,
                    prompt_layer2_type = excluded.prompt_layer2_type,
                    prompt_layer3_project_custom = excluded.prompt_layer3_project_custom,
                    updated_at = excluded.updated_at
                """,
                (
                    tid,
                    req.template_name.strip(),
                    req.property_type_code,
                    req.prompt_layer1_base,
                    req.prompt_layer2_type,
                    req.prompt_layer3_project_custom,
                    1 if is_builtin else 0,
                    now,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM prompt_templates WHERE template_id = ?", (tid,)
            ).fetchone()
            return self._row_to_prompt_template(dict(row))

    def delete_prompt_template(self, template_id: str) -> None:
        tid = (template_id or "").strip()
        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                row = conn.execute(
                    "SELECT is_builtin FROM public.prompt_templates WHERE template_id = %s", (tid,)
                ).fetchone()
                if row and bool(row["is_builtin"]):
                    raise InterviewAppError(
                        ErrorCode.VALIDATION_ERROR,
                        "標準プリセットは削除できません（別名で保存したテンプレートのみ削除可能です）。",
                        400,
                    )
                conn.execute("DELETE FROM public.prompt_templates WHERE template_id = %s", (tid,))
                conn.commit()
            return

        with self._lock, self._connect_sqlite() as conn:
            row = conn.execute(
                "SELECT is_builtin FROM prompt_templates WHERE template_id = ?", (tid,)
            ).fetchone()
            if row and bool(row["is_builtin"]):
                raise InterviewAppError(
                    ErrorCode.VALIDATION_ERROR,
                    "標準プリセットは削除できません（別名で保存したテンプレートのみ削除可能です）。",
                    400,
                )
            conn.execute("DELETE FROM prompt_templates WHERE template_id = ?", (tid,))

    @staticmethod
    def _row_to_prompt_template(row: Dict[str, Any]) -> PromptTemplateRecord:
        return PromptTemplateRecord(
            template_id=str(row["template_id"]),
            template_name=str(row["template_name"]),
            property_type_code=row["property_type_code"],
            prompt_layer1_base=str(row["prompt_layer1_base"]),
            prompt_layer2_type=str(row["prompt_layer2_type"]),
            prompt_layer3_project_custom=str(row.get("prompt_layer3_project_custom") or ""),
            is_builtin=bool(row.get("is_builtin")),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    # -------------------------------------------------------------------------
    # Campaigns
    # -------------------------------------------------------------------------
    def upsert_campaign(self, req: CampaignCreateRequest) -> CampaignRecord:
        now = utc_now_iso()
        cid = (req.campaign_id or f"CAMP-{uuid.uuid4().hex[:8].upper()}").strip()
        slug = (req.public_slug or cid.lower()).strip()
        tenant_id = settings.AREAVOICE_DEFAULT_TENANT_ID
        brief_str = json.dumps(req.area_brief.model_dump(mode="json"), ensure_ascii=False)
        policy_str = json.dumps(req.interview_policy.model_dump(mode="json"), ensure_ascii=False)

        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                row = conn.execute(
                    """
                    INSERT INTO public.interview_campaigns (
                        campaign_id, tenant_id, project_id, area_id, area_name,
                        title, description, public_slug, status,
                        area_brief_json, interview_policy_json, created_at, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'OPEN', %s::jsonb, %s::jsonb, now(), now())
                    ON CONFLICT (campaign_id) DO UPDATE SET
                        title = EXCLUDED.title,
                        description = EXCLUDED.description,
                        area_brief_json = EXCLUDED.area_brief_json,
                        interview_policy_json = EXCLUDED.interview_policy_json,
                        updated_at = now()
                    RETURNING *
                    """,
                    (
                        cid,
                        tenant_id,
                        req.project_id,
                        req.area_id,
                        req.area_name,
                        req.title,
                        req.description,
                        slug,
                        brief_str,
                        policy_str,
                    ),
                ).fetchone()
                conn.commit()
                self._campaign_cache.clear()
                return self._row_to_campaign(dict(row))

        with self._lock, self._connect_sqlite() as conn:
            conn.execute(
                """
                INSERT INTO interview_campaigns (
                    campaign_id, tenant_id, project_id, area_id, area_name,
                    title, description, public_slug, status,
                    area_brief_json, interview_policy_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?, ?, ?, ?)
                ON CONFLICT(campaign_id) DO UPDATE SET
                    title = excluded.title,
                    description = excluded.description,
                    area_brief_json = excluded.area_brief_json,
                    interview_policy_json = excluded.interview_policy_json,
                    updated_at = excluded.updated_at
                """,
                (
                    cid,
                    tenant_id,
                    req.project_id,
                    req.area_id,
                    req.area_name,
                    req.title,
                    req.description,
                    slug,
                    brief_str,
                    policy_str,
                    now,
                    now,
                ),
            )
        self._campaign_cache.clear()
        camp = self.get_campaign(cid)
        assert camp is not None
        return camp

    def update_campaign_area_brief(self, campaign_id: str, area_brief: AreaBrief) -> CampaignRecord:
        existing = self.get_campaign(campaign_id)
        if not existing:
            raise InterviewAppError(ErrorCode.CAMPAIGN_NOT_FOUND, "キャンペーンが見つかりません。", 404)
        return self.upsert_campaign(
            CampaignCreateRequest(
                campaign_id=existing.campaign_id,
                project_id=existing.project_id,
                area_id=existing.area_id,
                area_name=existing.area_name,
                title=existing.title,
                description=existing.description,
                public_slug=existing.public_slug,
                area_brief=area_brief,
                interview_policy=existing.interview_policy,
            )
        )

    def get_campaign(self, campaign_id_or_slug: str) -> Optional[CampaignRecord]:
        key = (campaign_id_or_slug or "").strip()
        if not key:
            return None
        alias_map = {
            "kamata-life-v2": "kamata-spot-v1",
            "CAMP-KAMATA-V2": "CAMP-KAMATA-SPOT-V1",
            "shimokita-life-v2": "shimokita-spot-v1",
            "CAMP-SHIMOKITA-V2": "CAMP-SHIMOKITA-SPOT-V1",
        }
        key = alias_map.get(key, key)
        now = time.monotonic()
        cached = self._campaign_cache.get(key)
        if cached is not None and (now - cached[1]) < 15.0:
            return cached[0]

        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                row = conn.execute(
                    "SELECT * FROM public.interview_campaigns WHERE campaign_id = %s OR public_slug = %s LIMIT 1",
                    (key, key),
                ).fetchone()
                res = self._row_to_campaign(dict(row)) if row else None
                if res is not None:
                    ts = time.monotonic()
                    self._campaign_cache[res.campaign_id] = (res, ts)
                    self._campaign_cache[res.public_slug] = (res, ts)
                return res

        with self._lock, self._connect_sqlite() as conn:
            row = conn.execute(
                "SELECT * FROM interview_campaigns WHERE campaign_id = ? OR public_slug = ? LIMIT 1",
                (key, key),
            ).fetchone()
            res = self._row_to_campaign(dict(row)) if row else None
            if res is not None:
                ts = time.monotonic()
                self._campaign_cache[res.campaign_id] = (res, ts)
                self._campaign_cache[res.public_slug] = (res, ts)
            return res

    def list_campaigns(self) -> List[CampaignRecord]:
        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                rows = conn.execute(
                    "SELECT * FROM public.interview_campaigns WHERE campaign_id LIKE 'CAMP-%-SPOT%' ORDER BY created_at ASC"
                ).fetchall()
                return [self._row_to_campaign(dict(r)) for r in rows]

        with self._lock, self._connect_sqlite() as conn:
            rows = conn.execute(
                "SELECT * FROM interview_campaigns WHERE campaign_id LIKE 'CAMP-%-SPOT%' ORDER BY created_at ASC"
            ).fetchall()
            return [self._row_to_campaign(dict(r)) for r in rows]

    @staticmethod
    def _row_to_campaign(row: Dict[str, Any]) -> CampaignRecord:
        brief_raw = row.get("area_brief_json")
        policy_raw = row.get("interview_policy_json")
        brief_dict = json.loads(brief_raw) if isinstance(brief_raw, str) else (brief_raw or {})
        policy_dict = json.loads(policy_raw) if isinstance(policy_raw, str) else (policy_raw or {})
        return CampaignRecord(
            campaign_id=str(row["campaign_id"]),
            tenant_id=str(row["tenant_id"]),
            project_id=str(row["project_id"]),
            area_id=str(row["area_id"]),
            area_name=str(row["area_name"]),
            title=str(row["title"]),
            description=str(row.get("description") or ""),
            public_slug=str(row["public_slug"]),
            status=row["status"],
            area_brief=AreaBrief.model_validate(brief_dict),
            interview_policy=InterviewPolicy.model_validate(policy_dict),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    # -------------------------------------------------------------------------
    # Sessions & Profiles
    # -------------------------------------------------------------------------
    def create_session(
        self,
        campaign: CampaignRecord,
        is_employee_simulation: bool = False,
        persona_code: Optional[str] = None,
    ) -> Tuple[Dict[str, Any], str]:
        session_id = str(uuid.uuid4())
        raw_resume_token = f"avr2_{secrets.token_urlsafe(24)}"
        token_hash = hash_resume_token(raw_resume_token)
        anon_id = f"RESP-{'SIM-' if is_employee_simulation else ''}{uuid.uuid4().hex[:8].upper()}"
        now = utc_now_iso()
        mem = SessionWorkingMemory()
        reward = RewardSummary(
            base_amount_yen=campaign.interview_policy.base_reward_yen,
            bonus_amount_yen=campaign.interview_policy.bonus_reward_yen,
        )

        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                conn.execute(
                    """
                    INSERT INTO public.interview_sessions (
                        session_id, campaign_id, tenant_id, project_id,
                        anonymous_respondent_id, resume_token_hash,
                        is_employee_simulation, persona_code,
                        state, turn_state, active_topic_code,
                        working_memory_json, reward_summary_json,
                        started_at, last_active_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'CREATED', 'IDLE', 'DAILY_ANCHOR', %s::jsonb, %s::jsonb, now(), now())
                    """,
                    (
                        session_id,
                        campaign.campaign_id,
                        campaign.tenant_id,
                        campaign.project_id,
                        anon_id,
                        token_hash,
                        is_employee_simulation,
                        persona_code,
                        json.dumps(mem.model_dump(mode="json"), ensure_ascii=False),
                        json.dumps(reward.model_dump(mode="json"), ensure_ascii=False),
                    ),
                )
                conn.commit()
            return self.get_session_raw(session_id), raw_resume_token

        with self._lock, self._connect_sqlite() as conn:
            conn.execute(
                """
                INSERT INTO interview_sessions (
                    session_id, campaign_id, tenant_id, project_id,
                    anonymous_respondent_id, resume_token_hash,
                    is_employee_simulation, persona_code,
                    state, turn_state, active_topic_code,
                    working_memory_json, reward_summary_json,
                    started_at, last_active_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'CREATED', 'IDLE', 'DAILY_ANCHOR', ?, ?, ?, ?)
                """,
                (
                    session_id,
                    campaign.campaign_id,
                    campaign.tenant_id,
                    campaign.project_id,
                    anon_id,
                    token_hash,
                    1 if is_employee_simulation else 0,
                    persona_code,
                    json.dumps(mem.model_dump(mode="json"), ensure_ascii=False),
                    json.dumps(reward.model_dump(mode="json"), ensure_ascii=False),
                    now,
                    now,
                ),
            )
        return self.get_session_raw(session_id), raw_resume_token

    def get_session_raw(self, session_id: str) -> Dict[str, Any]:
        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                row = conn.execute(
                    "SELECT * FROM public.interview_sessions WHERE session_id = %s",
                    (session_id,),
                ).fetchone()
                if not row:
                    raise InterviewAppError(
                        ErrorCode.SESSION_NOT_FOUND,
                        "インタビューセッションが見つかりません。",
                        status_code=404,
                    )
                return dict(row)

        with self._lock, self._connect_sqlite() as conn:
            row = conn.execute(
                "SELECT * FROM interview_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if not row:
                raise InterviewAppError(
                    ErrorCode.SESSION_NOT_FOUND,
                    "インタビューセッションが見つかりません。",
                    status_code=404,
                )
            return dict(row)

    def get_session_by_resume_token(self, raw_resume_token: str) -> Dict[str, Any]:
        token_hash = hash_resume_token(raw_resume_token.strip())
        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                row = conn.execute(
                    "SELECT * FROM public.interview_sessions WHERE resume_token_hash = %s",
                    (token_hash,),
                ).fetchone()
                if not row:
                    raise InterviewAppError(
                        ErrorCode.INVALID_RESUME_TOKEN,
                        "再開用トークンが無効または期限切れです。新しくインタビューを開始してください。",
                        status_code=404,
                    )
                return dict(row)

        with self._lock, self._connect_sqlite() as conn:
            row = conn.execute(
                "SELECT * FROM interview_sessions WHERE resume_token_hash = ?",
                (token_hash,),
            ).fetchone()
            if not row:
                raise InterviewAppError(
                    ErrorCode.INVALID_RESUME_TOKEN,
                    "再開用トークンが無効または期限切れです。新しくインタビューを開始してください。",
                    status_code=404,
                )
            return dict(row)

    def list_recent_sessions(
        self, campaign_id: Optional[str] = None, limit: int = 50
    ) -> List[Dict[str, Any]]:
        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                if campaign_id:
                    rows = conn.execute(
                        "SELECT * FROM public.interview_sessions WHERE campaign_id = %s ORDER BY last_active_at DESC LIMIT %s",
                        (campaign_id, limit),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM public.interview_sessions ORDER BY last_active_at DESC LIMIT %s",
                        (limit,),
                    ).fetchall()
                return [dict(r) for r in rows]

        with self._lock, self._connect_sqlite() as conn:
            if campaign_id:
                rows = conn.execute(
                    "SELECT * FROM interview_sessions WHERE campaign_id = ? ORDER BY last_active_at DESC LIMIT ?",
                    (campaign_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM interview_sessions ORDER BY last_active_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]

    _COMPLETED_STATES = ("COMPLETED", "REWARD_CLAIMED", "INTAKE_SYNCED")

    def count_completed_sessions(self, campaign_id: str) -> int:
        """最後まで回答した人数（社員テストは数えない）。受付人数の上限の判定に使う."""
        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                row = conn.execute(
                    "SELECT COUNT(*) AS n FROM public.interview_sessions "
                    "WHERE campaign_id = %s AND state IN ('COMPLETED','REWARD_CLAIMED','INTAKE_SYNCED') "
                    "AND NOT COALESCE(is_employee_simulation, FALSE) AND "
                    + _PG_NOT_DISQUALIFIED.replace("s.working_memory_json", "working_memory_json"),
                    (campaign_id,),
                ).fetchone()
                return int(dict(row).get("n") or 0) if row else 0
        with self._lock, self._connect_sqlite() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM interview_sessions "
                "WHERE campaign_id = ? AND state IN ('COMPLETED','REWARD_CLAIMED','INTAKE_SYNCED') "
                "AND COALESCE(is_employee_simulation, 0) = 0 AND "
                + _LITE_NOT_DISQUALIFIED.replace("s.working_memory_json", "working_memory_json"),
                (campaign_id,),
            ).fetchone()
            return int(row[0] or 0) if row else 0

    def update_session_fields(self, session_id: str, updates: Dict[str, Any]) -> None:
        if not updates:
            return
        updates = dict(updates)
        updates.setdefault("last_active_at", utc_now_iso())

        if self.backend_mode == "postgres":
            cols = []
            vals = []
            for k, v in updates.items():
                if k.endswith("_json") and isinstance(v, (dict, list)):
                    cols.append(f"{k} = %s::jsonb")
                    vals.append(json.dumps(v, ensure_ascii=False))
                else:
                    cols.append(f"{k} = %s")
                    vals.append(v)
            vals.append(session_id)
            sql = f"UPDATE public.interview_sessions SET {', '.join(cols)} WHERE session_id = %s"
            with self._connect_postgres() as conn:
                conn.execute(sql, tuple(vals))
                conn.commit()
            return

        cols = []
        vals = []
        for k, v in updates.items():
            if isinstance(v, bool):
                v = 1 if v else 0
            elif isinstance(v, (dict, list)):
                v = json.dumps(v, ensure_ascii=False)
            cols.append(f"{k} = ?")
            vals.append(v)
        vals.append(session_id)
        sql = f"UPDATE interview_sessions SET {', '.join(cols)} WHERE session_id = ?"
        with self._lock, self._connect_sqlite() as conn:
            conn.execute(sql, tuple(vals))

    def save_profile(self, session_id: str, profile: RespondentProfileInput) -> None:
        now = utc_now_iso()
        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                conn.execute(
                    """
                    INSERT INTO public.respondent_profiles (
                        session_id, age_band, residence_zone, residence_years_band,
                        relation_to_area, housing_type, household_type, children_count,
                        child_school_stages, school_district, work_style, mobility_modes, active_time_bands,
                        recruitment_channel, gender, elementary_children_count, elementary_schools,
                        junior_high_children_count, junior_high_schools, has_pets, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s::jsonb, %s::jsonb, %s,
                              %s, %s, %s::jsonb, %s, %s::jsonb, %s, now())
                    ON CONFLICT (session_id) DO UPDATE SET
                        gender = EXCLUDED.gender,
                        elementary_children_count = EXCLUDED.elementary_children_count,
                        elementary_schools = EXCLUDED.elementary_schools,
                        junior_high_children_count = EXCLUDED.junior_high_children_count,
                        junior_high_schools = EXCLUDED.junior_high_schools,
                        age_band = EXCLUDED.age_band,
                        residence_zone = EXCLUDED.residence_zone,
                        residence_years_band = EXCLUDED.residence_years_band,
                        relation_to_area = EXCLUDED.relation_to_area,
                        housing_type = EXCLUDED.housing_type,
                        household_type = EXCLUDED.household_type,
                        children_count = EXCLUDED.children_count,
                        child_school_stages = EXCLUDED.child_school_stages,
                        school_district = EXCLUDED.school_district,
                        work_style = EXCLUDED.work_style,
                        mobility_modes = EXCLUDED.mobility_modes,
                        active_time_bands = EXCLUDED.active_time_bands,
                        recruitment_channel = EXCLUDED.recruitment_channel,
                        has_pets = EXCLUDED.has_pets,
                        updated_at = now()
                    """,
                    (
                        session_id,
                        profile.age_band,
                        profile.residence_zone,
                        profile.residence_years_band,
                        profile.relation_to_area,
                        profile.housing_type,
                        profile.household_type,
                        profile.children_count,
                        json.dumps(profile.child_school_stages, ensure_ascii=False),
                        profile.school_district,
                        profile.work_style,
                        json.dumps(profile.mobility_modes, ensure_ascii=False),
                        json.dumps(profile.active_time_bands, ensure_ascii=False),
                        profile.recruitment_channel,
                        profile.gender,
                        profile.elementary_children_count,
                        json.dumps(profile.elementary_schools, ensure_ascii=False),
                        profile.junior_high_children_count,
                        json.dumps(profile.junior_high_schools, ensure_ascii=False),
                        profile.has_pets,
                    ),
                )
                conn.commit()
            return

        with self._lock, self._connect_sqlite() as conn:
            conn.execute(
                """
                INSERT INTO respondent_profiles (
                    session_id, age_band, gender, residence_zone, residence_years_band,
                    relation_to_area, housing_type, household_type, children_count,
                    child_school_stages_json, elementary_children_count, elementary_schools_json,
                    junior_high_children_count, junior_high_schools_json, school_district,
                    work_style, mobility_modes_json, active_time_bands_json,
                    recruitment_channel, has_pets, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    age_band = excluded.age_band,
                    gender = excluded.gender,
                    residence_zone = excluded.residence_zone,
                    residence_years_band = excluded.residence_years_band,
                    relation_to_area = excluded.relation_to_area,
                    housing_type = excluded.housing_type,
                    household_type = excluded.household_type,
                    children_count = excluded.children_count,
                    child_school_stages_json = excluded.child_school_stages_json,
                    elementary_children_count = excluded.elementary_children_count,
                    elementary_schools_json = excluded.elementary_schools_json,
                    junior_high_children_count = excluded.junior_high_children_count,
                    junior_high_schools_json = excluded.junior_high_schools_json,
                    school_district = excluded.school_district,
                    work_style = excluded.work_style,
                    mobility_modes_json = excluded.mobility_modes_json,
                    active_time_bands_json = excluded.active_time_bands_json,
                    recruitment_channel = excluded.recruitment_channel,
                    has_pets = excluded.has_pets,
                    updated_at = excluded.updated_at
                """,
                (
                    session_id,
                    profile.age_band,
                    profile.gender,
                    profile.residence_zone,
                    profile.residence_years_band,
                    profile.relation_to_area,
                    profile.housing_type,
                    profile.household_type,
                    profile.children_count,
                    json.dumps(profile.child_school_stages, ensure_ascii=False),
                    profile.elementary_children_count,
                    json.dumps(profile.elementary_schools, ensure_ascii=False),
                    profile.junior_high_children_count,
                    json.dumps(profile.junior_high_schools, ensure_ascii=False),
                    profile.school_district,
                    profile.work_style,
                    json.dumps(profile.mobility_modes, ensure_ascii=False),
                    json.dumps(profile.active_time_bands, ensure_ascii=False),
                    profile.recruitment_channel,
                    None if profile.has_pets is None else (1 if profile.has_pets else 0),
                    now,
                ),
            )

    def get_profile(self, session_id: str) -> Optional[RespondentProfileInput]:
        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                row = conn.execute(
                    "SELECT * FROM public.respondent_profiles WHERE session_id = %s",
                    (session_id,),
                ).fetchone()
                if not row:
                    return None
                d = dict(row)
                return RespondentProfileInput(
                    age_band=d["age_band"],
                    gender=d.get("gender") or "UNKNOWN",
                    residence_zone=d["residence_zone"],
                    residence_years_band=d["residence_years_band"],
                    relation_to_area=d["relation_to_area"],
                    housing_type=d.get("housing_type") or "UNKNOWN",
                    household_type=d["household_type"],
                    children_count=d.get("children_count"),
                    child_school_stages=d.get("child_school_stages") or [],
                    elementary_children_count=int(d.get("elementary_children_count") or 0),
                    elementary_schools=d.get("elementary_schools") or [],
                    junior_high_children_count=int(d.get("junior_high_children_count") or 0),
                    junior_high_schools=d.get("junior_high_schools") or [],
                    school_district=str(d.get("school_district") or ""),
                    work_style=d.get("work_style") or "UNKNOWN",
                    mobility_modes=d.get("mobility_modes") or [],
                    active_time_bands=d.get("active_time_bands") or [],
                    has_pets=None if d.get("has_pets") is None else bool(d.get("has_pets")),
                    recruitment_channel=d.get("recruitment_channel") or "DIRECT",
                )

        with self._lock, self._connect_sqlite() as conn:
            row = conn.execute(
                "SELECT * FROM respondent_profiles WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if not row:
                return None
            d = dict(row)
            return RespondentProfileInput(
                age_band=d["age_band"],
                gender=d.get("gender") or "UNKNOWN",
                residence_zone=d["residence_zone"],
                residence_years_band=d["residence_years_band"],
                relation_to_area=d["relation_to_area"],
                housing_type=d.get("housing_type") or "UNKNOWN",
                household_type=d["household_type"],
                children_count=d.get("children_count"),
                child_school_stages=json.loads(d.get("child_school_stages_json") or "[]"),
                elementary_children_count=int(d.get("elementary_children_count") or 0),
                elementary_schools=json.loads(d.get("elementary_schools_json") or "[]"),
                junior_high_children_count=int(d.get("junior_high_children_count") or 0),
                junior_high_schools=json.loads(d.get("junior_high_schools_json") or "[]"),
                school_district=str(d.get("school_district") or ""),
                work_style=d.get("work_style") or "UNKNOWN",
                mobility_modes=json.loads(d.get("mobility_modes_json") or "[]"),
                active_time_bands=json.loads(d.get("active_time_bands_json") or "[]"),
                has_pets=None if d.get("has_pets") is None else bool(d.get("has_pets")),
                recruitment_channel=d.get("recruitment_channel") or "DIRECT",
            )

    # -------------------------------------------------------------------------
    # Turns (Save-First Idempotent Commit)
    # -------------------------------------------------------------------------
    def list_turns(self, session_id: str) -> List[TurnRecord]:
        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                rows = conn.execute(
                    "SELECT * FROM public.interview_turns WHERE session_id = %s ORDER BY turn_seq ASC",
                    (session_id,),
                ).fetchall()
                return [self._row_to_turn(dict(r)) for r in rows]

        with self._lock, self._connect_sqlite() as conn:
            rows = conn.execute(
                "SELECT * FROM interview_turns WHERE session_id = ? ORDER BY turn_seq ASC",
                (session_id,),
            ).fetchall()
            return [self._row_to_turn(dict(r)) for r in rows]

    def commit_respondent_turn_idempotent(
        self,
        session_id: str,
        client_turn_id: str,
        topic_code: str,
        input_modality: InputModality,
        raw_text: str,
        scrubbed_text: str,
        pii_masked: bool,
        prompt_injection_flags: List[str],
        updated_memory: SessionWorkingMemory,
        map_pin: Optional[MapPinData] = None,
        map_pins: Optional[List[MapPinData]] = None,
    ) -> Tuple[TurnRecord, Optional[TurnRecord], bool]:
        """Save-First 第1フェーズ: 回答を即時コミットする.

        戻り値: (respondent_turn, following_interviewer_turn_if_already_generated, is_new_insert)
        - 同一 `client_turn_id` が既に存在し、次質問も生成済みなら両方を返しLLM再実行を完全スキップする。
        - 同一 `client_turn_id` が存在するが前回AI応答生成前に中断していた場合は、回答を重複保存せず `following_interviewer_turn=None` を返してAI応答生成のみ再開させる。
        """
        now = utc_now_iso()
        effective_pins = list(map_pins) if map_pins else ([map_pin] if map_pin else [])
        pin_payload = (
            {"pins": [p.model_dump(mode="json") for p in effective_pins]}
            if effective_pins
            else {}
        )
        pin_str = json.dumps(pin_payload, ensure_ascii=False)

        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                srow = conn.execute(
                    "SELECT * FROM public.interview_sessions WHERE session_id = %s FOR UPDATE",
                    (session_id,),
                ).fetchone()
                if not srow:
                    raise InterviewAppError(ErrorCode.SESSION_NOT_FOUND, "セッションが存在しません。", 404)
                existing = conn.execute(
                    "SELECT * FROM public.interview_turns WHERE session_id = %s AND client_turn_id = %s",
                    (session_id, client_turn_id),
                ).fetchone()
                if existing:
                    r_turn = self._row_to_turn(dict(existing))
                    next_row = conn.execute(
                        "SELECT * FROM public.interview_turns WHERE session_id = %s AND turn_seq > %s AND role = 'INTERVIEWER' ORDER BY turn_seq ASC LIMIT 1",
                        (session_id, r_turn.turn_seq),
                    ).fetchone()
                    conn.commit()
                    return r_turn, (self._row_to_turn(dict(next_row)) if next_row else None), False

                next_seq = int(srow["current_turn_seq"]) + 1
                next_resp_cnt = int(srow["respondent_turn_count"]) + 1
                turn_id = str(uuid.uuid4())
                trow = conn.execute(
                    """
                    INSERT INTO public.interview_turns (
                        turn_id, session_id, turn_seq, role, client_turn_id,
                        topic_code, input_modality, raw_text, scrubbed_text,
                        pii_masked, prompt_injection_flags, map_pin_json, created_at
                    ) VALUES (%s, %s, %s, 'RESPONDENT', %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, now())
                    RETURNING *
                    """,
                    (
                        turn_id,
                        session_id,
                        next_seq,
                        client_turn_id,
                        topic_code,
                        input_modality.value,
                        raw_text,
                        scrubbed_text,
                        pii_masked,
                        json.dumps(prompt_injection_flags, ensure_ascii=False),
                        pin_str,
                    ),
                ).fetchone()
                conn.execute(
                    """
                    UPDATE public.interview_sessions
                    SET current_turn_seq = %s,
                        respondent_turn_count = %s,
                        turn_state = %s,
                        working_memory_json = %s::jsonb,
                        last_error_code = NULL,
                        last_active_at = now()
                    WHERE session_id = %s
                    """,
                    (
                        next_seq,
                        next_resp_cnt,
                        TurnState.ANSWER_COMMITTED.value,
                        json.dumps(updated_memory.model_dump(mode="json"), ensure_ascii=False),
                        session_id,
                    ),
                )
                conn.commit()
                return self._row_to_turn(dict(trow)), None, True

        with self._lock, self._connect_sqlite() as conn:
            srow = conn.execute(
                "SELECT * FROM interview_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if not srow:
                raise InterviewAppError(ErrorCode.SESSION_NOT_FOUND, "セッションが存在しません。", 404)

            existing = conn.execute(
                "SELECT * FROM interview_turns WHERE session_id = ? AND client_turn_id = ?",
                (session_id, client_turn_id),
            ).fetchone()
            if existing:
                r_turn = self._row_to_turn(dict(existing))
                next_row = conn.execute(
                    "SELECT * FROM interview_turns WHERE session_id = ? AND turn_seq > ? AND role = 'INTERVIEWER' ORDER BY turn_seq ASC LIMIT 1",
                    (session_id, r_turn.turn_seq),
                ).fetchone()
                return r_turn, (self._row_to_turn(dict(next_row)) if next_row else None), False

            next_seq = int(srow["current_turn_seq"]) + 1
            next_resp_cnt = int(srow["respondent_turn_count"]) + 1
            turn_id = str(uuid.uuid4())
            conn.execute(
                """
                INSERT INTO interview_turns (
                    turn_id, session_id, turn_seq, role, client_turn_id,
                    topic_code, input_modality, raw_text, scrubbed_text,
                    pii_masked, prompt_injection_flags_json, map_pin_json, created_at
                ) VALUES (?, ?, ?, 'RESPONDENT', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    turn_id,
                    session_id,
                    next_seq,
                    client_turn_id,
                    topic_code,
                    input_modality.value,
                    raw_text,
                    scrubbed_text,
                    1 if pii_masked else 0,
                    json.dumps(prompt_injection_flags, ensure_ascii=False),
                    pin_str,
                    now,
                ),
            )
            conn.execute(
                """
                UPDATE interview_sessions
                SET current_turn_seq = ?,
                    respondent_turn_count = ?,
                    turn_state = ?,
                    working_memory_json = ?,
                    last_error_code = NULL,
                    last_active_at = ?
                WHERE session_id = ?
                """,
                (
                    next_seq,
                    next_resp_cnt,
                    TurnState.ANSWER_COMMITTED.value,
                    json.dumps(updated_memory.model_dump(mode="json"), ensure_ascii=False),
                    now,
                    session_id,
                ),
            )
            trow = conn.execute(
                "SELECT * FROM interview_turns WHERE turn_id = ?", (turn_id,)
            ).fetchone()
            return self._row_to_turn(dict(trow)), None, True

    def append_interviewer_turn(
        self,
        session_id: str,
        client_turn_id: str,
        topic_code: str,
        slot_focus: str,
        question_text: str,
        planner_decision: PlannerDecision,
        telemetry: LLMTelemetry,
        new_session_state: SessionState,
        new_turn_state: TurnState,
        active_topic_code: str,
        topic_followup_count: int,
        working_memory: Optional[SessionWorkingMemory] = None,
        reward_summary: Optional[RewardSummary] = None,
        completed_at: Optional[str] = None,
    ) -> TurnRecord:
        now = utc_now_iso()
        turn_id = str(uuid.uuid4())
        pd_str = json.dumps(planner_decision.model_dump(mode="json"), ensure_ascii=False)
        tel_str = json.dumps(telemetry.model_dump(mode="json"), ensure_ascii=False)

        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                srow = conn.execute(
                    "SELECT * FROM public.interview_sessions WHERE session_id = %s FOR UPDATE",
                    (session_id,),
                ).fetchone()
                existing = conn.execute(
                    "SELECT * FROM public.interview_turns WHERE session_id = %s AND client_turn_id = %s",
                    (session_id, client_turn_id),
                ).fetchone()
                if existing:
                    conn.commit()
                    return self._row_to_turn(dict(existing))

                next_seq = int(srow["current_turn_seq"]) + 1
                trow = conn.execute(
                    """
                    INSERT INTO public.interview_turns (
                        turn_id, session_id, turn_seq, role, client_turn_id,
                        topic_code, slot_focus, input_modality,
                        raw_text, scrubbed_text, planner_decision_json, llm_telemetry_json, created_at
                    ) VALUES (%s, %s, %s, 'INTERVIEWER', %s, %s, %s, 'SYSTEM', %s, %s, %s::jsonb, %s::jsonb, now())
                    RETURNING *
                    """,
                    (
                        turn_id,
                        session_id,
                        next_seq,
                        client_turn_id,
                        topic_code,
                        slot_focus,
                        question_text,
                        question_text,
                        pd_str,
                        tel_str,
                    ),
                ).fetchone()
                mem_val = (
                    json.dumps(working_memory.model_dump(mode="json"), ensure_ascii=False)
                    if working_memory
                    else json.dumps(srow["working_memory_json"], ensure_ascii=False)
                )
                rew_val = (
                    json.dumps(reward_summary.model_dump(mode="json"), ensure_ascii=False)
                    if reward_summary
                    else json.dumps(srow["reward_summary_json"], ensure_ascii=False)
                )
                conn.execute(
                    """
                    UPDATE public.interview_sessions
                    SET current_turn_seq = %s,
                        state = %s,
                        turn_state = %s,
                        active_topic_code = %s,
                        topic_followup_count = %s,
                        working_memory_json = %s::jsonb,
                        reward_summary_json = %s::jsonb,
                        completed_at = COALESCE(%s::timestamptz, completed_at),
                        last_active_at = now()
                    WHERE session_id = %s
                    """,
                    (
                        next_seq,
                        new_session_state.value,
                        new_turn_state.value,
                        active_topic_code,
                        topic_followup_count,
                        mem_val,
                        rew_val,
                        completed_at,
                        session_id,
                    ),
                )
                conn.commit()
                return self._row_to_turn(dict(trow))

        with self._lock, self._connect_sqlite() as conn:
            srow = conn.execute(
                "SELECT * FROM interview_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            existing = conn.execute(
                "SELECT * FROM interview_turns WHERE session_id = ? AND client_turn_id = ?",
                (session_id, client_turn_id),
            ).fetchone()
            if existing:
                return self._row_to_turn(dict(existing))

            next_seq = int(srow["current_turn_seq"]) + 1
            conn.execute(
                """
                INSERT INTO interview_turns (
                    turn_id, session_id, turn_seq, role, client_turn_id,
                    topic_code, slot_focus, input_modality,
                    raw_text, scrubbed_text, planner_decision_json, llm_telemetry_json, created_at
                ) VALUES (?, ?, ?, 'INTERVIEWER', ?, ?, ?, 'SYSTEM', ?, ?, ?, ?, ?)
                """,
                (
                    turn_id,
                    session_id,
                    next_seq,
                    client_turn_id,
                    topic_code,
                    slot_focus,
                    question_text,
                    question_text,
                    pd_str,
                    tel_str,
                    now,
                ),
            )
            mem_val = (
                json.dumps(working_memory.model_dump(mode="json"), ensure_ascii=False)
                if working_memory
                else srow["working_memory_json"]
            )
            rew_val = (
                json.dumps(reward_summary.model_dump(mode="json"), ensure_ascii=False)
                if reward_summary
                else srow["reward_summary_json"]
            )
            conn.execute(
                """
                UPDATE interview_sessions
                SET current_turn_seq = ?,
                    state = ?,
                    turn_state = ?,
                    active_topic_code = ?,
                    topic_followup_count = ?,
                    working_memory_json = ?,
                    reward_summary_json = ?,
                    completed_at = COALESCE(?, completed_at),
                    last_active_at = ?
                WHERE session_id = ?
                """,
                (
                    next_seq,
                    new_session_state.value,
                    new_turn_state.value,
                    active_topic_code,
                    topic_followup_count,
                    mem_val,
                    rew_val,
                    completed_at,
                    now,
                    session_id,
                ),
            )
            trow = conn.execute(
                "SELECT * FROM interview_turns WHERE turn_id = ?", (turn_id,)
            ).fetchone()
            return self._row_to_turn(dict(trow))

    @staticmethod
    def _row_to_turn(row: Dict[str, Any]) -> TurnRecord:
        flags_raw = row.get("prompt_injection_flags_json") or row.get("prompt_injection_flags") or "[]"
        flags = json.loads(flags_raw) if isinstance(flags_raw, str) else list(flags_raw)

        pd_raw = row.get("planner_decision_json") or "{}"
        pd_dict = json.loads(pd_raw) if isinstance(pd_raw, str) else (pd_raw or {})
        planner = PlannerDecision.model_validate(pd_dict) if pd_dict.get("action") else None

        tel_raw = row.get("llm_telemetry_json") or "{}"
        tel_dict = json.loads(tel_raw) if isinstance(tel_raw, str) else (tel_raw or {})
        telemetry = LLMTelemetry.model_validate(tel_dict) if tel_dict.get("provider") else None

        pin_raw = row.get("map_pin_json") or "{}"
        pin_dict = json.loads(pin_raw) if isinstance(pin_raw, str) else (pin_raw or {})
        parsed_pins: List[MapPinData] = []
        if isinstance(pin_dict, dict):
            if isinstance(pin_dict.get("pins"), list):
                for p_item in pin_dict["pins"]:
                    if isinstance(p_item, dict) and "lat" in p_item and "lng" in p_item:
                        parsed_pins.append(MapPinData.model_validate(p_item))
            elif "lat" in pin_dict and "lng" in pin_dict:
                parsed_pins.append(MapPinData.model_validate(pin_dict))
        map_pin = parsed_pins[0] if parsed_pins else None

        return TurnRecord(
            turn_id=str(row["turn_id"]),
            session_id=str(row["session_id"]),
            turn_seq=int(row["turn_seq"]),
            role=row["role"],
            client_turn_id=str(row["client_turn_id"]),
            topic_code=str(row["topic_code"]),
            slot_focus=row.get("slot_focus"),
            input_modality=InputModality(row.get("input_modality") or "TEXT"),
            raw_text=str(row["raw_text"]),
            scrubbed_text=str(row["scrubbed_text"]),
            pii_masked=bool(row.get("pii_masked")),
            prompt_injection_flags=flags,
            map_pin=map_pin,
            map_pins=parsed_pins,
            planner_decision=planner,
            llm_telemetry=telemetry,
            created_at=str(row["created_at"]),
        )

    # -------------------------------------------------------------------------
    # Extracted Episodes
    # -------------------------------------------------------------------------
    def replace_session_episodes(
        self, session_id: str, episodes: List[ExtractedEpisodeRecord]
    ) -> List[ExtractedEpisodeRecord]:
        def _pack_conditions(ep: ExtractedEpisodeRecord) -> Dict[str, Any]:
            cond = dict(ep.conditions or {})
            if ep.lat is not None and ep.lng is not None:
                cond["_geo_lat"] = ep.lat
                cond["_geo_lng"] = ep.lng
                cond["_geo_pin_source"] = ep.pin_source or ""
            return cond

        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                conn.execute(
                    "DELETE FROM public.extracted_episodes WHERE session_id = %s", (session_id,)
                )
                for ep in episodes:
                    conn.execute(
                        """
                        INSERT INTO public.extracted_episodes (
                            episode_id, session_id, episode_index, topic_code,
                            source_turn_ids, self_contained_voice_text, raw_quotes_json,
                            candidate_place_id, candidate_place_name, place_confidence,
                            place_vernacular_text, experience_type, fact_voice_type,
                            sentiment, emotions_json, conditions_json, behaviors_json,
                            needs_json, variation_signals_json, created_at
                        ) VALUES (
                            %s, %s, %s, %s, %s::jsonb, %s, %s::jsonb, %s, %s, %s,
                            %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb, now()
                        )
                        """,
                        (
                            ep.episode_id,
                            session_id,
                            ep.episode_index,
                            ep.topic_code,
                            json.dumps(ep.source_turn_ids, ensure_ascii=False),
                            ep.self_contained_voice_text,
                            json.dumps(ep.raw_quotes, ensure_ascii=False),
                            ep.candidate_place_id,
                            ep.candidate_place_name,
                            ep.place_confidence,
                            ep.place_vernacular_text,
                            ep.experience_type,
                            ep.fact_voice_type,
                            ep.sentiment,
                            json.dumps(ep.emotions, ensure_ascii=False),
                            json.dumps(_pack_conditions(ep), ensure_ascii=False),
                            json.dumps(ep.behaviors, ensure_ascii=False),
                            json.dumps(ep.needs, ensure_ascii=False),
                            json.dumps(ep.variation_signals, ensure_ascii=False),
                        ),
                    )
                conn.commit()
            return self.list_episodes(session_id)

        with self._lock, self._connect_sqlite() as conn:
            conn.execute("DELETE FROM extracted_episodes WHERE session_id = ?", (session_id,))
            for ep in episodes:
                conn.execute(
                    """
                    INSERT INTO extracted_episodes (
                        episode_id, session_id, episode_index, topic_code,
                        source_turn_ids_json, self_contained_voice_text, raw_quotes_json,
                        candidate_place_id, candidate_place_name, place_confidence,
                        place_vernacular_text, experience_type, fact_voice_type,
                        sentiment, emotions_json, conditions_json, behaviors_json,
                        needs_json, variation_signals_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ep.episode_id,
                        session_id,
                        ep.episode_index,
                        ep.topic_code,
                        json.dumps(ep.source_turn_ids, ensure_ascii=False),
                        ep.self_contained_voice_text,
                        json.dumps(ep.raw_quotes, ensure_ascii=False),
                        ep.candidate_place_id,
                        ep.candidate_place_name,
                        ep.place_confidence,
                        ep.place_vernacular_text,
                        ep.experience_type,
                        ep.fact_voice_type,
                        ep.sentiment,
                        json.dumps(ep.emotions, ensure_ascii=False),
                        json.dumps(_pack_conditions(ep), ensure_ascii=False),
                        json.dumps(ep.behaviors, ensure_ascii=False),
                        json.dumps(ep.needs, ensure_ascii=False),
                        json.dumps(ep.variation_signals, ensure_ascii=False),
                        ep.created_at,
                    ),
                )
        return self.list_episodes(session_id)

    def list_episodes(self, session_id: str) -> List[ExtractedEpisodeRecord]:
        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                rows = conn.execute(
                    "SELECT * FROM public.extracted_episodes WHERE session_id = %s ORDER BY episode_index ASC",
                    (session_id,),
                ).fetchall()
                return [self._row_to_episode(dict(r)) for r in rows]

        with self._lock, self._connect_sqlite() as conn:
            rows = conn.execute(
                "SELECT * FROM extracted_episodes WHERE session_id = ? ORDER BY episode_index ASC",
                (session_id,),
            ).fetchall()
            return [self._row_to_episode(dict(r)) for r in rows]

    @staticmethod
    def _row_to_episode(row: Dict[str, Any]) -> ExtractedEpisodeRecord:
        def _j(val: Any, default: Any) -> Any:
            if val is None:
                return default
            return json.loads(val) if isinstance(val, str) else val

        raw_cond = dict(_j(row.get("conditions_json"), {}) or {})
        geo_lat = raw_cond.pop("_geo_lat", None)
        geo_lng = raw_cond.pop("_geo_lng", None)
        geo_src = str(raw_cond.pop("_geo_pin_source", "") or "")

        return ExtractedEpisodeRecord(
            episode_id=str(row["episode_id"]),
            session_id=str(row["session_id"]),
            episode_index=int(row["episode_index"]),
            topic_code=str(row["topic_code"]),
            source_turn_ids=_j(row.get("source_turn_ids_json") or row.get("source_turn_ids"), []),
            self_contained_voice_text=str(row["self_contained_voice_text"]),
            raw_quotes=_j(row.get("raw_quotes_json"), []),
            candidate_place_id=row.get("candidate_place_id"),
            candidate_place_name=row.get("candidate_place_name"),
            place_confidence=row.get("place_confidence") or "UNKNOWN",
            place_vernacular_text=str(row.get("place_vernacular_text") or ""),
            lat=(float(geo_lat) if geo_lat is not None else None),
            lng=(float(geo_lng) if geo_lng is not None else None),
            pin_source=geo_src,
            experience_type=row.get("experience_type") or "DIRECT_EXPERIENCE",
            fact_voice_type=row.get("fact_voice_type") or "VOICE",
            sentiment=row.get("sentiment") or "NEUTRAL",
            emotions=_j(row.get("emotions_json"), []),
            conditions=raw_cond,
            behaviors=_j(row.get("behaviors_json"), []),
            needs=_j(row.get("needs_json"), []),
            variation_signals=_j(row.get("variation_signals_json"), []),
            created_at=str(row["created_at"]),
        )

    # -------------------------------------------------------------------------
    # Isolated Reward Vault (Write-Only Diode: Never exposes contact PII!)
    # -------------------------------------------------------------------------
    @staticmethod
    def reward_email_hash(contact_email: str) -> str:
        """メールアドレスを正規化（前後空白除去・小文字化）し、Vault鍵で HMAC-SHA256 した値（元のアドレスには戻せない）."""
        norm = (contact_email or "").strip().lower()
        key = (settings.REWARD_VAULT_ENCRYPTION_KEY or "").encode("utf-8")
        return hmac.new(key, norm.encode("utf-8"), hashlib.sha256).hexdigest()

    def reserve_reward_email(self, campaign_id: str, contact_email: str, session_id: str) -> Optional[str]:
        """謝礼のメールアドレスを、このセッション用に先に押さえる（1つのメールアドレスにつき1キャンペーン1回まで）.

        INSERT ... ON CONFLICT DO NOTHING で原子的に登録する。すでに別のセッションが使っていれば、その session_id を返す。
        このセッション自身の登録（入力し直し）なら None。エラーは握りつぶさずにそのまま上げる（12/9 監査）。
        """
        email_hash = self.reward_email_hash(contact_email)
        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                conn.execute(
                    "INSERT INTO public.reward_email_index (campaign_id, email_hash, session_id, created_at) "
                    "VALUES (%s, %s, %s::uuid, now()) ON CONFLICT (campaign_id, email_hash) DO NOTHING",
                    (campaign_id, email_hash, session_id),
                )
                row = conn.execute(
                    "SELECT session_id::text AS session_id FROM public.reward_email_index "
                    "WHERE campaign_id = %s AND email_hash = %s",
                    (campaign_id, email_hash),
                ).fetchone()
                conn.commit()
            owner = str(dict(row)["session_id"]) if row else session_id
            return None if owner == session_id else owner
        with self._lock, self._connect_vault_sqlite() as vconn:
            vconn.execute(
                "INSERT OR IGNORE INTO reward_email_index (campaign_id, email_hash, session_id, created_at) VALUES (?, ?, ?, ?)",
                (campaign_id, email_hash, session_id, utc_now_iso()),
            )
            row = vconn.execute(
                "SELECT session_id FROM reward_email_index WHERE campaign_id = ? AND email_hash = ?",
                (campaign_id, email_hash),
            ).fetchone()
        owner = str(row["session_id"]) if row else session_id
        return None if owner == session_id else owner

    def submit_isolated_reward_claim(
        self,
        session_id: str,
        campaign_id: str,
        anonymous_respondent_id: str,
        contact_email: str,
        delivery_note: str,
        reward_tier: str,
        reward_amount_yen: int,
    ) -> str:
        """謝礼連絡先を物理隔離された Vault へ暗号化保存し、不透明な受領IDのみを返す."""
        key = settings.REWARD_VAULT_ENCRYPTION_KEY
        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                row = conn.execute(
                    "SELECT public.submit_isolated_reward_claim(%s::uuid, %s, %s, %s, %s, %s, %s, %s) AS claim_id",
                    (
                        session_id,
                        campaign_id,
                        anonymous_respondent_id,
                        contact_email,
                        delivery_note,
                        reward_tier,
                        reward_amount_yen,
                        key,
                    ),
                ).fetchone()
                conn.commit()
                return str(row["claim_id"])

        claim_id = f"VCLAIM-{uuid.uuid4().hex[:12].upper()}"
        contact_cipher = _encrypt_local_vault_bytes(contact_email, key)
        note_cipher = _encrypt_local_vault_bytes(delivery_note, key)
        now = utc_now_iso()

        with self._lock, self._connect_vault_sqlite() as vconn:
            existing = vconn.execute(
                "SELECT claim_id FROM reward_claims WHERE session_id = ?", (session_id,)
            ).fetchone()
            if existing:
                claim_id = str(existing["claim_id"])
                vconn.execute(
                    """
                    UPDATE reward_claims
                    SET contact_cipher = ?, delivery_note_cipher = ?, reward_tier = ?, reward_amount_yen = ?
                    WHERE session_id = ?
                    """,
                    (contact_cipher, note_cipher, reward_tier, reward_amount_yen, session_id),
                )
            else:
                vconn.execute(
                    """
                    INSERT INTO reward_claims (
                        claim_id, session_id, campaign_id, anonymous_respondent_id,
                        contact_cipher, delivery_note_cipher, reward_tier, reward_amount_yen, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        claim_id,
                        session_id,
                        campaign_id,
                        anonymous_respondent_id,
                        contact_cipher,
                        note_cipher,
                        reward_tier,
                        reward_amount_yen,
                        now,
                    ),
                )
        return claim_id

    def verify_main_db_contains_no_plain_email(self, needle_email: str) -> bool:
        """監査・テスト用: 業務DB内の全テーブルに生メールアドレスが存在しないことを検証する."""
        if self.backend_mode != "sqlite":
            return True
        with self._lock, self._connect_sqlite() as conn:
            for table in (
                "interview_sessions",
                "respondent_profiles",
                "interview_turns",
                "extracted_episodes",
                "intake_outbox",
            ):
                rows = conn.execute(f"SELECT * FROM {table}").fetchall()
                for r in rows:
                    serialized = json.dumps(dict(r), ensure_ascii=False)
                    if needle_email in serialized:
                        return False
        return True

    # -------------------------------------------------------------------------
    # Employee QA Flags & Outbox
    # -------------------------------------------------------------------------
    def add_turn_flag(
        self,
        session_id: str,
        turn_id: str,
        reviewer_name: str,
        issue_tags: List[str],
        severity: str,
        comment_text: str,
    ) -> TurnFlagRecord:
        flag_id = str(uuid.uuid4())
        now = utc_now_iso()
        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                conn.execute(
                    """
                    INSERT INTO public.turn_evaluation_flags (
                        flag_id, session_id, turn_id, reviewer_name, issue_tags, severity, comment_text, created_at
                    ) VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s, now())
                    """,
                    (
                        flag_id,
                        session_id,
                        turn_id,
                        reviewer_name,
                        json.dumps(issue_tags, ensure_ascii=False),
                        severity,
                        comment_text,
                    ),
                )
                conn.commit()
        else:
            with self._lock, self._connect_sqlite() as conn:
                conn.execute(
                    """
                    INSERT INTO turn_evaluation_flags (
                        flag_id, session_id, turn_id, reviewer_name, issue_tags_json, severity, comment_text, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        flag_id,
                        session_id,
                        turn_id,
                        reviewer_name,
                        json.dumps(issue_tags, ensure_ascii=False),
                        severity,
                        comment_text,
                        now,
                    ),
                )
        return TurnFlagRecord(
            flag_id=flag_id,
            session_id=session_id,
            turn_id=turn_id,
            reviewer_name=reviewer_name,
            issue_tags=issue_tags,
            severity=severity,
            comment_text=comment_text,
            created_at=now,
        )

    def list_turn_flags(self, campaign_id: Optional[str] = None) -> List[Dict[str, Any]]:
        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                rows = conn.execute(
                    """
                    SELECT f.*, t.turn_seq, t.topic_code, t.slot_focus, t.scrubbed_text AS question_text,
                           s.campaign_id, s.persona_code, s.anonymous_respondent_id
                    FROM public.turn_evaluation_flags f
                    JOIN public.interview_turns t ON t.turn_id = f.turn_id
                    JOIN public.interview_sessions s ON s.session_id = f.session_id
                    WHERE (%s::text IS NULL OR s.campaign_id = %s::text)
                    ORDER BY f.created_at DESC
                    """,
                    (campaign_id, campaign_id),
                ).fetchall()
                return [dict(r) for r in rows]

        with self._lock, self._connect_sqlite() as conn:
            rows = conn.execute(
                """
                SELECT f.*, t.turn_seq, t.topic_code, t.slot_focus, t.scrubbed_text AS question_text,
                       s.campaign_id, s.persona_code, s.anonymous_respondent_id
                FROM turn_evaluation_flags f
                JOIN interview_turns t ON t.turn_id = f.turn_id
                JOIN interview_sessions s ON s.session_id = f.session_id
                WHERE (? IS NULL OR s.campaign_id = ?)
                ORDER BY f.created_at DESC
                """,
                (campaign_id, campaign_id),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["issue_tags"] = json.loads(d.pop("issue_tags_json", "[]"))
                out.append(d)
            return out

    def upsert_outbox(
        self, session_id: str, idempotency_key: str, target_endpoint: str, payload: Dict[str, Any]
    ) -> OutboxRecord:
        now = utc_now_iso()
        outbox_id = str(uuid.uuid4())
        payload_str = json.dumps(payload, ensure_ascii=False)

        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                row = conn.execute(
                    """
                    INSERT INTO public.intake_outbox (
                        outbox_id, session_id, idempotency_key, target_endpoint, payload_json,
                        sync_status, next_retry_at, created_at, updated_at
                    ) VALUES (%s, %s, %s, %s, %s::jsonb, 'PENDING', now(), now(), now())
                    ON CONFLICT (session_id) DO UPDATE SET
                        payload_json = EXCLUDED.payload_json,
                        target_endpoint = EXCLUDED.target_endpoint,
                        updated_at = now()
                    RETURNING *
                    """,
                    (outbox_id, session_id, idempotency_key, target_endpoint, payload_str),
                ).fetchone()
                conn.commit()
                return self._row_to_outbox(dict(row))

        with self._lock, self._connect_sqlite() as conn:
            existing = conn.execute(
                "SELECT * FROM intake_outbox WHERE session_id = ?", (session_id,)
            ).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE intake_outbox
                    SET payload_json = ?, target_endpoint = ?, updated_at = ?
                    WHERE session_id = ?
                    """,
                    (payload_str, target_endpoint, now, session_id),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO intake_outbox (
                        outbox_id, session_id, idempotency_key, target_endpoint, payload_json,
                        sync_status, attempt_count, next_retry_at, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 'PENDING', 0, ?, ?, ?)
                    """,
                    (outbox_id, session_id, idempotency_key, target_endpoint, payload_str, now, now, now),
                )
            row = conn.execute(
                "SELECT * FROM intake_outbox WHERE session_id = ?", (session_id,)
            ).fetchone()
            return self._row_to_outbox(dict(row))

    def get_outbox_with_payload(self, session_id: str) -> Optional[Tuple[OutboxRecord, Dict[str, Any]]]:
        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                row = conn.execute(
                    "SELECT * FROM public.intake_outbox WHERE session_id = %s", (session_id,)
                ).fetchone()
                if not row:
                    return None
                d = dict(row)
                payload = d["payload_json"] if isinstance(d["payload_json"], dict) else json.loads(d["payload_json"])
                return self._row_to_outbox(d), payload

        with self._lock, self._connect_sqlite() as conn:
            row = conn.execute(
                "SELECT * FROM intake_outbox WHERE session_id = ?", (session_id,)
            ).fetchone()
            if not row:
                return None
            d = dict(row)
            payload = json.loads(d["payload_json"])
            return self._row_to_outbox(d), payload

    def update_outbox_status(
        self,
        session_id: str,
        sync_status: str,
        attempt_count: int,
        remote_session_id: Optional[str] = None,
        last_http_status: Optional[int] = None,
        last_error_code: Optional[str] = None,
        synced_at: Optional[str] = None,
    ) -> OutboxRecord:
        now = utc_now_iso()
        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                row = conn.execute(
                    """
                    UPDATE public.intake_outbox
                    SET sync_status = %s,
                        attempt_count = %s,
                        remote_session_id = COALESCE(%s, remote_session_id),
                        last_http_status = %s,
                        last_error_code = %s,
                        synced_at = COALESCE(%s::timestamptz, synced_at),
                        updated_at = now()
                    WHERE session_id = %s
                    RETURNING *
                    """,
                    (
                        sync_status,
                        attempt_count,
                        remote_session_id,
                        last_http_status,
                        last_error_code,
                        synced_at,
                        session_id,
                    ),
                ).fetchone()
                conn.commit()
                return self._row_to_outbox(dict(row))

        with self._lock, self._connect_sqlite() as conn:
            conn.execute(
                """
                UPDATE intake_outbox
                SET sync_status = ?,
                    attempt_count = ?,
                    remote_session_id = COALESCE(?, remote_session_id),
                    last_http_status = ?,
                    last_error_code = ?,
                    synced_at = COALESCE(?, synced_at),
                    updated_at = ?
                WHERE session_id = ?
                """,
                (
                    sync_status,
                    attempt_count,
                    remote_session_id,
                    last_http_status,
                    last_error_code,
                    synced_at,
                    now,
                    session_id,
                ),
            )
            row = conn.execute(
                "SELECT * FROM intake_outbox WHERE session_id = ?", (session_id,)
            ).fetchone()
            return self._row_to_outbox(dict(row))

    # -------------------------------------------------------------------------
    # 本番の定期処理（Vercel Cron）用（12/9）
    # -------------------------------------------------------------------------
    _IN_PROGRESS_STATES = (
        "CONSENTED", "PROFILING", "INTERVIEWING", "BONUS_OFFERED", "BONUS_INTERVIEWING", "WRAPPING_UP", "PAUSED",
    )

    def list_sessions_needing_sheet_export(self, incomplete_cutoff_iso: str, limit: int = 20) -> List[Dict[str, Any]]:
        """スプレッドシートへ書き出す必要があるセッション（社員テストは除く）.

        - 完了したのに「完了」として書き出していないもの
        - 最後の操作から一定時間たった途中のもの（未書き出し、または前回の書き出し後に回答が増えたもの）
        """
        done = "','".join(self._COMPLETED_STATES)
        prog = "','".join(self._IN_PROGRESS_STATES)
        if self.backend_mode == "postgres":
            sql = (
                "SELECT s.session_id::text AS session_id, s.state, s.respondent_turn_count, "
                "COALESCE(e.exported_status, 'NONE') AS exported_status, COALESCE(e.exported_turn_count, 0) AS exported_turn_count, "
                "COALESCE(e.attempt_count, 0) AS attempt_count "
                "FROM public.interview_sessions s LEFT JOIN public.sheet_exports e ON e.session_id = s.session_id "
                "WHERE s.campaign_id LIKE 'CAMP-%%-SPOT%%' AND NOT s.is_employee_simulation AND COALESCE(e.attempt_count, 0) < 8 "
                f"AND {_PG_NOT_DISQUALIFIED} AND ("
                f"(s.state IN ('{done}') AND COALESCE(e.exported_status, 'NONE') <> 'COMPLETED') OR "
                f"(s.state IN ('{prog}') AND s.respondent_turn_count > 0 AND s.last_active_at < %s::timestamptz "
                "AND (COALESCE(e.exported_status, 'NONE') = 'NONE' OR s.respondent_turn_count > COALESCE(e.exported_turn_count, 0)))"
                ") ORDER BY s.last_active_at ASC LIMIT %s"
            )
            with self._connect_postgres() as conn:
                rows = conn.execute(sql, (incomplete_cutoff_iso, limit)).fetchall()
                return [dict(r) for r in rows]
        sql = (
            "SELECT s.session_id AS session_id, s.state, s.respondent_turn_count, "
            "COALESCE(e.exported_status, 'NONE') AS exported_status, COALESCE(e.exported_turn_count, 0) AS exported_turn_count, "
            "COALESCE(e.attempt_count, 0) AS attempt_count "
            "FROM interview_sessions s LEFT JOIN sheet_exports e ON e.session_id = s.session_id "
            "WHERE s.campaign_id LIKE 'CAMP-%-SPOT%' AND COALESCE(s.is_employee_simulation, 0) = 0 AND COALESCE(e.attempt_count, 0) < 8 "
            f"AND {_LITE_NOT_DISQUALIFIED} AND ("
            f"(s.state IN ('{done}') AND COALESCE(e.exported_status, 'NONE') <> 'COMPLETED') OR "
            f"(s.state IN ('{prog}') AND s.respondent_turn_count > 0 AND s.last_active_at < ? "
            "AND (COALESCE(e.exported_status, 'NONE') = 'NONE' OR s.respondent_turn_count > COALESCE(e.exported_turn_count, 0)))"
            ") ORDER BY s.last_active_at ASC LIMIT ?"
        )
        with self._lock, self._connect_sqlite() as conn:
            rows = conn.execute(sql, (incomplete_cutoff_iso, limit)).fetchall()
            return [dict(r) for r in rows]

    def record_sheet_export(
        self,
        session_id: str,
        exported_status: Optional[str],
        exported_turn_count: int,
        error_code: Optional[str] = None,
    ) -> None:
        """書き出しの結果を記録する。失敗時（exported_status=None）は試行回数だけ増やす."""
        now = utc_now_iso()
        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                if exported_status:
                    conn.execute(
                        "INSERT INTO public.sheet_exports (session_id, exported_status, exported_turn_count, attempt_count, last_error_code, exported_at, updated_at) "
                        "VALUES (%s::uuid, %s, %s, 0, NULL, now(), now()) ON CONFLICT (session_id) DO UPDATE SET "
                        "exported_status = EXCLUDED.exported_status, exported_turn_count = EXCLUDED.exported_turn_count, "
                        "attempt_count = 0, last_error_code = NULL, exported_at = now(), updated_at = now()",
                        (session_id, exported_status, exported_turn_count),
                    )
                else:
                    conn.execute(
                        "INSERT INTO public.sheet_exports (session_id, exported_status, attempt_count, last_error_code, updated_at) "
                        "VALUES (%s::uuid, 'NONE', 1, %s, now()) ON CONFLICT (session_id) DO UPDATE SET "
                        "attempt_count = public.sheet_exports.attempt_count + 1, last_error_code = EXCLUDED.last_error_code, updated_at = now()",
                        (session_id, error_code),
                    )
                conn.commit()
            return
        with self._lock, self._connect_sqlite() as conn:
            if exported_status:
                conn.execute(
                    "INSERT INTO sheet_exports (session_id, exported_status, exported_turn_count, attempt_count, last_error_code, exported_at, updated_at) "
                    "VALUES (?, ?, ?, 0, NULL, ?, ?) ON CONFLICT(session_id) DO UPDATE SET "
                    "exported_status = excluded.exported_status, exported_turn_count = excluded.exported_turn_count, "
                    "attempt_count = 0, last_error_code = NULL, exported_at = excluded.exported_at, updated_at = excluded.updated_at",
                    (session_id, exported_status, exported_turn_count, now, now),
                )
            else:
                conn.execute(
                    "INSERT INTO sheet_exports (session_id, exported_status, attempt_count, last_error_code, updated_at) "
                    "VALUES (?, 'NONE', 1, ?, ?) ON CONFLICT(session_id) DO UPDATE SET "
                    "attempt_count = sheet_exports.attempt_count + 1, last_error_code = excluded.last_error_code, updated_at = excluded.updated_at",
                    (session_id, error_code, now),
                )

    def mark_sheet_export_stale(self, session_id: str) -> None:
        """謝礼・追加面談の申込で内容が変わったので、次の定期処理でシートを書き直させる."""
        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                conn.execute(
                    "UPDATE public.sheet_exports SET exported_status = 'NONE', attempt_count = 0, updated_at = now() "
                    "WHERE session_id = %s::uuid",
                    (session_id,),
                )
                conn.commit()
            return
        with self._lock, self._connect_sqlite() as conn:
            conn.execute(
                "UPDATE sheet_exports SET exported_status = 'NONE', attempt_count = 0, updated_at = ? WHERE session_id = ?",
                (utc_now_iso(), session_id),
            )

    def list_outbox_ready_for_dispatch(self, limit: int = 10) -> List[str]:
        """本体へ送る準備ができている（未送信・再送待ちの）セッションID."""
        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                rows = conn.execute(
                    "SELECT o.session_id::text AS session_id FROM public.intake_outbox o "
                    "JOIN public.interview_sessions s ON s.session_id = o.session_id "
                    "WHERE s.campaign_id LIKE 'CAMP-%%-SPOT%%' AND o.sync_status IN ('PENDING','FAILED_RETRYABLE') AND o.attempt_count < 8 "
                    f"AND NOT s.is_employee_simulation AND {_PG_NOT_DISQUALIFIED} "
                    "ORDER BY o.updated_at ASC LIMIT %s",
                    (limit,),
                ).fetchall()
                return [str(dict(r)["session_id"]) for r in rows]
        with self._lock, self._connect_sqlite() as conn:
            rows = conn.execute(
                "SELECT o.session_id AS session_id FROM intake_outbox o "
                "JOIN interview_sessions s ON s.session_id = o.session_id "
                "WHERE s.campaign_id LIKE 'CAMP-%-SPOT%' AND o.sync_status IN ('PENDING','FAILED_RETRYABLE') AND o.attempt_count < 8 "
                f"AND COALESCE(s.is_employee_simulation, 0) = 0 AND {_LITE_NOT_DISQUALIFIED} "
                "ORDER BY o.updated_at ASC LIMIT ?",
                (limit,),
            ).fetchall()
            return [str(r["session_id"]) for r in rows]

    def list_completed_sessions_without_outbox(self, limit: int = 10) -> List[str]:
        """完了したのに本体への送信待ちに登録されていないセッション（社員テストは除く）."""
        done = "','".join(self._COMPLETED_STATES)
        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                rows = conn.execute(
                    "SELECT s.session_id::text AS session_id FROM public.interview_sessions s "
                    "LEFT JOIN public.intake_outbox o ON o.session_id = s.session_id "
                    f"WHERE s.campaign_id LIKE 'CAMP-%%-SPOT%%' AND o.session_id IS NULL AND NOT s.is_employee_simulation AND s.state IN ('{done}') "
                    f"AND {_PG_NOT_DISQUALIFIED} "
                    "ORDER BY s.last_active_at ASC LIMIT %s",
                    (limit,),
                ).fetchall()
                return [str(dict(r)["session_id"]) for r in rows]
        with self._lock, self._connect_sqlite() as conn:
            rows = conn.execute(
                "SELECT s.session_id AS session_id FROM interview_sessions s "
                "LEFT JOIN intake_outbox o ON o.session_id = s.session_id "
                f"WHERE s.campaign_id LIKE 'CAMP-%-SPOT%' AND o.session_id IS NULL AND COALESCE(s.is_employee_simulation, 0) = 0 AND s.state IN ('{done}') "
                f"AND {_LITE_NOT_DISQUALIFIED} "
                "ORDER BY s.last_active_at ASC LIMIT ?",
                (limit,),
            ).fetchall()
            return [str(r["session_id"]) for r in rows]

    def list_outbox(self, limit: int = 50) -> List[OutboxRecord]:
        if self.backend_mode == "postgres":
            with self._connect_postgres() as conn:
                rows = conn.execute(
                    "SELECT * FROM public.intake_outbox ORDER BY updated_at DESC LIMIT %s", (limit,)
                ).fetchall()
                return [self._row_to_outbox(dict(r)) for r in rows]

        with self._lock, self._connect_sqlite() as conn:
            rows = conn.execute(
                "SELECT * FROM intake_outbox ORDER BY updated_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [self._row_to_outbox(dict(r)) for r in rows]

    @staticmethod
    def _row_to_outbox(row: Dict[str, Any]) -> OutboxRecord:
        return OutboxRecord(
            outbox_id=str(row["outbox_id"]),
            session_id=str(row["session_id"]),
            idempotency_key=str(row["idempotency_key"]),
            target_endpoint=str(row["target_endpoint"]),
            sync_status=str(row["sync_status"]),
            attempt_count=int(row["attempt_count"]),
            remote_session_id=row.get("remote_session_id"),
            last_http_status=row.get("last_http_status"),
            last_error_code=row.get("last_error_code"),
            synced_at=str(row["synced_at"]) if row.get("synced_at") else None,
            created_at=str(row["created_at"]),
        )


repository = InterviewRepository()
