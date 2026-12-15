"""回答を「本体 Calibration Studio（CS）と同じ形の行」に整える共通処理（12/9）.

スプレッドシート書き出しと、本体 Intake API への送信の両方で使う。
- 1行＝回答者の1回の回答（発言）。地図ピンだけの回答、質問と関係のない回答（聞き直しになったもの）は除く。
- 先頭8列は本体CSの標準列：respondent_id, question_code, raw_text, place_id, time_of_day, day_type, companion, purpose
- 氏名・連絡先・謝礼情報・音声は含めない。
"""

from __future__ import annotations

import datetime
import re
from typing import Any, Dict, List, Optional

from app.core.config import settings
from app.schemas.interview import (
    AreaBrief,
    ExtractedEpisodeRecord,
    RespondentProfileInput,
    TurnRecord,
)
from app.services.planner_and_prompts import V6_OFFTRACK_MARK, _V6_SHORT_LABELS

# 12/9 全経路統合マスター（01_AreaVoice_蒲田_一次情報統合マスター_CS取込用）の日本語見出し 28列（A〜AB列）に合わせる。
# 先頭8列は本体 statements.py の日本語エイリアス（回答者ID・設問コード・回答・地点ID・時間帯・曜日・同行者・目的）と一致。
CS_STANDARD_COLUMNS: List[str] = [
    "回答者ID",
    "設問コード",
    "回答",
    "地点ID",
    "時間帯",
    "曜日",
    "同行者",
    "目的",
]
MANAGEMENT_COLUMNS: List[str] = [
    "取得経路",
    "完了状態",
    "取得日時",
    "テーマ",
    "質問文",
    "場所・店舗名",
    "緯度",
    "経度",
    "年代",
    "性別",
    "世帯構成",
    "居住エリア",
    "居住年数",
    "学区",
    "小学校名",
    "中学校名",
    "追加面談希望",
    "公開同意・利用範囲",
    "備考",
    "セッションID",
    "スポット評価",
    "ポイント種別",
]
SHEET_COLUMNS: List[str] = CS_STANDARD_COLUMNS + MANAGEMENT_COLUMNS
SESSION_ID_COLUMN = "セッションID"

# 区分値 → 統合マスターで使う日本語（対面・オンライン入力と揃える）
_AGE_JA = {"20S": "20代", "30S": "30代", "40S": "40代", "50S": "50代", "60S": "60代", "70_PLUS": "70代以上"}
_GENDER_JA = {"MALE": "男性", "FEMALE": "女性", "OTHER": "その他"}
_HOUSEHOLD_JA = {
    "SINGLE": "単身",
    "COUPLE": "夫婦・パートナー",
    "FAMILY_WITH_CHILDREN": "子育て世帯",
    "MULTIGENERATIONAL": "二世帯・親族同居",
    "OTHER": "その他",
}
_YEARS_JA = {"LT_1": "1年未満", "Y1_3": "1〜3年", "Y3_10": "3〜10年", "GE_10": "10年以上"}
_STATUS_JA = {"COMPLETED": "完了", "INCOMPLETE": "未完了"}

_PURPOSE_BY_TOPIC: Dict[str, str] = {
    "DAILY_ANCHOR": "日常生活",
    "SHOPPING_ERRANDS": "買物",
    "SAFETY_DISASTER": "移動・通過",
    "COMMUTE": "通勤・通学",
    "CHILDCARE_PARKS_DINING": "子育て・外出",
    "SCHOOL_EDUCATION": "学校",
    "LESSONS_CRAM": "習い事",
    "FAMILY_OR_LEISURE": "余暇",
    "MEDICAL_CLINICS": "通院",
    "SEASON_NATURE": "散歩・余暇",
    "CULTURE_NATURE_SPOTS": "余暇・行事",
}

