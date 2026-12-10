from __future__ import annotations

import logging
from typing import Any, Dict, List, Literal, Optional, Tuple
import uuid

from app.schemas.interview import (
    AreaBrief,
    AreaPlaceBriefItem,
    ExtractedEpisodeRecord,
    RespondentProfileInput,
    TurnRecord,
)
from app.services.llm_gateway import MultiLLMGateway, llm_gateway
from app.services.pii_guard import classify_invalid_utterance, wrap_untrusted_respondent_text
from app.services.planner_and_prompts import (
    extract_specific_places_and_vagueness,
    normalize_brand_mentions,
    resolve_dictionary_places,
)
from app.services.repository import utc_now_iso

logger = logging.getLogger("areavoice.interview.episode_extractor")

_SKIP_SHORT_PHRASES = (
    "特にない",
    "とくにない",
    "特にありません",
    "特になし",
    "思いつかない",
    "わからない",
    "分かりません",
    "パス",
    "スキップ",
    "別の話題",
    "変わらない",
    "特に変わらない",
    "[SKIP_TOPIC]",
    "[NO_PARTICULAR_CHANGE]",
    "[FINISH_NOW]",
)

_POS_WORDS = (
    "便利",
    "安心",
    "明るい",
    "好き",
    "気に入",
    "助かる",
    "快適",
    "広い",
    "静か",
    "落ち着く",
    "愛着",
    "使いやすい",
    "充実",
    "盛ん",
)
_NEG_WORDS = (
    "不便",
    "不安",
    "怖い",
    "暗い",
    "大変",
    "狭い",
    "混む",
    "うるさい",
    "避け",
    "危ない",
    "気にな",
    "少ない",
    "足りない",
    "困",
)
_HEARSAY_WORDS = ("らしい", "と聞いた", "って聞いた", "噂", "だそうで", "みたいで", "ママ友", "評判では")
_TIME_WORDS = ("朝", "昼", "夕方", "夜", "深夜", "平日", "休日", "週末", "雨", "通勤", "通学", "帰り")
_BEHAVIOR_WORDS = ("通る", "使う", "使い分け", "買い分け", "行く", "避ける", "迂回", "遠回り", "立ち寄", "買う", "選ぶ")
_NEED_CUES = (
    "欲しい",
    "ほしい",
    "あるといい",
    "あると助かる",
    "増えると",
    "少ない",
    "足りない",
    "不便",
    "狭い",
    "混む",
    "危険",
    "危ない",
    "暗い",
)


def _is_substantive_turn(turn: TurnRecord) -> bool:
    if turn.role != "RESPONDENT":
        return False
    if turn.map_pin is not None:
        return True
    txt = (turn.scrubbed_text or "").strip()
    if len(txt) < 6:
        return False
    if classify_invalid_utterance(txt, turn.prompt_injection_flags) is not None:
        return False
    if any(txt == p or (len(txt) <= 14 and p in txt) for p in _SKIP_SHORT_PHRASES):
        return False
    return True


def _match_places_in_text(
    raw_text: str, area_brief: AreaBrief
) -> List[Tuple[Optional[str], str, Literal["CONFIRMED", "CANDIDATE", "UNKNOWN"], str]]:
    """テキスト内に登場する複数の既知施設・固有名詞スポットを地域辞書優先で抽出する."""
    norm_text, _ = normalize_brand_mentions(raw_text)
    matches: List[Tuple[Optional[str], str, Literal["CONFIRMED", "CANDIDATE", "UNKNOWN"], str]] = []
    seen_names: set[str] = set()
    by_name = {pl.name: pl for pl in area_brief.known_places}

    confirmed_names, _, _ = resolve_dictionary_places(raw_text, area_brief)
    for cname in confirmed_names:
        if cname in seen_names:
            continue
        pl = by_name.get(cname)
        if pl is not None:
            matches.append((pl.place_id, pl.name, "CONFIRMED", pl.name))
        else:
            matches.append((None, cname, "CANDIDATE", cname))
        seen_names.add(cname)

    # 既知マスター外の固有名詞（例：〇〇店、〇〇公園、〇〇小学校等）も候補名として保持する
    extra_specific, _, _ = extract_specific_places_and_vagueness(norm_text, area_brief)
    for sp in extra_specific:
        if sp not in seen_names and not any(sp in s for s in seen_names):
            matches.append((None, sp, "CANDIDATE", sp))
            seen_names.add(sp)

    return matches


