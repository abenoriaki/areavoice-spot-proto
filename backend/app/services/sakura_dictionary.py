"""さくら環境調査システム（CHOSA-APP）から地域辞書を取り込む（読み取り専用）.

Ver.1（Areavoice-anti）と同じ「さくらブリッジ」（sakura_bridge/areavoice_bridge.php）の
action=export が返す JSON の `places`（採用周辺施設・駅）を取得し、このアプリの
地域辞書（AreaPlaceBriefItem）に変換して、アプリ内蔵の61件と合わせて使う。

- 接続先・トークンは環境変数だけで設定する（コードに秘密情報を書かない）
    SAKURA_BRIDGE_SOURCE_URL  例: https://<さくらのドメイン>/areavoice_bridge/areavoice_bridge.php?action=export&project_id=123
    SAKURA_BRIDGE_TOKEN       ブリッジの BRIDGE_SECRET_TOKEN と同じ値（X-Bridge-Token ヘッダーで送る）
    SAKURA_BRIDGE_BASIC_USER / SAKURA_BRIDGE_BASIC_PASS  （ベーシック認証がある場合のみ）
    SAKURA_DICTIONARY_TTL_SEC 取り直す間隔（秒）。既定 1800（30分）
- 取得はメモリ上にキャッシュするだけで、データベースには書き込まない（マイグレーション不要）
- さくらに繋がらないときは、前回取れたデータ → それも無ければ内蔵の61件だけで動く
"""

from __future__ import annotations

import logging
import math
import os
import re
import threading
import time
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

import json
from functools import lru_cache
from pathlib import Path

import httpx

from app.schemas.interview import AreaPlaceBriefItem

logger = logging.getLogger(__name__)

_DEFAULT_TTL_SEC = 1800
_FETCH_TIMEOUT_SEC = 8.0
_FAILURE_RETRY_SEC = 120  # 失敗したあと、すぐに何度も取りにいかない

# 店名の先頭にあれば「チェーン名」とみなすもの（内蔵辞書の brand_group に加えて使う）
_EXTRA_BRANDS = [
    "マルエツプチ", "マルエツ", "まいばすけっと", "オーケー", "ライフ", "西友", "東急ストア", "成城石井",
    "ベニースーパー", "サミット", "イトーヨーカドー", "ダイエー", "ビッグ・エー", "ビッグエー", "業務スーパー",
    "ローソン", "セブンイレブン", "セブン-イレブン", "ファミリーマート", "ミニストップ",
    "マツモトキヨシ", "ココカラファイン", "ウエルシア", "サンドラッグ", "トモズ", "スギ薬局", "ツルハドラッグ",
    "マクドナルド", "サイゼリヤ", "ガスト", "デニーズ", "ジョナサン", "スターバックス", "ドトール",
    "タリーズコーヒー", "コメダ珈琲店", "富士そば", "松屋", "吉野家", "すき家", "ドン・キホーテ", "ダイソー",
    "セリア", "キャンドゥ", "無印良品", "ユニクロ", "しまむら", "ゆうちょ銀行", "郵便局",
]

# さくら側カテゴリ（Ver.1 の標準カテゴリ）→ このアプリの辞書カテゴリ
_CATEGORY_MAP = {
    "交通・公共空間": "交通・駅ビル",
    "自然・公園": "公園・子育て",
    "教育・子育て": "教育・学校",
    "商業・飲食": "商業・店舗",
    "医療・福祉": "医療・病院",
    "公共・生活利便": "公共施設・生活利便",
}


class _Cache:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.places: List[AreaPlaceBriefItem] = []
        self.fetched_at: float = 0.0
        self.last_attempt_at: float = 0.0
        self.last_error: str = ""
        self.source_project: str = ""
        self.raw_count: int = 0


_cache = _Cache()


def _env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def is_configured() -> bool:
    return bool(_env("SAKURA_BRIDGE_SOURCE_URL"))


def _ttl_sec() -> int:
    try:
        return max(60, int(_env("SAKURA_DICTIONARY_TTL_SEC") or _DEFAULT_TTL_SEC))
    except ValueError:
        return _DEFAULT_TTL_SEC


def _validated_source_url() -> str:
    """https のみ許可し、action=export を付ける（案件一覧 action=list は辞書にならない）."""
    raw = _env("SAKURA_BRIDGE_SOURCE_URL")
    parts = urllib.parse.urlsplit(raw)
    if parts.scheme.lower() != "https" or not parts.hostname:
        raise ValueError("SAKURA_BRIDGE_SOURCE_URL は https:// で始まるURLにしてください。")
    query = dict(urllib.parse.parse_qsl(parts.query, keep_blank_values=True))
    query.pop("token", None)  # トークンはURLに載せず、ヘッダーで送る
    if query.get("action") not in ("export", "preview"):
        query["action"] = "export"
    host = parts.hostname if not parts.port else f"{parts.hostname}:{parts.port}"
    return urllib.parse.urlunsplit(("https", host, parts.path, urllib.parse.urlencode(query), ""))