_TIME_WORDS = [
    ("早朝", "朝"), ("朝", "朝"), ("午前", "昼"), ("昼", "昼"), ("日中", "昼"), ("午後", "昼"),
    ("夕方", "夕方"), ("夕暮れ", "夕方"), ("深夜", "夜間"), ("夜", "夜間"),
]
_WEEKDAY_WORDS = ("平日", "通勤", "会社帰り", "仕事帰り")
_HOLIDAY_WORDS = ("休日", "土日", "週末", "土曜", "日曜", "祝日", "休みの日")
_COMPANION_WORDS = [
    ("子ども連れ", ("子ども", "子供", "息子", "娘", "ベビーカー", "子と", "お子さん")),
    ("家族", ("家族", "夫", "妻", "主人", "旦那", "母", "父", "両親")),
    ("友人", ("友達", "友人", "ママ友")),
    ("単身", ("一人で", "ひとりで", "1人で")),
]


def _first_by_position(text: str, pairs: List[tuple]) -> str:
    best_pos, best_val = None, ""
    for word, value in pairs:
        pos = text.find(word)
        if pos >= 0 and (best_pos is None or pos < best_pos):
            best_pos, best_val = pos, value
    return best_val


def infer_context_columns(text: str, topic_code: str) -> Dict[str, str]:
    """発言の言葉から、CSの文脈列（時間帯・曜日・同行者・目的）を推定する（分からなければ空欄）."""
    t = text or ""
    time_of_day = _first_by_position(t, _TIME_WORDS)
    weekday = any(w in t for w in _WEEKDAY_WORDS)
    holiday = any(w in t for w in _HOLIDAY_WORDS)
    day_type = "平日・休日" if (weekday and holiday) else ("平日" if weekday else ("休日" if holiday else ""))
    companion = ""
    for label, words in _COMPANION_WORDS:
        if any(w in t for w in words):
            companion = label
            break
    return {
        "time_of_day": time_of_day,
        "day_type": day_type,
        "companion": companion,
        "purpose": _PURPOSE_BY_TOPIC.get(topic_code, ""),
    }


def core_respondent_id(anonymous_respondent_id: str) -> str:
    """本体の回答者ID形式（R-…）に合わせる."""
    anon = (anonymous_respondent_id or "").strip()
    return anon if anon.startswith("R-") else f"R-{anon}"


def _jst_text(iso_text: Any) -> str:
    raw = str(iso_text or "").strip()
    if not raw:
        return ""
    try:
        dt = datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return raw[:16]
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(datetime.timezone(datetime.timedelta(hours=9))).strftime("%Y/%m/%d %H:%M")


def _first_pin(turn: Optional[TurnRecord]) -> Optional[Dict[str, Any]]:
    if turn is None:
        return None
    pins = list(turn.map_pins or [])
    if not pins and turn.map_pin is not None:
        pins = [turn.map_pin]
    if not pins:
        return None
    p = pins[0]
    return {"name": p.label or "", "lat": p.lat, "lng": p.lng, "names": [x.label for x in pins if x.label]}


def is_pin_only_text(text: str) -> bool:
    return (text or "").strip().startswith("📍")