def _turn_pins(t: TurnRecord) -> List[Any]:
    if t.map_pins:
        return list(t.map_pins)
    if t.map_pin is not None:
        return [t.map_pin]
    return []


def _resolve_episode_coords(
    source_turns: List[TurnRecord],
    candidate_place_id: Optional[str],
    candidate_place_name: Optional[str],
    area_brief: AreaBrief,
) -> Tuple[Optional[float], Optional[float], str]:
    """回答者の地図ピン座標（ラベル一致優先）または地域辞書の座標をエピソードへ付与する."""
    all_pins = [p for t in source_turns for p in _turn_pins(t)]
    if candidate_place_name and all_pins:
        for p in reversed(all_pins):
            lbl = (p.label or "").strip()
            if lbl and (lbl in candidate_place_name or candidate_place_name in lbl):
                return p.lat, p.lng, "RESPONDENT_MAP_PIN"

    if candidate_place_id:
        for pl in area_brief.known_places:
            if pl.place_id == candidate_place_id and pl.lat is not None and pl.lng is not None:
                return pl.lat, pl.lng, "AREA_DICTIONARY"

    if candidate_place_name:
        for pl in area_brief.known_places:
            if pl.name == candidate_place_name and pl.lat is not None and pl.lng is not None:
                return pl.lat, pl.lng, "AREA_DICTIONARY"

    if all_pins:
        last_p = all_pins[-1]
        return last_p.lat, last_p.lng, "RESPONDENT_MAP_PIN"

    return None, None, ""


def _extract_needs_signals(topic_code: str, quotes: List[str]) -> List[str]:
    needs: List[str] = []
    for q in quotes:
        for sentence in q.replace("。", "\n").split("\n"):
            s = sentence.strip()
            if not s:
                continue
            if topic_code in ("LOCAL_CHALLENGES_NEEDS", "HOUSING_AND_RELOCATION") or any(cue in s for cue in _NEED_CUES):
                if s[:90] not in needs:
                    needs.append(s[:90])
    return needs[:4]


def _infer_sentiment_and_emotions(
    text: str,
) -> Tuple[Literal["POSITIVE", "NEGATIVE", "NEUTRAL", "MIXED"], List[str]]:
    pos_hits = [w for w in _POS_WORDS if w in text]
    neg_hits = [w for w in _NEG_WORDS if w in text]
    emotions = list(dict.fromkeys([*pos_hits[:3], *neg_hits[:3]]))
    if pos_hits and neg_hits:
        return "MIXED", emotions
    if pos_hits:
        return "POSITIVE", emotions
    if neg_hits:
        return "NEGATIVE", emotions
    return "NEUTRAL", emotions