def _headers() -> Dict[str, str]:
    headers = {"Accept": "application/json", "User-Agent": "AreaVoice-SpotEval-SakuraDictionary/1.0"}
    token = _env("SAKURA_BRIDGE_TOKEN")
    if token:
        headers["X-Bridge-Token"] = token
    return headers


def _auth() -> Optional[Tuple[str, str]]:
    user = _env("SAKURA_BRIDGE_BASIC_USER")
    return (user, os.getenv("SAKURA_BRIDGE_BASIC_PASS") or "") if user else None


def _nospace(s: str) -> str:
    return re.sub(r"[\s　]+", "", s or "")


def _split_brand(name: str, brands: List[str]) -> Tuple[str, str]:
    """「マルエツ 梅屋敷店」→（"マルエツ", "梅屋敷店"）。チェーンでなければ（"", ""）."""
    flat = _nospace(name)
    for b in sorted({b for b in brands if b}, key=len, reverse=True):
        nb = _nospace(b)
        if flat.startswith(nb) and len(flat) > len(nb):
            return b, flat[len(nb):]
    return "", ""


def _make_aliases(name: str, brand: str, branch: str) -> List[str]:
    out = [_nospace(name)]
    if brand and branch:
        area = re.sub(r"(駅前|駅)?(店|支店|本店)$", "", branch)
        out.append(f"{brand}{branch}")
        if area and area != branch:
            out.append(f"{area}の{brand}")
            out.append(f"{brand}{area}")
    return [a for a in dict.fromkeys(out) if a and a != name]


def convert_bridge_places(payload: Dict[str, Any], brands: List[str]) -> List[AreaPlaceBriefItem]:
    """ブリッジの export JSON（places）を、このアプリの辞書形式に変換する."""
    items: List[AreaPlaceBriefItem] = []
    for raw in payload.get("places") or []:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or "").strip()
        lat, lng = raw.get("latitude", raw.get("lat")), raw.get("longitude", raw.get("lng"))
        try:
            lat_f, lng_f = float(lat), float(lng)
        except (TypeError, ValueError):
            continue
        if not name or name == "名称未設定施設":
            continue
        brand, branch = _split_brand(name, brands)
        note = str(raw.get("verified_fact_note") or "").strip()
        sub = ""
        m = re.search(r"種別:\s*([^/]+)", note)
        if m:
            sub = m.group(1).strip()
        cat_src = str(raw.get("category") or "").strip()
        category = _CATEGORY_MAP.get(cat_src, cat_src or "生活施設")
        if sub and category in ("商業・店舗", "生活施設"):
            category = sub[:20]
        aliases = [str(a).strip() for a in (raw.get("aliases") or []) if str(a).strip()]
        items.append(
            AreaPlaceBriefItem(
                place_id=str(raw.get("place_id") or f"PLACE-SAKURA-{len(items):04d}")[:60],
                name=name,
                brand_group=brand,
                category=category,
                location_hint=sub or cat_src,
                aliases=list(dict.fromkeys([*aliases, *_make_aliases(name, brand, branch)]))[:8],
                lat=round(lat_f, 6),
                lng=round(lng_f, 6),
                importance_level=str(raw.get("importance_level") or "LEVEL_2"),
                verified_fact_hint=note[:200],
            )
        )
    return items


def _fetch_now(brands: List[str]) -> None:
    _cache.last_attempt_at = time.time()
    try:
        url = _validated_source_url()
        with httpx.Client(timeout=_FETCH_TIMEOUT_SEC, follow_redirects=False) as client:
            res = client.get(url, headers=_headers(), auth=_auth())
        if res.status_code != 200:
            raise RuntimeError(f"さくらブリッジが HTTP {res.status_code} を返しました")
        data = res.json()
        if not isinstance(data, dict) or data.get("success") is False:
            raise RuntimeError(str((data or {}).get("error") or "さくらブリッジの応答が不正です"))
        if "places" not in data:
            raise RuntimeError("places が含まれていません（action=export&project_id=… を確認してください）")
        places = convert_bridge_places(data, brands)
        with _cache.lock:
            _cache.places = places
            _cache.raw_count = len(data.get("places") or [])
            _cache.fetched_at = time.time()
            _cache.last_error = ""
            diag = data.get("bridge_diagnostics") or {}
            _cache.source_project = str(diag.get("sakura_project_name") or (data.get("property_data") or {}).get("name") or "")
        logger.info("sakura dictionary refreshed: %d places", len(places))
    except Exception as exc:  # 繋がらなくてもアンケートは止めない
        msg = str(exc)
        token = _env("SAKURA_BRIDGE_TOKEN")
        if token:
            msg = msg.replace(token, "***")
        _cache.last_error = msg[:300]
        logger.warning("sakura dictionary fetch failed: %s", _cache.last_error)