def build_answer_records(
    turns: List[TurnRecord],
    episodes: List[ExtractedEpisodeRecord],
    area_brief: Optional[AreaBrief] = None,
    include_closing: bool = True,
) -> List[Dict[str, Any]]:
    """回答者の発言ごとに、質問・テーマ・場所の情報をまとめる（ピンだけの回答・脱線の回答・短すぎる一言は除く）.

    include_closing=False のときは「最後のひとこと」（インタビューへの感想）を除く（本体への自動登録用）。
    """
    ordered = sorted(turns, key=lambda t: t.turn_seq)
    known_ids = {p.place_id: p for p in (area_brief.known_places if area_brief else [])}
    records: List[Dict[str, Any]] = []
    for idx, turn in enumerate(ordered):
        if turn.role != "RESPONDENT":
            continue
        text = (turn.scrubbed_text or "").strip()
        if not text or is_pin_only_text(text):
            continue
        if not include_closing and turn.topic_code == "CLOSING":
            continue
        if len(re.sub(r"[\s。、．，・…！？!?ー〜～「」『』（）()]+", "", text)) < 6:
            continue  # 「はい」「特にないです」など、発言として使えない短い一言
        # 直前の質問
        question_turn = next((t for t in reversed(ordered[:idx]) if t.role == "INTERVIEWER"), None)
        # 次のAIの発話が「聞き直し」なら、この回答は質問と関係のない回答
        next_ai = next((t for t in ordered[idx + 1:] if t.role == "INTERVIEWER"), None)
        if next_ai and next_ai.planner_decision and V6_OFFTRACK_MARK in (next_ai.planner_decision.rationale_ja or ""):
            continue
        # 場所：この回答のピン → 直後のピンだけの回答 → この回答を含む抽出エピソードの候補地点
        pin = _first_pin(turn)
        if pin is None:
            nxt_resp = next((t for t in ordered[idx + 1:] if t.role == "RESPONDENT"), None)
            if nxt_resp is not None and is_pin_only_text(nxt_resp.scrubbed_text) and nxt_resp.topic_code == turn.topic_code:
                pin = _first_pin(nxt_resp)
        ep = next((e for e in episodes if turn.turn_id in (e.source_turn_ids or [])), None)
        place_id = ""
        place_name = pin["name"] if pin else ""
        lat = pin["lat"] if pin else None
        lng = pin["lng"] if pin else None
        if ep is not None:
            if ep.candidate_place_id and ep.candidate_place_id in known_ids:
                place_id = ep.candidate_place_id
            if not place_name and ep.candidate_place_name:
                place_name = ep.candidate_place_name
            if lat is None and ep.lat is not None:
                lat, lng = ep.lat, ep.lng
        records.append(
            {
                "turn": turn,
                "question_text": (question_turn.scrubbed_text if question_turn else "").split("\n※")[0].strip(),
                "topic_code": turn.topic_code,
                "answer_text": text,
                "place_id": place_id,
                "place_name": place_name,
                "lat": lat,
                "lng": lng,
            }
        )
    return records


def _as_dict(value: Any) -> Dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            import json

            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


def followup_wish_text(session_raw: Dict[str, Any]) -> str:
    """5,000円の個別面談の希望（希望あり／形式）。連絡先は入れない."""
    rw = _as_dict(session_raw.get("reward_summary_json"))
    if not rw.get("followup_interview_opt_in"):
        return ""
    fmt = str(rw.get("followup_preferred_format") or "").strip()
    return f"希望する（{fmt}）" if fmt else "希望する"


_WEATHER_LABEL_JA: Dict[str, str] = {
    "SUNNY": "☀️晴れ（良い・好き）",
    "CLOUDY": "☁️曇り（まあまあ・改善点あり）",
    "RAINY": "☔雨（だめ・要改善）",
}
_WEATHER_SHORT_JA: Dict[str, str] = {
    "SUNNY": "☀️晴れ",
    "CLOUDY": "☁️曇り",
    "RAINY": "☔雨",
}
_KIND_LABEL_JA: Dict[str, str] = {
    "SPOT_EVAL": "スポット評価",
    "ITEM_EVAL": "自由回答",
    "FOLLOWUP_ANSWER": "追い質問回答",
}


def _safe_sheet_cell(val: Any) -> Any:
    if isinstance(val, str) and val and val[0] in ("=", "+", "-", "@", "\t", "\r"):
        return f"'{val}"
    return val