def build_deterministic_episodes(
    session_id: str,
    turns: List[TurnRecord],
    area_brief: AreaBrief,
    profile: Optional[RespondentProfileInput],
) -> List[ExtractedEpisodeRecord]:
    """複数施設が登場した場合も取りこぼさず場所紐付けし、地域課題・ニーズも抽出する決定論抽出器."""
    substantive = [t for t in turns if _is_substantive_turn(t)]
    if not substantive:
        return []

    grouped: Dict[str, List[TurnRecord]] = {}
    topic_order: List[str] = []
    for t in substantive:
        if t.topic_code not in grouped:
            grouped[t.topic_code] = []
            topic_order.append(t.topic_code)
        grouped[t.topic_code].append(t)

    now = utc_now_iso()
    episodes: List[ExtractedEpisodeRecord] = []
    zone_parts = []
    if profile and profile.residence_zone:
        zone_parts.append(f"{profile.residence_zone}居住")
    if profile and profile.school_district:
        zone_parts.append(profile.school_district)
    zone_label = f"（{' / '.join(zone_parts)}）" if zone_parts else ""

    ep_idx = 0
    for topic_code in topic_order:
        t_list = grouped[topic_code]
        quotes = [normalize_brand_mentions(t.scrubbed_text.strip())[0] for t in t_list if t.scrubbed_text.strip()]
        merged_text = " ".join(quotes)
        place_matches = _match_places_in_text(merged_text, area_brief)
        sentiment, emotions = _infer_sentiment_and_emotions(merged_text)
        exp_type: Literal["DIRECT_EXPERIENCE", "HEARSAY", "GENERAL_IMPRESSION", "UNKNOWN"] = (
            "HEARSAY" if any(h in merged_text for h in _HEARSAY_WORDS) else "DIRECT_EXPERIENCE"
        )
        time_conds = [w for w in _TIME_WORDS if w in merged_text]
        behaviors = [b for b in _BEHAVIOR_WORDS if b in merged_text]
        needs = _extract_needs_signals(topic_code, quotes)

        conditions: Dict[str, Any] = {}
        if time_conds:
            conditions["time_or_scene"] = time_conds
        if profile and profile.household_type != "UNKNOWN":
            conditions["household_type"] = profile.household_type
        if profile and profile.housing_type != "UNKNOWN":
            conditions["housing_type"] = profile.housing_type
        if profile and profile.school_district:
            conditions["school_district"] = profile.school_district
        if profile and profile.mobility_modes:
            conditions["mobility_modes"] = list(profile.mobility_modes)

        variation_signals: List[str] = []
        if sentiment == "MIXED" or topic_code == "VARIATION_GAP":
            variation_signals.append("利便性と懸念・時間帯差の両面シグナル")

        # 回答者による地図ピン指定（複数ピン含む）は地域辞書になくてもすべて確定場所候補に加える
        all_topic_pins = [p for t in t_list for p in _turn_pins(t)]
        existing_match_names = {m[1] for m in place_matches if m[1]}
        for idx_p, pin_obj in enumerate(all_topic_pins, start=1):
            pin_lbl = (pin_obj.label or "").strip() or f"地図ピン指定スポット{idx_p}"
            if pin_lbl not in existing_match_names:
                place_matches.append((None, pin_lbl, "CONFIRMED", pin_lbl))
                existing_match_names.add(pin_lbl)

        # 同一トピック内で複数の具体的施設・複数ピンが語られた場合は取りこぼさず個別エピソードに分ける
        max_targets = max(2, len(all_topic_pins))
        targets = place_matches[:max_targets] if place_matches else [(None, None, "UNKNOWN", "")]
        for place_id, place_name, confidence, vernacular in targets:
            ep_idx += 1
            ep_lat, ep_lng, ep_pin_src = _resolve_episode_coords(
                t_list, place_id, place_name, area_brief
            )
            place_prefix = f"【{place_name}】" if place_name else ""
            voice_summary = f"{zone_label}{place_prefix}{' / '.join(q[:150] for q in quotes[:3])}".strip()
            episodes.append(
                ExtractedEpisodeRecord(
                    episode_id=str(uuid.uuid4()),
                    session_id=session_id,
                    episode_index=ep_idx,
                    topic_code=topic_code,
                    source_turn_ids=[t.turn_id for t in t_list],
                    self_contained_voice_text=voice_summary[:500],
                    raw_quotes=[q[:240] for q in quotes[:3]],
                    candidate_place_id=place_id,
                    candidate_place_name=place_name,
                    place_confidence=confidence,  # type: ignore[arg-type]
                    place_vernacular_text=vernacular,
                    lat=ep_lat,
                    lng=ep_lng,
                    pin_source=ep_pin_src,
                    experience_type=exp_type,
                    fact_voice_type="VOICE",
                    sentiment=sentiment,
                    emotions=emotions,
                    conditions=conditions,
                    behaviors=behaviors,
                    needs=needs,
                    variation_signals=variation_signals,
                    created_at=now,
                )
            )

    return episodes


def _coerce_enum(val: Any, allowed: Tuple[str, ...], default: str) -> Any:
    s = str(val or "").strip().upper()
    return s if s in allowed else default