def _distance_m(a: AreaPlaceBriefItem, b: AreaPlaceBriefItem) -> float:
    if None in (a.lat, a.lng, b.lat, b.lng):
        return 1e9
    r = 6371000.0
    p1, p2 = math.radians(a.lat), math.radians(b.lat)  # type: ignore[arg-type]
    dp, dl = p2 - p1, math.radians(b.lng - a.lng)  # type: ignore[operator]
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def merge_places(base: List[AreaPlaceBriefItem], extra: List[AreaPlaceBriefItem]) -> List[AreaPlaceBriefItem]:
    """内蔵辞書を優先し、さくらの施設のうち同じ場所でないものだけを足す."""
    merged = list(base)
    names = {_nospace(n).lower() for p in base for n in [p.name, *(p.aliases or [])]}
    for p in extra:
        if _nospace(p.name).lower() in names:
            continue
        # 同じチェーンで80m以内（同じ店の別表記）は重複とみなす
        if any(
            q.brand_group and q.brand_group == p.brand_group and _distance_m(p, q) < 80 for q in base
        ):
            continue
        # チェーンでない施設は、ほぼ同じ位置（25m以内）で名前の頭が同じなら重複
        if any(_distance_m(p, q) < 25 and _nospace(p.name)[:3] == _nospace(q.name)[:3] for q in base):
            continue
        merged.append(p)
        names.add(_nospace(p.name).lower())
    return merged


def merge_survey_places(
    base: List[AreaPlaceBriefItem], survey: List[AreaPlaceBriefItem]
) -> List[AreaPlaceBriefItem]:
    """環境調査の施設表を優先して内蔵辞書と合わせる.

    - 同じ名前の施設は施設表のほうを使う（内蔵辞書の呼び方は引き継ぐ）
    - 内蔵辞書の「〇〇・△△周辺」のようなまとめ項目から、施設表にある施設の呼び方を外す
      （「蒲田小」で施設表の「大田区立蒲田小学校」がそのまま決まるようにする）
    """
    if not survey:
        return list(base)
    keys = {_nospace(n).lower() for p in survey for n in [p.name, *(p.aliases or [])]}
    by_name = {_nospace(p.name).lower(): p for p in survey}
    extra_aliases: Dict[str, List[str]] = {}
    kept: List[AreaPlaceBriefItem] = []
    for q in base:
        qn = _nospace(q.name).lower()
        if qn in by_name:
            extra_aliases.setdefault(qn, []).extend(q.aliases or [])
            continue
        trimmed = [a for a in (q.aliases or []) if _nospace(a).lower() not in keys]
        kept.append(q if trimmed == list(q.aliases or []) else q.model_copy(update={"aliases": trimmed}))
    merged_survey = []
    for p in survey:
        add = extra_aliases.get(_nospace(p.name).lower())
        if add:
            p = p.model_copy(update={"aliases": list(dict.fromkeys([*(p.aliases or []), *add]))[:10]})
        merged_survey.append(p)
    return [*kept, *merged_survey]


_SURVEY_FILE = Path(__file__).resolve().parent.parent / "data" / "kamata1_facility_survey.json"


@lru_cache(maxsize=1)
def survey_file_places() -> Tuple[AreaPlaceBriefItem, ...]:
    """環境調査の施設表（蒲田1丁目）から作った辞書データ（app/data/kamata1_facility_survey.json）."""
    try:
        doc = json.loads(_SURVEY_FILE.read_text(encoding="utf-8"))
        return tuple(AreaPlaceBriefItem(**p) for p in doc.get("places") or [])
    except Exception as exc:  # ファイルが壊れていてもアンケートは止めない
        logger.warning("survey dictionary file could not be loaded: %s", exc)
        return tuple()


def effective_known_places(base: List[AreaPlaceBriefItem], force_refresh: bool = False) -> List[AreaPlaceBriefItem]:
    """アンケートで使う地域辞書：内蔵の辞書＋環境調査の施設表＋さくら環境調査の最新施設."""
    base = merge_survey_places(list(base), list(survey_file_places()))
    if not is_configured():
        return base
    brands = list(dict.fromkeys([*(p.brand_group for p in base if p.brand_group), *_EXTRA_BRANDS]))
    now = time.time()
    stale = now - _cache.fetched_at > _ttl_sec()
    can_retry = now - _cache.last_attempt_at > _FAILURE_RETRY_SEC
    if force_refresh or (stale and (can_retry or not _cache.places)):
        if force_refresh or can_retry:
            _fetch_now(brands)
    return merge_places(base, _cache.places)


def status_snapshot() -> Dict[str, Any]:
    return {
        "configured": is_configured(),
        "source_host": urllib.parse.urlsplit(_env("SAKURA_BRIDGE_SOURCE_URL")).hostname or "",
        "token_set": bool(_env("SAKURA_BRIDGE_TOKEN")),
        "fetched_at": _cache.fetched_at or None,
        "last_error": _cache.last_error,
        "source_project": _cache.source_project,
        "raw_places_count": _cache.raw_count,
        "converted_places_count": len(_cache.places),
        "ttl_sec": _ttl_sec(),
    }


def reset_cache_for_tests() -> None:
    global _cache
    _cache = _Cache()