def build_sheet_rows(
    session_raw: Dict[str, Any],
    profile: Optional[RespondentProfileInput],
    records: List[Dict[str, Any]],
    completion_status: str,
) -> List[Dict[str, Any]]:
    """スプレッドシート1行分ずつの値（日本語の列名→値）を作る。completion_status は COMPLETED / INCOMPLETE."""
    resp_id = core_respondent_id(str(session_raw.get("anonymous_respondent_id") or ""))
    consent = "公開同意済" if session_raw.get("consented_at") or session_raw.get("consent_version") else ""
    followup = followup_wish_text(session_raw)
    p = profile

    wm_dict = _as_dict(session_raw.get("working_memory_json"))
    spot_state = _as_dict(wm_dict.get("spot_survey_state"))
    spot_entries = spot_state.get("entries") if isinstance(spot_state.get("entries"), list) else []

    if spot_entries:
        rows_spot: List[Dict[str, Any]] = []
        target_pts = int(spot_state.get("target_points") or 18)
        running_pts = 0
        past_schools = spot_state.get("past_local_schools") or []
        past_school_note = f"／過去地元校:{'・'.join(past_schools)}" if past_schools else (
            "／過去地元校:あり" if spot_state.get("attended_local_school_in_past") else ""
        )
        for ent in spot_entries:
            if not isinstance(ent, dict):
                continue
            comment = str(ent.get("comment_text") or "").strip()
            if not comment:
                continue
            topic_code = str(ent.get("topic_code") or "SHOPPING_ERRANDS")
            kind = str(ent.get("entry_kind") or "SPOT_EVAL")
            rating = str(ent.get("rating") or "")
            spot_name = str(ent.get("spot_name") or "").strip()
            pts = int(ent.get("points_awarded") if ent.get("points_awarded") is not None else 1)
            running_pts += pts
            ctx = infer_context_columns(comment, topic_code)
            modality = str(ent.get("input_modality") or "TEXT")
            lat_val = ent.get("lat")
            lng_val = ent.get("lng")
            rating_col = _WEATHER_LABEL_JA.get(rating, "💬追い質問回答" if kind == "FOLLOWUP_ANSWER" else "")
            kind_col = f"{_KIND_LABEL_JA.get(kind, 'スポット評価')}(+{pts}pt)"
            prefix = f"【{_WEATHER_SHORT_JA[rating]}｜{spot_name}】" if rating in _WEATHER_SHORT_JA and spot_name else (
                f"【💬追い質問｜{spot_name}】" if kind == "FOLLOWUP_ANSWER" and spot_name else ""
            )
            q_code = f"AVS_{topic_code}_FOLLOWUP" if kind == "FOLLOWUP_ANSWER" else f"AVS_{topic_code}"
            note_parts = [
                f"評価:{_WEATHER_SHORT_JA.get(rating, '追い質問')}",
                f"種別:{kind_col}",
                f"累積:{running_pts}/{target_pts}pt",
                f"入力:{'音声' if modality == 'VOICE_TRANSCRIBED' else '文字'}",
            ]
            row = {
                "回答者ID": resp_id,
                "設問コード": q_code,
                "回答": f"{prefix}{comment}" if prefix else comment,
                "地点ID": str(ent.get("place_id") or "") if settings.INTAKE_SEND_PLACE_IDS else "",
                "時間帯": ctx["time_of_day"],
                "曜日": ctx["day_type"],
                "同行者": ctx["companion"],
                "目的": ctx["purpose"],
                "取得経路": "スポット評価アンケート",
                "完了状態": _STATUS_JA.get(completion_status, completion_status),
                "取得日時": _jst_text(ent.get("created_at") or session_raw.get("last_active_at")),
                "テーマ": _V6_SHORT_LABELS.get(topic_code, topic_code),
                "質問文": str(ent.get("question_text") or ""),
                "場所・店舗名": spot_name,
                "緯度": "" if lat_val is None else round(float(lat_val), 6),
                "経度": "" if lng_val is None else round(float(lng_val), 6),
                "年代": _AGE_JA.get(p.age_band, "") if p else "",
                "性別": _GENDER_JA.get(p.gender, "") if p else "",
                "世帯構成": _HOUSEHOLD_JA.get(p.household_type, "") if p else "",
                "居住エリア": (p.residence_zone if p else "") or "",
                "居住年数": _YEARS_JA.get(p.residence_years_band, "") if p else "",
                "学区": (p.school_district if p else "") or "",
                "小学校名": "・".join(p.elementary_schools or []) if p else "",
                "中学校名": "・".join(p.junior_high_schools or []) if p else "",
                "追加面談希望": followup,
                "公開同意・利用範囲": consent,
                "備考": "／".join(note_parts) + past_school_note,
                "セッションID": str(session_raw.get("session_id") or ""),
                "スポット評価": rating_col,
                "ポイント種別": kind_col,
            }
            rows_spot.append({k: _safe_sheet_cell(row.get(k, "")) for k in SHEET_COLUMNS})
        return rows_spot

    rows: List[Dict[str, Any]] = []
    for rec in records:
        turn: TurnRecord = rec["turn"]
        ctx = infer_context_columns(rec["answer_text"], rec["topic_code"])
        modality = getattr(turn.input_modality, "value", str(turn.input_modality))
        row = {
            "回答者ID": resp_id,
            "設問コード": f"AV2_{rec['topic_code']}",
            "回答": rec["answer_text"],
            "地点ID": rec["place_id"] if settings.INTAKE_SEND_PLACE_IDS else "",
            "時間帯": ctx["time_of_day"],
            "曜日": ctx["day_type"],
            "同行者": ctx["companion"],
            "目的": ctx["purpose"],
            "取得経路": "AIインタビュー",
            "完了状態": _STATUS_JA.get(completion_status, completion_status),
            "取得日時": _jst_text(turn.created_at),
            "テーマ": _V6_SHORT_LABELS.get(rec["topic_code"], rec["topic_code"]),
            "質問文": rec["question_text"],
            "場所・店舗名": rec["place_name"] or "",
            "緯度": "" if rec["lat"] is None else round(float(rec["lat"]), 6),
            "経度": "" if rec["lng"] is None else round(float(rec["lng"]), 6),
            "年代": _AGE_JA.get(p.age_band, "") if p else "",
            "性別": _GENDER_JA.get(p.gender, "") if p else "",
            "世帯構成": _HOUSEHOLD_JA.get(p.household_type, "") if p else "",
            "居住エリア": (p.residence_zone if p else "") or "",
            "居住年数": _YEARS_JA.get(p.residence_years_band, "") if p else "",
            "学区": (p.school_district if p else "") or "",
            "小学校名": "・".join(p.elementary_schools or []) if p else "",
            "中学校名": "・".join(p.junior_high_schools or []) if p else "",
            "追加面談希望": followup,
            "公開同意・利用範囲": consent,
            "備考": f"入力：{'音声' if modality == 'VOICE_TRANSCRIBED' else '文字'}／ターン{turn.turn_seq}",
            "セッションID": str(session_raw.get("session_id") or ""),
        }
        rows.append({k: row.get(k, "") for k in SHEET_COLUMNS})
    return rows