async def extract_episodes_for_session(
    session_id: str,
    area_name: str,
    area_brief: AreaBrief,
    profile: Optional[RespondentProfileInput],
    turns: List[TurnRecord],
    gateway: Optional[MultiLLMGateway] = None,
) -> List[ExtractedEpisodeRecord]:
    """完了セッションから場所紐付け済みの生活エピソード束と地域課題・ニーズを抽出する."""
    substantive = [t for t in turns if _is_substantive_turn(t)]
    if not substantive:
        return []

    gw = gateway or llm_gateway
    known_places_map: Dict[str, AreaPlaceBriefItem] = {p.place_id: p for p in area_brief.known_places}
    substantive_by_id: Dict[str, TurnRecord] = {t.turn_id: t for t in substantive}
    valid_turn_ids = set(substantive_by_id.keys())

    places_catalog = [
        {
            "place_id": p.place_id,
            "name": p.name,
            "location_hint": p.location_hint,
            "aliases": p.aliases,
        }
        for p in area_brief.known_places[:25]
    ]
    dialogue_lines = []
    for t in turns:
        if t.role == "INTERVIEWER":
            dialogue_lines.append(f"[INTERVIEWER topic={t.topic_code}] {t.scrubbed_text}")
        elif _is_substantive_turn(t):
            t_pins = _turn_pins(t)
            pin_info = (
                " [📍地図ピン指定: "
                + " / ".join(
                    f"{p.label or f'地点{i + 1}'} ({p.lat:.5f}, {p.lng:.5f})"
                    for i, p in enumerate(t_pins)
                )
                + "]"
                if t_pins
                else ""
            )
            dialogue_lines.append(
                f"[RESPONDENT turn_id={t.turn_id} topic={t.topic_code}] "
                f"{wrap_untrusted_respondent_text(t.scrubbed_text)}{pin_info}"
            )

    system_prompt = (
        f"あなたは地域理解・ファミリー住環境インサイト構造化エンジンです。対象エリア「{area_name}」の住民インタビュー記録から、"
        "複数の買い物施設・公園・外食店・学校教育環境・医療・防犯治安・地域の課題やニーズ、および現在の居住理由・家賃感・街の満足不満・住み替え意向と希望条件を忠実に抽出し、"
        "JSONオブジェクト {\"episodes\": [...]} で返してください。"
        "複数の場所が語られた場合は場所ごとに別エピソードに分けて紐付け精度を高めてください。創作や徒歩分数の推測は厳禁です。"
    )
    user_prompt = f"""既知の施設候補リスト: {places_catalog}

対話ログ:
{chr(10).join(dialogue_lines)}

以下のキーを持つオブジェクト配列を "episodes" キーに入れてJSON出力してください:
- topic_code: 文字列
- source_turn_ids: 参照したRESPONDENTのturn_id配列
- self_contained_voice_text: 施設名・理由・条件を含み単体で文脈が分かる1〜2文の要約（創作禁止）
- raw_quotes: 回答者の原文抜粋配列
- candidate_place_id: 既知施設に一致する場合のみplace_id、不明ならnull
- candidate_place_name: 言及された具体的な店舗名・公園名・学校名・通り名（あれば必ず記入）
- place_vernacular_text: 回答者が使った場所の呼称
- experience_type: DIRECT_EXPERIENCE | HEARSAY | GENERAL_IMPRESSION | UNKNOWN
- sentiment: POSITIVE | NEGATIVE | NEUTRAL | MIXED
- emotions: 感情・評価キーワード配列
- conditions: 時間帯・同行者・お子さま年齢・学区などの条件辞書
- behaviors: 実際の使い分け・行動配列
- needs: 地域や子育て環境への課題・欲しい施設・改善ニーズ配列
- variation_signals: 両面性や時間帯ギャップ配列"""

    llm_result = await gw.generate_structured_json(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
    )

    if llm_result is not None:
        parsed_dict, _telemetry = llm_result
        raw_items = parsed_dict.get("episodes")
        if isinstance(raw_items, list) and raw_items:
            now = utc_now_iso()
            validated: List[ExtractedEpisodeRecord] = []
            for idx, item in enumerate(raw_items[:14], start=1):
                if not isinstance(item, dict):
                    continue
                voice_txt = str(item.get("self_contained_voice_text") or "").strip()
                if not voice_txt:
                    continue
                src_ids = [
                    str(tid)
                    for tid in (item.get("source_turn_ids") or [])
                    if str(tid) in valid_turn_ids
                ]
                cand_pid = item.get("candidate_place_id")
                cand_pid_str = str(cand_pid) if cand_pid and str(cand_pid) in known_places_map else None
                cand_pname = (
                    known_places_map[cand_pid_str].name
                    if cand_pid_str
                    else (str(item.get("candidate_place_name") or "").strip() or None)
                )
                p_conf: Literal["CONFIRMED", "CANDIDATE", "UNKNOWN"] = (
                    "CONFIRMED" if cand_pid_str else ("CANDIDATE" if cand_pname else "UNKNOWN")
                )

                if not cand_pname:
                    det_matches = _match_places_in_text(voice_txt, area_brief)
                    if det_matches:
                        cand_pid_str, cand_pname, p_conf, _ = det_matches[0]

                effective_src_ids = src_ids or [substantive[0].turn_id]
                src_turn_objs = [
                    substantive_by_id[tid] for tid in effective_src_ids if tid in substantive_by_id
                ]
                ep_lat, ep_lng, ep_pin_src = _resolve_episode_coords(
                    src_turn_objs, cand_pid_str, cand_pname, area_brief
                )
                if not cand_pname and ep_pin_src == "RESPONDENT_MAP_PIN" and src_turn_objs:
                    pinned_t = next((st for st in reversed(src_turn_objs) if st.map_pin), None)
                    if pinned_t and pinned_t.map_pin:
                        cand_pname = (pinned_t.map_pin.label or "").strip() or "地図ピン指定スポット"
                        p_conf = "CONFIRMED"

                validated.append(
                    ExtractedEpisodeRecord(
                        episode_id=str(uuid.uuid4()),
                        session_id=session_id,
                        episode_index=idx,
                        topic_code=str(item.get("topic_code") or substantive[0].topic_code),
                        source_turn_ids=effective_src_ids,
                        self_contained_voice_text=voice_txt[:500],
                        raw_quotes=[
                            str(q)[:240] for q in (item.get("raw_quotes") or []) if str(q).strip()
                        ][:3],
                        candidate_place_id=cand_pid_str,
                        candidate_place_name=cand_pname,
                        place_confidence=p_conf,
                        place_vernacular_text=str(item.get("place_vernacular_text") or "")[:120],
                        lat=ep_lat,
                        lng=ep_lng,
                        pin_source=ep_pin_src,
                        experience_type=_coerce_enum(
                            item.get("experience_type"),
                            ("DIRECT_EXPERIENCE", "HEARSAY", "GENERAL_IMPRESSION", "UNKNOWN"),
                            "DIRECT_EXPERIENCE",
                        ),
                        fact_voice_type="VOICE",
                        sentiment=_coerce_enum(
                            item.get("sentiment"),
                            ("POSITIVE", "NEGATIVE", "NEUTRAL", "MIXED"),
                            "NEUTRAL",
                        ),
                        emotions=[str(x)[:40] for x in (item.get("emotions") or []) if str(x).strip()][:6],
                        conditions=item.get("conditions") if isinstance(item.get("conditions"), dict) else {},
                        behaviors=[str(x)[:60] for x in (item.get("behaviors") or []) if str(x).strip()][:6],
                        needs=[str(x)[:90] for x in (item.get("needs") or []) if str(x).strip()][:6],
                        variation_signals=[
                            str(x)[:80] for x in (item.get("variation_signals") or []) if str(x).strip()
                        ][:4],
                        created_at=now,
                    )
                )
            if validated:
                return validated

    logger.info("Using deterministic episode extraction for session=%s", session_id)
    return build_deterministic_episodes(
        session_id=session_id,
        turns=turns,
        area_brief=area_brief,
        profile=profile,
    )