def build_context_attributes(profile: Optional[RespondentProfileInput], session_raw: Dict[str, Any]) -> Dict[str, str]:
    """本体 Intake の context_attributes（回答者単位の区分値のみ。個人を特定する情報は入れない）."""
    ctx: Dict[str, str] = {
        "source": "AREAVOICE_INTERVIEW_V2",
        "interview_session_id": str(session_raw.get("session_id") or ""),
    }
    if profile is None:
        return ctx
    pairs = {
        "age_band": profile.age_band,
        "gender": profile.gender,
        "residence_zone": profile.residence_zone,
        "residence_years_band": profile.residence_years_band,
        "relation_to_area": profile.relation_to_area,
        "housing_type": profile.housing_type,
        "household_type": profile.household_type,
        "work_style": profile.work_style,
        "school_district": profile.school_district,
        "elementary_schools": "・".join(profile.elementary_schools or []),
        "junior_high_schools": "・".join(profile.junior_high_schools or []),
        "child_school_stages": "・".join(profile.child_school_stages or []),
        "recruitment_channel": profile.recruitment_channel,
    }
    for k, v in pairs.items():
        val = str(v or "").strip()
        if val and val != "UNKNOWN":
            ctx[k] = re.sub(r"\s+", " ", val)[:80]
    return ctx
