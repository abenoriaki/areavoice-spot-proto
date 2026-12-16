"""地図スポット特定 × ☀️晴れ・☁️曇り・☔雨 3段階評価 ＋ 1ポイントAI追い質問エンジン."""

from __future__ import annotations

import json
import asyncio
import difflib
import logging
import os
import math
import re
import uuid
from typing import Any, Dict, List, Optional, Tuple

from app.core.config import settings
from app.services.sakura_dictionary import effective_known_places
from app.services.external_place_lookup import search_google_place_candidates
from app.core.errors import ErrorCode, InterviewAppError
from app.schemas.interview import (
    AreaBrief,
    AreaPlaceBriefItem,
    DisambiguationCandidate,
    ExtractedEpisodeRecord,
    InputModality,
    LLMTelemetry,
    MapPinData,
    PlannerDecision,
    RespondentProfileInput,
    RewardSummary,
    SessionState,
    SessionView,
    SessionWorkingMemory,
    SlotFocus,
    SpotCardDeleteRequest,
    SpotCompleteRequest,
    SpotDraftCard,
    SpotEvaluateRequest,
    SpotEvaluatedEntry,
    SpotFollowupSubmitRequest,
    SpotMapTapAddRequest,
    SpotParseRequest,
    SpotPendingFollowup,
    SpotPinAssignRequest,
    SpotPresetItemSpec,
    SpotSurveyState,
    SpotThemeSelectRequest,
    SpotThemeSpec,
    TopicCode,
    TurnState,
)
from app.services.llm_gateway import MultiLLMGateway
from app.services.pii_guard import (
    detect_prompt_injection,
    scrub_respondent_pii,
    wrap_untrusted_respondent_text,
)
from app.services.planner_and_prompts import (
    _BRAND_NORMALIZATION_MAP,
    _MULTI_BRANCH_CHAINS,
    has_children,
    is_senior_respondent,
    is_working_respondent,
    respondent_attends_target_school,
)
from app.services.repository import InterviewRepository, utc_now_iso
from app.services.sheets_export_service import sheets_export_service

logger = logging.getLogger("areavoice.spot_eval")

_ENDED_STATES = {
    SessionState.COMPLETED.value,
    SessionState.REWARD_CLAIMED.value,
    SessionState.INTAKE_SYNCED.value,
}

_PUNCT_STRIP_RE = re.compile(r"[\s。、．，・…！？!?ー〜～「」『』（）()\[\]【】]+")
_SPLIT_DELIM_RE = re.compile(
    r"(?:[\n\r、，,・／/]+|\s+(?:と|や|あと|それと|および)\s+|(?<=[ァ-ヶー一-龠々A-Za-z0-9])(?:と|や|あと|それと)(?=[ァ-ヶー一-龠々A-Za-z0-9]))"
)
_TRAILING_FILLER_RE = re.compile(
    r"(?:(?:とか|など|なんか|には|へは|に|を|で|が|は)?(?:よく|たまに|いつも|週末|毎日)?(?:行きます|行ってます|行く|使います|使ってます|使う|利用してます|利用します)(?:ね|よ)?"
    r"|とか|など|なんか|かな|です|ます|ですね|ますね|くらい|ぐらい)+$"
)
# 空白・句点での分割（音声入力は「マルエツ オーケー 西友」のように空白区切りになりやすい）
_SPACE_SPLIT_RE = re.compile(r"[\s\u3000。．！？!?]+")
# 空白で区切っても前の名前の一部とみなす語（「まいばすけっと 蒲田駅前店」「マルエツ 西口」）
# 「大田区立 蒲田小学校」「株式会社 〇〇」のように、次の語とつながる前置きの語
_NAME_PREFIX_RE = re.compile(r"(?:区立|市立|都立|県立|国立|私立|町立|株式会社|医療法人|社会福祉法人|学校法人)$")
_BRANCH_SUFFIX_RE = re.compile(
    r"^(?:[^\sの]{0,10}(?:店|支店|本店|号店|号館|館)"  # 蒲田駅前店・西口店・本店・2号館
    r"|(?:東|西|南|北|中央)?口|駅前|駅|[0-9０-９一二三四五六七八九十]+丁目"  # 西口・駅前・5丁目
    r"|クリニック|医院|病院|歯科|歯科医院|内科|小児科|皮膚科|眼科|耳鼻科|整骨院|接骨院|薬局|保育園|幼稚園|公園|小学校|中学校)$"  # 名前の後ろに空白を挟んだ一般名
)
_LEADING_FILLER_RE = re.compile(r"^(?:えっと|あのー|あの|よく行くのは|普段は|あとは|それと|次に|近所の|近くの)+")

_WEATHER_JA = {
    "SUNNY": "☀️晴れ（良い・お気に入り・好き）",
    "CLOUDY": "☁️曇り（まあまあ・ビミョー・改善点あり）",
    "RAINY": "☔雨（だめ・要改善・行きたくない）",
}
_WEATHER_BADGE = {
    "SUNNY": "☀️晴れ",
    "CLOUDY": "☁️曇り",
    "RAINY": "☔雨",
}

_ZONE_CENTERS: Dict[str, Tuple[float, float]] = {
    "蒲田駅西口": (35.5628, 139.7142),
    "蒲田駅東口": (35.5618, 139.7192),
    "梅屋敷周辺": (35.5692, 139.7268),
    "京急蒲田駅周辺": (35.5608, 139.7238),
    "新蒲田周辺": (35.5568, 139.7115),
}


def substantive_char_len(text: str) -> int:
    return len(_PUNCT_STRIP_RE.sub("", text or ""))


def resolve_zone_map_center(profile: Optional[RespondentProfileInput], brief: AreaBrief) -> Tuple[float, float]:
    if profile and profile.residence_zone:
        for z_key, coords in _ZONE_CENTERS.items():
            if z_key in profile.residence_zone:
                return coords
    return (brief.center_lat, brief.center_lng)


def build_spot_themes(
    profile: Optional[RespondentProfileInput], seed: Optional[str] = None
) -> List[SpotThemeSpec]:
    stages = set(profile.child_school_stages or []) if profile else set()
    has_preschool = "PRESCHOOL" in stages
    has_elem = "ELEMENTARY" in stages
    has_jh = "JUNIOR_HIGH" in stages
    has_hs = "HIGH_SCHOOL_PLUS" in stages
    has_kids_any = has_children(profile)
    working = is_working_respondent(profile)
    senior = is_senior_respondent(profile)
    gender_female = profile and profile.gender == "FEMALE"
    age = profile.age_band if profile else "UNKNOWN"
    has_pets = profile.has_pets if profile and hasattr(profile, "has_pets") else False

    is_childcare_or_grad_woman = gender_female and (has_kids_any or age in ("40S", "50S", "60S", "70_PLUS"))

    # 学校テーマは「その段階の子がいる人」だけに出す（小学生だけの家庭に中学校は聞かない）。
    # 子どもはいるが段階が未回答の場合のみ、取りこぼし防止で両方出す。
    elem_count = int(getattr(profile, "elementary_children_count", 0) or 0) if profile else 0
    jh_count = int(getattr(profile, "junior_high_children_count", 0) or 0) if profile else 0
    stage_unknown = has_kids_any and not stages and elem_count == 0 and jh_count == 0
    cur_elem = has_elem or elem_count > 0 or bool(profile and profile.elementary_schools) or stage_unknown
    cur_jh = has_jh or jh_count > 0 or bool(profile and profile.junior_high_schools) or stage_unknown
    # 子どもが高校生以上でも、周辺の小中学校に通っていた場合は「通っていた学校」として聞く
    past_schools = list(profile.past_local_schools or []) if profile else []
    attended_past = bool(profile and profile.attended_local_school_in_past)
    past_elem = attended_past and (not past_schools or any("小" in x for x in past_schools))
    past_jh = attended_past and (not past_schools or any("中" in x for x in past_schools))
    show_elem = cur_elem or past_elem
    show_jh = cur_jh or past_jh
    elem_verb = "通っている" if cur_elem else "通っていた"
    jh_verb = "通っている" if cur_jh else "通っていた"

    themes: List[SpotThemeSpec] = []

    # 1. 病院 (MUST)
    themes.append(
        SpotThemeSpec(
            topic_code="MEDICAL_CLINICS",
            short_label="🏥 病院・クリニック",
            title="普段かよっているクリニックや近所の大型病院",
            mode="MAP_SPOTS",
            prompt_ja="普段かよっているクリニックや近所の大型病院を教えてください。一度だけ行ったことがある病院でも結構です。",
            sub_hint_ja="大型病院、クリニック、歯科など専科病院も地図に追加して☀️☁️☔で評価してください。",
            input_placeholder="例：〇〇総合病院、近所の〇〇歯科など",
            recommended_points=2,
            requires_map_pin=True,
        )
    )

    # 2. お買い物（近所）
    themes.append(
        SpotThemeSpec(
            topic_code="SHOPPING_EVERYDAY",
            short_label="🛒 普段のお買い物",
            title="ご近所のお店や、普段行かれるお買い物スポット",
            mode="MAP_SPOTS",
            prompt_ja="ご近所のお店や、普段行かれるお買い物スポットについて教えてください。",
            sub_hint_ja="ショッピングモールやスーパー、ドラッグストアや個人店でも結構です。",
            input_placeholder="例：蒲田周辺のスーパー、個人店舗など",
            recommended_points=2,
            requires_map_pin=True,
        )
    )

    # 3. お買い物（休日）
    themes.append(
        SpotThemeSpec(
            topic_code="SHOPPING_WEEKEND",
            short_label="🛍️ 休日のお買い物",
            title="近隣で休日に車や電車でお出かけするお買い物スポット",
            mode="MAP_SPOTS",
            prompt_ja="近隣で休日に車や電車でお出かけするお買い物スポットはありますか？",
            sub_hint_ja="他のエリアの大型商業施設などの商業施設（蒲田ならラゾーナ川崎や大井町トラックスなど）",
            input_placeholder="例：ラゾーナ川崎、大井町トラックスなど",
            recommended_points=2,
            requires_map_pin=True,
        )
    )

    # 4. ペット (ペット飼育者のみ)
    if has_pets:
        themes.append(
            SpotThemeSpec(
                topic_code="PET_SERVICES",
                short_label="🐶 ペット関連",
                title="おすすめの動物病院やペットフードを買うならここ",
                mode="MAP_SPOTS",
                prompt_ja="おすすめの動物病院やペットフードを買うならここ、というスポットを教えてください。",
                sub_hint_ja="蒲田周辺でなくても結構です。",
                input_placeholder="例：〇〇動物病院、〇〇ペットショップなど",
                recommended_points=2,
                requires_map_pin=True,
            )
        )

    # 5. 公園・季節・自然
    themes.append(
        SpotThemeSpec(
            topic_code="SEASON_NATURE",
            short_label="🌸 季節・自然",
            title="この辺りで季節や自然を感じる場所",
            mode="MAP_SPOTS",
            prompt_ja="この辺りで季節や自然を感じる場所があれば教えてください。",
            sub_hint_ja="桜並木や川沿い、緑道、公園など、地図に追加して評価してください。",
            input_placeholder="例：呑川沿い、多摩川台公園など",
            recommended_points=2,
            requires_map_pin=True,
        )
    )

    # 6. 安心・危ない道
    themes.append(
        SpotThemeSpec(
            topic_code="SAFETY_DISASTER",
            short_label="🛡️ 安心・危ない道",
            title="安心な通りや、ヒヤッとする交差点",
            mode="MAP_SPOTS",
            prompt_ja="普段通る道で「明るくて安心な通り」や、逆に「夜にはあまり通りたくない道や車が多くてヒヤッとする交差点」があれば教えてください。",
            sub_hint_ja="通りの名前や「〇〇交差点」と入力するか、地図上の「＋地図タップで追加」から直接ピンを立てて☀️☁️☔評価してください。",
            input_placeholder="例：〇〇商店街、環八の交差点など",
            recommended_points=2,
            requires_map_pin=True,
        )
    )

    # 7. 暮らし全般 - 要望 (通勤者以外、ただし全員に聞く指示あり)
    themes.append(
        SpotThemeSpec(
            topic_code="LOCAL_CHALLENGES_NEEDS",
            short_label="💡 街への要望",
            title="この街で「ここがもう少しこうだったら」「こんなお店・施設が欲しい」と思うこと",
            mode="ITEM_CARDS",
            prompt_ja="この街で「ここがもう少しこうだったら」「こんなお店・施設が欲しい」と思うことを教えてください（特定の場所があれば地図からも追加できます）。",
            sub_hint_ja="駅前の駐輪場が少ない、役所がいつも混んでいるなど（自由回答）",
            recommended_points=2,
            requires_map_pin=False,
            preset_items=[
                SpotPresetItemSpec(
                    preset_id="NEEDS_FREE",
                    title="街への要望・欲しい施設",
                    placeholder="自由回答でご記入ください",
                    requires_weather_rating=False,
                )
            ]
        )
    )

    # 8. 暮らし全般 - 通勤 (通勤者)
    if working:
        themes.append(
            SpotThemeSpec(
                topic_code="COMMUTE_FREE",
                short_label="🚃 通勤について",
                title="朝の通勤に使う駅や向かう駅、混雑度合い",
                mode="ITEM_CARDS",
                prompt_ja="朝の通勤には蒲田駅、または梅屋敷駅の何時台の電車で何駅に向かうか、また混雑度合いを教えてください。",
                sub_hint_ja="通勤で使う駅と勤務先の駅について（自由回答）",
                recommended_points=2,
                requires_map_pin=False,
                preset_items=[
                    SpotPresetItemSpec(
                        preset_id="COMMUTE_FREE",
                        title="通勤ルートと混雑状況",
                        placeholder="何時台の電車でどこへ向かうか、混み具合など",
                        requires_weather_rating=False,
                    )
                ]
            )
        )

    # 9. 暮らし全般 - 住んだ理由 (賃貸メインだが全員)
    themes.append(
        SpotThemeSpec(
            topic_code="REASON_FOR_LIVING",
            short_label="🏠 住んだ理由",
            title="この街に住んだ理由",
            mode="ITEM_CARDS",
            prompt_ja="この街に住んだ理由を教えてください。",
            sub_hint_ja="新たに住まいを探すなら、また蒲田周辺を選びますか？それとも他の場所ですか？（自由回答）",
            recommended_points=2,
            requires_map_pin=False,
            preset_items=[
                SpotPresetItemSpec(
                    preset_id="REASON_FREE",
                    title="住んだ理由と今後の住み替え意向",
                    placeholder="住んだ決め手や、次に引っ越すならどこが良いかなど",
                    requires_weather_rating=False,
                )
            ]
        )
    )

    # 10. リラックススポット
    themes.append(
        SpotThemeSpec(
            topic_code="RELAX_SPOTS",
            short_label="☕ リラックス",
            title="馴染みの喫茶店・飲食店・銭湯など",
            mode="MAP_SPOTS",
            prompt_ja="馴染みの喫茶店・飲食店・銭湯など、休日や空いた時間に立ち寄りたくなる癒しのスポットを教えてください。",
            sub_hint_ja="最近変わってしまって残念な場所なども歓迎です。",
            input_placeholder="例：〇〇喫茶店、近所の銭湯など",
            recommended_points=2,
            requires_map_pin=True,
        )
    )

    # 11. 歴史・行事
    themes.append(
        SpotThemeSpec(
            topic_code="HISTORY_CULTURE",
            short_label="⛩️ 歴史・行事",
            title="神社仏閣やお祭りなど、地域の歴史や文化を感じるスポット",
            mode="MAP_SPOTS",
            prompt_ja="神社仏閣やお祭りなど、地域の歴史や文化を感じるスポットがあれば教えてください。",
            input_placeholder="例：〇〇神社、〇〇のお祭り会場など",
            recommended_points=2,
            requires_map_pin=True,
        )
    )

    # 12. 防災
    themes.append(
        SpotThemeSpec(
            topic_code="DISASTER_PREVENTION",
            short_label="🌊 防災・水害",
            title="災害や水害が心配な場所",
            mode="MAP_SPOTS",
            prompt_ja="災害や・水害が心配な場所はありますか？",
            input_placeholder="例：〇〇川の近く、低い土地など",
            recommended_points=2,
            requires_map_pin=True,
        )
    )

    # 13. 子育て全般 (子育て中 or 卒業世代女性)
    if is_childcare_or_grad_woman:
        themes.append(
            SpotThemeSpec(
                topic_code="CHILDCARE_OVERALL",
                short_label="👶 子育て環境",
                title="この街は、子育てをする場所としては、どう感じますか？",
                mode="ITEM_CARDS",
                prompt_ja="この街は、子育てをする場所としては、どう感じますか？",
                sub_hint_ja="自由回答",
                recommended_points=2,
                requires_map_pin=False,
                preset_items=[
                    SpotPresetItemSpec(
                        preset_id="CHILDCARE_FREE",
                        title="街の子育て環境について",
                        placeholder="子育てしやすさや、感じる課題など",
                        requires_weather_rating=False,
                    )
                ]
            )
        )

    # 14. 子育て - 小学校 (小学生の子がいる世帯 MUST)
    if show_elem:
        themes.append(
            SpotThemeSpec(
                topic_code="ELEMENTARY_SCHOOL_FREE",
                short_label="🎒 小学校",
                title=f"お子さんが{elem_verb}小学校",
                mode="ITEM_CARDS",
                prompt_ja=f"{elem_verb}小学校についてお聞きします。お子さんが{elem_verb}小学校は、どんな学校だと感じていますか？通わせてみての感想を教えてください。",
                sub_hint_ja="自由回答",
                recommended_points=2,
                requires_map_pin=False,
                preset_items=[
                    SpotPresetItemSpec(
                        preset_id="ELEM_FREE",
                        title="小学校の感想",
                        placeholder="学校の雰囲気や良い点、気になる点など",
                        requires_weather_rating=False,
                    )
                ]
            )
        )

    # 15. 子育て - 中学校 (中学生の子がいる世帯 MUST)
    if show_jh:
        themes.append(
            SpotThemeSpec(
                topic_code="JUNIOR_HIGH_SCHOOL_FREE",
                short_label="🏫 中学校",
                title=f"お子さんが{jh_verb}中学校",
                mode="ITEM_CARDS",
                prompt_ja=f"{jh_verb}中学校についてお聞きします。どんな学校だと感じていますか？通わせてみての感想を教えてください。",
                sub_hint_ja="自由回答",
                recommended_points=2,
                requires_map_pin=False,
                preset_items=[
                    SpotPresetItemSpec(
                        preset_id="JH_FREE",
                        title="中学校の感想",
                        placeholder="学校の雰囲気や良い点、気になる点など",
                        requires_weather_rating=False,
                    )
                ]
            )
        )

    # 16. 子育て - 公園・散歩道 (子育て世帯 MUST)
    if has_kids_any:
        themes.append(
            SpotThemeSpec(
                topic_code="CHILDCARE_PARKS_DINING",
                short_label="🌳 公園・散歩道",
                title="お子様とよく行く公園や散歩道",
                mode="MAP_SPOTS",
                prompt_ja="お子様とよく行く公園や散歩道などがあれば教えてください。",
                input_placeholder="例：〇〇公園、〇〇緑道など",
                recommended_points=2,
                requires_map_pin=True,
            )
        )

    # 2026-12-11方針：ランダム間引きはしない。属性で決まるテーマ（ペット・通勤・子育て・学校）を
    # 含め、該当するテーマはすべて出す。所要時間は SPOT_MIN_COMPLETE_POINTS（途中で完了できる点数）で
    # 調整する。seed は互換のため受け取るだけ。
    del seed
    return themes


def _ensure_preset_drafts_for_topic(state: SpotSurveyState, topic_code: str) -> None:
    theme = next((t for t in state.themes if t.topic_code == topic_code), None)
    if not theme or not theme.preset_items:
        return
    existing_preset_ids = {
        c.preset_id for c in state.draft_cards if c.topic_code == topic_code and c.preset_id
    }
    for preset in theme.preset_items:
        if preset.preset_id in existing_preset_ids:
            continue
        already_saved = next(
            (e for e in state.entries if e.topic_code == topic_code and e.preset_id == preset.preset_id),
            None,
        )
        state.draft_cards.append(
            SpotDraftCard(
                card_id=f"PRESET-{topic_code}-{preset.preset_id}",
                topic_code=topic_code,
                entry_kind="ITEM_EVAL",
                preset_id=preset.preset_id,
                spot_name=preset.title,
                subtitle=preset.subtitle,
                placeholder=preset.placeholder,
                requires_weather_rating=preset.requires_weather_rating,
                match_status="NO_PIN_NEEDED",
                rating=already_saved.rating if already_saved else None,
                comment=already_saved.comment_text if already_saved else "",
                saved_entry_id=already_saved.entry_id if already_saved else None,
            )
        )


SPOT_TOTAL_POINTS = 30
# 追い質問を出すテーマ（2026-12-15決定：学校・子育て・安心な道・住んだ理由）。ほかのテーマは☔の回答があるときだけ
FOLLOWUP_TOPICS = {
    "ELEMENTARY_SCHOOL_FREE",
    "JUNIOR_HIGH_SCHOOL_FREE",
    "CHILDCARE_OVERALL",
    "CHILDCARE_PARKS_DINING",
    "SAFETY_DISASTER",
    "REASON_FOR_LIVING",
}
# 追い質問で聞くとよい観点（同じ観点の繰り返しを避けるため、テーマごとに候補を用意）
_FOLLOWUP_ANGLES: Dict[str, List[str]] = {
    "SAFETY_DISASTER": ["子どもや家族が一人で歩くときの安心感", "夜道の明るさや見通し", "車や自転車との距離感", "どう変われば安心して歩けるか"],
    "ELEMENTARY_SCHOOL_FREE": ["先生や学校の雰囲気", "通学路の安全", "行事や保護者同士のつながり", "学童や放課後の過ごし方"],
    "JUNIOR_HIGH_SCHOOL_FREE": ["学校の雰囲気や校風", "部活動", "通学のしやすさ", "進路や勉強のサポート"],
    "CHILDCARE_OVERALL": ["困ったときに頼れる人や場所", "区の支援や制度の使い心地", "保育園や幼稚園のこと", "子育てでこの街に感謝していること"],
    "CHILDCARE_PARKS_DINING": ["子どもが喜ぶ遊び場や設備", "子連れでも気兼ねしないお店", "トイレや授乳室などの使い勝手", "ほかの家族との出会い"],
    "REASON_FOR_LIVING": ["決め手になった理由", "比べたほかのエリア", "住んでみて想像と違ったこと"],
}
_FOLLOWUP_ANGLES_DEFAULT = ["使っている場面や誰と行くか", "ほかの場所との使い分け", "印象に残っている体験", "どう変わればもっと良くなるか"]

# 評価の理由・自由回答の最低文字数（一言コメントを避ける）
MIN_COMMENT_CHARS = 30
# 同じ質問の2か所目以降は、書きやすいよう少し短くてもよい
MIN_COMMENT_CHARS_EXTRA = 15

# ボーナス：同じ質問の2か所目以降のスポット1か所につき +1pt（＝50円）
BONUS_YEN_PER_POINT = 50
BONUS_MAX_POINTS = 10  # 全体の上限（＝+500円）
BONUS_MAX_PER_THEME = 3  # 1つの質問でもらえる上限（2〜4か所目）


def allocate_theme_points(themes: List[SpotThemeSpec], total: int = SPOT_TOTAL_POINTS) -> None:
    """その人に出るテーマ数で total を割り振る（全テーマに答えるとちょうど total になる）。"""
    n = len(themes)
    if n == 0:
        return
    base, rem = divmod(total, n)
    for i, t in enumerate(themes):
        t.theme_points = base + (1 if i < rem else 0)


def compute_earned_points(state: SpotSurveyState) -> int:
    """答えたテーマ（スポット評価・自由回答が1件以上あるテーマ）のポイントの合計."""
    covered = {
        e.topic_code for e in state.entries if e.entry_kind in ("SPOT_EVAL", "ITEM_EVAL")
    }
    return sum(int(t.theme_points or 0) for t in state.themes if t.topic_code in covered)


def compute_bonus_points(state: SpotSurveyState) -> int:
    """2か所目以降のスポット評価で入るボーナスpt（質問ごとに3pt、全体で10ptまで）."""
    per_theme: Dict[str, int] = {}
    for e in state.entries:
        if e.entry_kind == "SPOT_EVAL":
            per_theme[e.topic_code] = per_theme.get(e.topic_code, 0) + 1
    total = sum(min(BONUS_MAX_PER_THEME, max(0, n - 1)) for n in per_theme.values())
    return min(BONUS_MAX_POINTS, total)


def sync_bonus_fields(state: SpotSurveyState) -> int:
    state.bonus_points = compute_bonus_points(state)
    state.bonus_max_points = BONUS_MAX_POINTS
    state.bonus_max_per_theme = BONUS_MAX_PER_THEME
    state.bonus_yen_per_point = BONUS_YEN_PER_POINT
    return state.bonus_points


def _norm_for_compare(text: str) -> str:
    return re.sub(r"[\s\u3000、。,.!！?？・「」『』（）()〜~ー-]+", "", (text or "")).lower()


def init_spot_survey_state(
    profile: RespondentProfileInput, seed: Optional[str] = None
) -> SpotSurveyState:
    themes = build_spot_themes(profile, seed=seed)
    allocate_theme_points(themes)
    first_topic = themes[0].topic_code if themes else "SHOPPING_ERRANDS"
    # 全テーマに答えるとちょうど30pt。完了ラインも30pt（＝全テーマ回答）
    target_pts = SPOT_TOTAL_POINTS
    min_pts = SPOT_TOTAL_POINTS
    state = SpotSurveyState(
        target_points=target_pts,
        min_complete_points=min_pts,
        earned_points=0,
        active_topic_code=first_topic,
        attended_local_school_in_past=profile.attended_local_school_in_past,
        past_local_schools=list(profile.past_local_schools or []),
        themes=themes,
        draft_cards=[],
        entries=[],
        pending_followup=None,
        last_mascot_message=themes[0].prompt_ja if themes else "",
    )
    for th in themes:
        _ensure_preset_drafts_for_topic(state, th.topic_code)
    return state


def _normalize_mention_text(raw: str) -> str:
    s = (raw or "").strip()
    s = _LEADING_FILLER_RE.sub("", s).strip()
    s = _TRAILING_FILLER_RE.sub("", s).strip()
    for alias, canonical in _BRAND_NORMALIZATION_MAP:
        if alias == canonical or canonical.lower() in s.lower():
            # 既に正式名が入っている場合は置換しない（「まいばすけっと」→「まいばすけっとけっと」防止）
            continue
        if alias.lower() in s.lower():
            s = re.sub(re.escape(alias), canonical, s, flags=re.I)
    return s.strip(" 　「」『』（）()・、。")


def _match_place_against_dictionary(
    mention: str,
    known_places: List[AreaPlaceBriefItem],
    requires_map_pin: bool,
) -> Tuple[str, Optional[AreaPlaceBriefItem], List[DisambiguationCandidate]]:
    """地域辞書（61件）と照合し、MATCHED / AMBIGUOUS / NEEDS_PIN / NO_PIN_NEEDED を返す."""
    clean = _normalize_mention_text(mention)
    if not clean:
        return ("NEEDS_PIN" if requires_map_pin else "NO_PIN_NEEDED", None, [])

    clean_low = clean.lower()
    clean_nospace = re.sub(r"\s+", "", clean_low)
    exact_specific_hits: List[AreaPlaceBriefItem] = []
    partial_hits: List[AreaPlaceBriefItem] = []

    for p in known_places:
        specific_names = [n.strip() for n in [p.name, *(p.aliases or [])] if n and n.strip()]
        brand_names = [p.brand_group.strip()] if p.brand_group and p.brand_group.strip() else []
        is_bare_brand = any(re.sub(r"\s+", "", b.lower()) == clean_nospace for b in brand_names) or any(
            clean == ch for ch in _MULTI_BRANCH_CHAINS
        )
        if not is_bare_brand and any(
            re.sub(r"\s+", "", n.lower()) == clean_nospace for n in specific_names
        ):
            exact_specific_hits.append(p)
            continue
        all_names = [*specific_names, *brand_names]
        if any(
            (len(clean_nospace) >= 2 and clean_nospace in re.sub(r"\s+", "", n.lower()))
            or (len(re.sub(r"\s+", "", n)) >= 3 and re.sub(r"\s+", "", n.lower()) in clean_nospace)
            for n in all_names
        ):
            partial_hits.append(p)

    if len(exact_specific_hits) == 1:
        hit = exact_specific_hits[0]
        if hit.lat is not None and hit.lng is not None:
            return ("MATCHED", hit, [])

    # 同一チェーンで複数候補がある場合（例：「マルエツ」「まいばすけっと」「歓迎」）
    combined = list({p.place_id: p for p in [*exact_specific_hits, *partial_hits]}.values())

    if len(combined) == 1:
        hit = combined[0]
        # チェーン名単体で辞書に1店舗しか登録されていない場合でも、多店舗チェーンなら念のため候補確認も可能だが座標があれば自動ピン＋編集可にする
        if hit.lat is not None and hit.lng is not None:
            is_generic_chain = any(clean == ch for ch in _MULTI_BRANCH_CHAINS)
            if is_generic_chain:
                cand = DisambiguationCandidate(
                    place_id=hit.place_id,
                    name=hit.name,
                    location_hint=hit.location_hint,
                    lat=hit.lat,
                    lng=hit.lng,
                )
                return ("AMBIGUOUS", None, [cand])
            return ("MATCHED", hit, [])

    if len(combined) >= 2:
        cands = [
            DisambiguationCandidate(
                place_id=p.place_id,
                name=p.name,
                location_hint=p.location_hint,
                lat=p.lat,
                lng=p.lng,
            )
            for p in combined[:6]
        ]
        return ("AMBIGUOUS", None, cands)

    return ("NEEDS_PIN" if requires_map_pin else "NO_PIN_NEEDED", None, [])


_SAME_SITE_RADIUS_M = 300.0
_BRANCH_NAME_RE = re.compile(r"(店|支店|本店|号店)$")
_SITE_SUFFIX_RE = re.compile(
    r"[\s　]*(?:[0-9０-９一二三四五六七八九十]+号館|本館|新館|別館|東館|西館|南館|北館|地下|[0-9０-９]+階|救命救急センター|駐車場|入口|正面玄関).*$"
)


def _kata_to_hira(text: str) -> str:
    return "".join(chr(ord(ch) - 0x60) if "ァ" <= ch <= "ヶ" else ch for ch in text or "")


def _branch_words(mention: str, cands: List[DisambiguationCandidate]) -> str:
    """「マルエツ梅屋敷店」「梅屋敷のマルエツ」から、チェーン名を除いた支店の手がかり（「梅屋敷」）を取り出す."""
    flat = _kata_to_hira(re.sub(r"[\s　]+", "", mention or ""))
    names = [_kata_to_hira(re.sub(r"[\s　]+", "", c.name)) for c in cands]
    original = flat
    # 候補の名前に共通する頭の部分＝チェーン名
    prefix = names[0] if names else ""
    for n in names[1:]:
        while prefix and not n.startswith(prefix):
            prefix = prefix[:-1]
    for brand in [prefix, *[n.split(" ")[0] for n in names]]:
        if brand and len(brand) >= 2 and brand in flat:
            flat = flat.replace(brand, "")
            break
    flat = re.sub(r"^(の|にある|近くの)|(の|店|支店|駅前店|駅前)$", "", flat)
    flat = re.sub(r"(の|店|支店)$", "", flat)
    # チェーン名を取り除けなかった（「マイバス」のような略称だけ）ときは、支店の手がかりなし
    return "" if flat == original else flat


def _has_unmatched_branch_words(mention: str, cands: List[DisambiguationCandidate]) -> bool:
    """支店の手がかりがあるのに、辞書の候補のどれにも当てはまらない（＝辞書にない支店）か."""
    if not cands:
        return False
    words = _branch_words(mention, cands)
    if len(words) < 2:
        return False
    # 住所メモ（「南蒲田1丁目」等）とは偶然一致しやすいので、店の名前だけで判定する
    return not any(words in _kata_to_hira(re.sub(r"[\s　]+", "", c.name)) for c in cands)


def _branch_overlap_score(mention: str, name: str, hint: str = "") -> int:
    words = re.sub(r"[\s　]+", "", mention or "")
    target = re.sub(r"[\s　]+", "", (name or "") + (hint or ""))
    return sum(1 for i in range(len(words) - 1) if words[i : i + 2] in target)


def _distance_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _site_base_name(name: str) -> str:
    """「東邦大学医療センター大森病院3号館地下」→「東邦大学医療センター大森病院」のように建物内の区分を落とす."""
    base = _SITE_SUFFIX_RE.sub("", name or "").strip()
    return base or (name or "")


def _collapse_same_site(cands: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """同じ施設の別棟・入口・テナント（近距離で別々に出てくるもの）を1件にまとめる.

    1件目の候補から半径300m以内の候補は同じ場所とみなす。ただし「〇〇店」同士で名前が違うもの
    （近くにあるチェーンの別店舗）は別の場所として残す。
    """
    groups: List[Dict[str, Any]] = []
    for c in cands:
        merged = False
        for g in groups:
            head = g["items"][0]
            if _distance_m(head["lat"], head["lng"], c["lat"], c["lng"]) > _SAME_SITE_RADIUS_M:
                continue
            both_branches = bool(_BRANCH_NAME_RE.search(head["name"])) and bool(_BRANCH_NAME_RE.search(c["name"]))
            if both_branches and _site_base_name(head["name"]) != _site_base_name(c["name"]):
                continue
            g["items"].append(c)
            merged = True
            break
        if not merged:
            groups.append({"items": [c]})
    out: List[Dict[str, Any]] = []
    for g in groups:
        head = dict(g["items"][0])
        if len(g["items"]) > 1:
            bases = [_site_base_name(x["name"]) for x in g["items"]]
            # 共通の施設名があればそれを表示名にする（無ければ1件目の名前）
            common = os.path.commonprefix(bases).strip(" 　・-（(")
            head["name"] = common if len(common) >= 4 else _site_base_name(head["name"])
        out.append(head)
    return out


def _split_on_spaces_keep_branches(part: str) -> List[str]:
    """空白・句点で分けつつ、「蒲田駅前店」のような支店名は直前の名前にくっつける."""
    tokens = [t for t in _SPACE_SPLIT_RE.split(part) if t]
    merged: List[str] = []
    for tok in tokens:
        if merged and (_BRANCH_SUFFIX_RE.match(tok) or _NAME_PREFIX_RE.search(merged[-1])):
            merged[-1] = f"{merged[-1]} {tok}"
        else:
            merged.append(tok)
    return merged


def _split_by_known_names(part: str, known_names: List[str]) -> List[str]:
    """「マルエツオーケー」のように区切りなしで続けて書かれた場合、辞書の名前で切り分ける."""
    compact = re.sub(r"\s+", "", part)
    if len(compact) < 4 or not known_names:
        return [part]
    hits: List[Tuple[int, int, str]] = []
    for name in sorted({n for n in known_names if len(n) >= 2}, key=len, reverse=True):
        start = 0
        while True:
            idx = compact.find(name, start)
            if idx < 0:
                break
            if not any(idx < e and idx + len(name) > b for b, e, _ in hits):
                hits.append((idx, idx + len(name), name))
            start = idx + len(name)
    if len(hits) < 2:
        return [part]
    hits.sort()
    covered = sum(e - b for b, e, _ in hits)
    # 辞書名で全体のほとんど（8割以上）が説明できる時だけ分割する
    if covered < len(compact) * 0.8:
        return [part]
    return [n for _, _, n in hits]


def split_raw_spot_mentions(raw_input: str, known_names: Optional[List[str]] = None) -> List[str]:
    known = [n for n in (known_names or []) if n]
    known_compact = {re.sub(r"[\s\u3000]+", "", n) for n in known}
    cleaned: List[str] = []
    for p in _SPLIT_DELIM_RE.split(raw_input or ""):
        if not p or not p.strip():
            continue
        compact = re.sub(r"[\s\u3000]+", "", p.strip())
        # 空白を除くと辞書の名前そのもの（「東邦大学医療センター 大森病院」等）なら分けない
        pieces = [p.strip()] if compact and compact in known_compact else _split_on_spaces_keep_branches(p.strip())
        for q in pieces:
            for r in _split_by_known_names(q, known):
                norm = _normalize_mention_text(r)
                if norm and len(norm) <= 60 and norm not in cleaned:
                    cleaned.append(norm)
    return cleaned[:8]


def _looks_like_sentence(mention: str) -> bool:
    """名前ではなく文章っぽい（AIで場所名を取り出した方がよい）かどうか."""
    m = mention or ""
    return len(m) >= 14 or any(
        k in m for k in ("行って", "使って", "たり", "ので", "けど", "から", "よく", "には", "へは", "ている", "てる")
    )


def _scrub_text_and_flags(raw: str) -> Tuple[str, bool, List[str]]:
    cleaned, pii_masked = scrub_respondent_pii(raw or "")
    flags = detect_prompt_injection(raw or "")
    return cleaned, pii_masked, flags


def _parse_wm_from_srow(srow: Dict[str, Any]) -> SessionWorkingMemory:
    raw_val = srow.get("working_memory_json")
    if isinstance(raw_val, SessionWorkingMemory):
        return raw_val
    if isinstance(raw_val, str):
        data = json.loads(raw_val) if raw_val.strip() else {}
    elif isinstance(raw_val, dict):
        data = raw_val
    else:
        data = {}
    return SessionWorkingMemory.model_validate(data)


def _parse_rw_from_srow(srow: Dict[str, Any], base_yen: int) -> RewardSummary:
    raw_val = srow.get("reward_summary_json")
    if isinstance(raw_val, RewardSummary):
        return raw_val
    if isinstance(raw_val, str):
        data = json.loads(raw_val) if raw_val.strip() else {}
    elif isinstance(raw_val, dict):
        data = raw_val
    else:
        data = {}
    if not data:
        return RewardSummary(base_amount_yen=base_yen)
    return RewardSummary.model_validate(data)


class SpotEvalService:
    def __init__(self, repo: InterviewRepository, gateway: MultiLLMGateway) -> None:
        self.repo = repo
        self.gateway = gateway

    def _load_active_session_context(
        self, session_id: str, allow_ended: bool = False
    ) -> Tuple[Dict[str, Any], Any, RespondentProfileInput, SessionWorkingMemory, SpotSurveyState]:
        srow = self.repo.get_session_raw(session_id)
        if not allow_ended and str(srow.get("state")) in _ENDED_STATES:
            raise InterviewAppError(
                ErrorCode.SESSION_STATE_CONFLICT,
                "このアンケートはすでに完了しています。",
                status_code=409,
            )
        camp = self.repo.get_campaign(str(srow["campaign_id"]))
        if camp is None:
            raise InterviewAppError(ErrorCode.CAMPAIGN_NOT_OPEN, "キャンペーンが見つかりません。", 404)
        profile = self.repo.get_profile(session_id) or RespondentProfileInput()
        wm = _parse_wm_from_srow(srow)
        if wm.spot_survey_state is None:
            wm.spot_survey_state = init_spot_survey_state(profile, seed=session_id)
        st = wm.spot_survey_state
        # 旧方式（スポット1件ごとのポイント）で始まったセッションも、テーマごとのポイントに揃える
        if st.themes and sum(int(t.theme_points or 0) for t in st.themes) != SPOT_TOTAL_POINTS:
            allocate_theme_points(st.themes)
            st.target_points = SPOT_TOTAL_POINTS
            st.min_complete_points = SPOT_TOTAL_POINTS
        sync_bonus_fields(st)
        return srow, camp, profile, wm, st

    def _recompute_points_and_rewards(
        self,
        srow: Dict[str, Any],
        camp: Any,
        profile: RespondentProfileInput,
        wm: SessionWorkingMemory,
        state: SpotSurveyState,
        is_completed_override: bool = False,
    ) -> RewardSummary:
        total_pts = compute_earned_points(state)
        state.earned_points = total_pts
        bonus_pts = sync_bonus_fields(state)
        total_chars = sum(len(e.comment_text or "") for e in state.entries)
        wm.SubstantiveTurnCount = total_pts
        wm.total_respondent_chars = total_chars

        covered = {e.topic_code for e in state.entries}
        wm.covered_topics = [t.topic_code for t in state.themes if t.topic_code in covered]

        pol = camp.interview_policy
        meets = total_pts >= state.min_complete_points
        is_completed = is_completed_override or (str(srow.get("state")) in _ENDED_STATES)
        existing_rw = _parse_rw_from_srow(srow, pol.base_reward_yen)
        attends_target = respondent_attends_target_school(profile, camp.area_brief)

        # ボーナスは30pt（全部の質問に回答）を達成した人だけに加算
        bonus_yen = bonus_pts * BONUS_YEN_PER_POINT if meets else 0
        if is_completed and meets:
            reason = (
                f"合計 {total_pts} ポイントのご協力をいただき、謝礼 {pol.base_reward_yen:,}円分"
                + (f"＋ボーナス {bonus_yen:,}円分（合計 {pol.base_reward_yen + bonus_yen:,}円分）" if bonus_yen else "")
                + "のデジタルギフト対象として確定しました。"
            )
        elif meets:
            reason = (
                f"現在 {total_pts} ポイント達成！（謝礼条件クリア済みです。目安 {state.target_points} ポイントまで続けることも、完了へ進むこともできます）"
            )
        else:
            remain = max(0, state.min_complete_points - total_pts)
            reason = (
                f"現在 {total_pts} / 目標 {state.target_points} ポイント（あと {remain} ポイント以上で謝礼 {pol.base_reward_yen:,}円分の達成ラインに到達します）"
            )

        return RewardSummary(
            eligible=bool(is_completed and meets),
            reward_tier="BASE_COMPLETED" if (is_completed and meets) else "NONE",
            base_amount_yen=pol.base_reward_yen,
            bonus_stage_enabled=False,
            bonus_amount_yen=bonus_yen,
            earned_amount_yen=(pol.base_reward_yen + bonus_yen) if (is_completed and meets) else 0,
            substantive_turns=total_pts,
            required_substantive_turns=state.min_complete_points,
            total_respondent_chars=total_chars,
            required_chars_total=pol.min_substantive_chars_total,
            meets_substance_threshold=meets,
            last_turn_short_warning=wm.last_turn_short_warning,
            bonus_completed=False,
            transparent_reason_ja=reason,
            vault_claim_submitted=existing_rw.vault_claim_submitted,
            vault_receipt_id=existing_rw.vault_receipt_id,
            followup_interview_eligible=bool(pol.followup_interview_enabled and attends_target),
            followup_interview_incentive_yen=pol.followup_interview_incentive_yen,
            followup_interview_duration_ja=pol.followup_interview_duration_ja,
            followup_interview_formats=list(pol.followup_interview_formats),
            followup_interview_description_ja=pol.followup_interview_description_ja,
            followup_interview_opt_in=existing_rw.followup_interview_opt_in,
            followup_preferred_format=existing_rw.followup_preferred_format,
        )

    def _persist_spot_state(
        self,
        session_id: str,
        srow: Dict[str, Any],
        camp: Any,
        profile: RespondentProfileInput,
        wm: SessionWorkingMemory,
        state: SpotSurveyState,
        new_session_state: Optional[SessionState] = None,
    ) -> RewardSummary:
        wm.spot_survey_state = state
        is_comp = new_session_state == SessionState.COMPLETED
        rw = self._recompute_points_and_rewards(
            srow, camp, profile, wm, state, is_completed_override=is_comp
        )
        target_session_state = new_session_state or SessionState(str(srow["state"]))
        target_turn_state = (
            TurnState.SESSION_COMPLETED if is_comp else TurnState.AWAITING_RESPONDENT
        )
        updates: Dict[str, Any] = {
            "state": target_session_state.value,
            "turn_state": target_turn_state.value,
            "active_topic_code": state.active_topic_code,
            "working_memory_json": wm.model_dump(mode="json"),
            "reward_summary_json": rw.model_dump(mode="json"),
        }
        if is_comp:
            updates["completed_at"] = utc_now_iso()
        self.repo.update_session_fields(session_id, updates)
        return rw

    async def parse_and_add_spots(
        self,
        session_id: str,
        req: SpotParseRequest,
        build_view_fn: Any,
    ) -> SessionView:
        srow, camp, profile, wm, state = self._load_active_session_context(session_id)
        if len(state.draft_cards) >= 50:
            raise InterviewAppError(
                ErrorCode.VALIDATION_ERROR,
                "1回のアンケートで追加できるスポット数の上限（50件）に達しました。既存のカードを評価するか完了へお進みください。",
                400,
            )
        cleaned_raw, _, _ = _scrub_text_and_flags(req.raw_input)
        cleaned_input = cleaned_raw.strip()
        if not cleaned_input:
            raise InterviewAppError(ErrorCode.VALIDATION_ERROR, "場所やお店の名前を入力してください。", 400)

        theme = next((t for t in state.themes if t.topic_code == req.topic_code), None)
        if theme is None:
            theme = state.themes[0]
        state.active_topic_code = theme.topic_code

        # 地域辞書：内蔵の辞書＋さくら環境調査システムの最新施設（設定されている場合）
        known_places = await asyncio.to_thread(effective_known_places, camp.area_brief.known_places)
        known_names: List[str] = []
        for kp in known_places:
            known_names.extend(n.strip() for n in [kp.name, kp.brand_group, *(kp.aliases or [])] if n and n.strip())
        mentions = split_raw_spot_mentions(cleaned_input, known_names)
        # 文章で書かれた場合（「駅前のマルエツによく行って、週末はオーケーに行きます」等）はAIで場所名を取り出す
        if any(_looks_like_sentence(m) for m in mentions):
            ai_names = await self.gateway.extract_spot_names(theme.prompt_ja, [cleaned_input])
            ai_mentions = [_normalize_mention_text(n) for n in ai_names if _normalize_mention_text(n)]
            if ai_mentions:
                mentions = list(dict.fromkeys(ai_mentions))[:8]

        if not mentions:
            mentions = [_normalize_mention_text(cleaned_input)[:50]]

        existing_names = {
            c.spot_name.lower()
            for c in state.draft_cards
            if c.topic_code == theme.topic_code and c.entry_kind == "SPOT_EVAL"
        }
        added_count = 0
        flagged_count = 0

        # このテーマですでに登録済み・入力済みの名前は、二重に作らない
        taken_names = {
            _norm_for_compare(c.spot_name) for c in state.draft_cards if c.topic_code == theme.topic_code
        } | {
            _norm_for_compare(e.spot_name)
            for e in state.entries
            if e.topic_code == theme.topic_code and e.entry_kind == "SPOT_EVAL"
        }
        dup_mentions = [m for m in mentions if m and _norm_for_compare(m) in taken_names]
        mentions = [m for m in mentions if m and _norm_for_compare(m) not in taken_names]
        if dup_mentions and not mentions:
            raise InterviewAppError(
                ErrorCode.VALIDATION_ERROR,
                f"「{'」「'.join(dup_mentions[:3])}」はこの質問ですでに登録されています。別の場所を教えてください。",
                400,
            )

        # 地域辞書と照合し、辞書にない場所は Google Places で候補を探す（APIキー設定時のみ）
        matches = [
            (m, *_match_place_against_dictionary(m, known_places, theme.requires_map_pin))
            for m in mentions
            if m
        ]
        gmaps_key = (settings.GOOGLE_MAPS_API_KEY or "").strip()
        google_hits: Dict[str, List[Dict[str, Any]]] = {}
        # 辞書にない場所に加えて、「マルエツ梅屋敷店」のようにチェーン名は辞書にあるが
        # その支店が辞書にない場合も Google で探す
        unknown = [
            m
            for m, st, _, cands in matches
            if st == "NEEDS_PIN" or (st == "AMBIGUOUS" and _has_unmatched_branch_words(m, cands))
        ]
        if gmaps_key and unknown:
            c_lat, c_lng = resolve_zone_map_center(profile, camp.area_brief)
            results = await asyncio.gather(
                *(search_google_place_candidates(m, c_lat, c_lng, gmaps_key) for m in unknown),
                return_exceptions=True,
            )
            for m, res in zip(unknown, results):
                if isinstance(res, list) and res:
                    google_hits[m] = res

        new_cards: List[SpotDraftCard] = []
        for m, status, matched_place, cands in matches:
            g = _collapse_same_site(google_hits.get(m) or [])
            if status == "AMBIGUOUS" and g:
                # 辞書の候補（同じチェーンの別の店）と Google の候補をまとめ、入力に近い名前を先頭にする
                dict_cands = list(cands or [])
                g_cands = [
                    DisambiguationCandidate(
                        place_id=c["place_id"], name=c["name"], location_hint=c["address"], lat=c["lat"], lng=c["lng"]
                    )
                    for c in g
                    if not any(
                        dc.lat is not None
                        and dc.lng is not None
                        and _distance_m(dc.lat, dc.lng, c["lat"], c["lng"]) < 80
                        for dc in dict_cands
                    )
                ]
                merged = sorted(
                    [*g_cands, *dict_cands], key=lambda c: -_branch_overlap_score(m, c.name, c.location_hint)
                )
                status, cands, g = "AMBIGUOUS", merged[:6], []
            g_single = g[0] if len(g) == 1 else None
            if len(g) > 1:
                status = "AMBIGUOUS"
                cands = [
                    DisambiguationCandidate(
                        place_id=c["place_id"], name=c["name"], location_hint=c["address"], lat=c["lat"], lng=c["lng"]
                    )
                    for c in g
                ]
            elif g_single:
                status = "MATCHED"
            display_name = matched_place.name if matched_place else (g_single["name"] if g_single else m)
            if display_name.lower() in existing_names:
                continue
            existing_names.add(display_name.lower())
            if status in ("NEEDS_PIN", "AMBIGUOUS"):
                flagged_count += 1
            card = SpotDraftCard(
                card_id=f"CARD-{uuid.uuid4().hex[:10].upper()}",
                topic_code=theme.topic_code,
                entry_kind="SPOT_EVAL",
                raw_mention=m,
                spot_name=display_name,
                subtitle=(
                    f"📍 地域辞書一致：{matched_place.location_hint or matched_place.category}"
                    if matched_place
                    else f"📍 Google地図で見つかりました：{g_single['address']}（違う場合は地図をタップして直せます）"
                    if g_single
                    else (
                        "📍 複数店舗があります — 下の候補から選ぶか地図をタップしてください"
                        if status == "AMBIGUOUS"
                        else (
                            "🚩 地域辞書にないスポット — 上の地図をタップして場所を指定してください"
                            if status == "NEEDS_PIN"
                            else "✏️ 評価とコメントを入力してください（地図ピンは任意）"
                        )
                    )
                ),
                placeholder="この場所の☀️良い点・☁️微妙な点・☔改善してほしい理由などを自由にお書きください",
                requires_weather_rating=True,
                match_status=status,
                place_id=matched_place.place_id if matched_place else (g_single["place_id"] if g_single else None),
                lat=matched_place.lat if matched_place else (g_single["lat"] if g_single else None),
                lng=matched_place.lng if matched_place else (g_single["lng"] if g_single else None),
                candidates=cands,
            )
            new_cards.append(card)
            added_count += 1

        if new_cards:
            # 入力した順（古い→新しい）に並べる。画面のカード・ピン番号もこの順になる
            state.draft_cards = [*state.draft_cards, *new_cards]

        if added_count > 0:
            if flagged_count > 0:
                state.last_mascot_message = (
                    f"{added_count}件のスポットカードを追加しました！🚩マークが付いた場所は、上の地図をタップしてピンを立ててから☀️☁️☔評価を入れてくださいね。"
                )
            else:
                state.last_mascot_message = (
                    f"{added_count}件のスポットを地図にピン留めしました！それぞれ評価を選んで、理由を教えてください。"
                )

        self._persist_spot_state(session_id, srow, camp, profile, wm, state)
        return build_view_fn(session_id)

    def add_spot_from_map_tap(
        self,
        session_id: str,
        req: SpotMapTapAddRequest,
        build_view_fn: Any,
    ) -> SessionView:
        srow, camp, profile, wm, state = self._load_active_session_context(session_id)
        if len(state.draft_cards) >= 50:
            raise InterviewAppError(
                ErrorCode.VALIDATION_ERROR,
                "1回のアンケートで追加できるスポット数の上限（50件）に達しました。",
                400,
            )
        theme = next((t for t in state.themes if t.topic_code == req.topic_code), state.themes[0])
        state.active_topic_code = theme.topic_code
        scrub_name = _scrub_text_and_flags(req.spot_name or "")[0].strip()
        spot_label = scrub_name or "地図で指定したスポット（名前を入力してください）"

        card = SpotDraftCard(
            card_id=f"CARD-{uuid.uuid4().hex[:10].upper()}",
            topic_code=theme.topic_code,
            entry_kind="SPOT_EVAL",
            raw_mention=spot_label,
            spot_name=spot_label,
            subtitle=f"📍 地図ピン指定済み（{req.lat:.5f}, {req.lng:.5f}）",
            placeholder="この場所の名前を確認・入力し、☀️晴れ・☁️曇り・☔雨の理由を教えてください",
            requires_weather_rating=True,
            match_status="MATCHED",
            place_id=req.place_id,
            lat=req.lat,
            lng=req.lng,
        )
        state.draft_cards.append(card)
        state.last_mascot_message = "地図にピンを立てました！スポット名を確認して、☀️晴れ・☁️曇り・☔雨の評価とコメントを入れてください。"
        self._persist_spot_state(session_id, srow, camp, profile, wm, state)
        return build_view_fn(session_id)

    def assign_pin_to_card(
        self,
        session_id: str,
        req: SpotPinAssignRequest,
        build_view_fn: Any,
    ) -> SessionView:
        srow, camp, profile, wm, state = self._load_active_session_context(session_id)
        card = next((c for c in state.draft_cards if c.card_id == req.card_id), None)
        if card is None:
            raise InterviewAppError(ErrorCode.VALIDATION_ERROR, "対象のスポットカードが見つかりません。", 404)
        card.lat = req.lat
        card.lng = req.lng
        card.place_id = req.place_id
        card.match_status = "MATCHED"
        if req.spot_name and req.spot_name.strip():
            card.spot_name = _scrub_text_and_flags(req.spot_name.strip())[0][:120]
        card.subtitle = f"📍 場所を確定しました（{card.spot_name}）"
        state.last_mascot_message = f"「{card.spot_name}」の場所を地図にセットしました！続けて☀️☁️☔評価とコメントを保存してください。"
        self._persist_spot_state(session_id, srow, camp, profile, wm, state)
        return build_view_fn(session_id)

    def delete_draft_card(
        self,
        session_id: str,
        req: SpotCardDeleteRequest,
        build_view_fn: Any,
    ) -> SessionView:
        srow, camp, profile, wm, state = self._load_active_session_context(session_id)
        card = next((c for c in state.draft_cards if c.card_id == req.card_id), None)
        if card and card.saved_entry_id:
            raise InterviewAppError(
                ErrorCode.VALIDATION_ERROR,
                "保存済みの評価カードは削除できません（内容の書き換え・再保存は可能です）。",
                400,
            )
        state.draft_cards = [c for c in state.draft_cards if c.card_id != req.card_id]
        self._persist_spot_state(session_id, srow, camp, profile, wm, state)
        return build_view_fn(session_id)

    def select_theme(
        self,
        session_id: str,
        req: SpotThemeSelectRequest,
        build_view_fn: Any,
    ) -> SessionView:
        srow, camp, profile, wm, state = self._load_active_session_context(session_id)
        theme = next((t for t in state.themes if t.topic_code == req.topic_code), None)
        if theme is None:
            raise InterviewAppError(ErrorCode.VALIDATION_ERROR, "指定されたテーマが見つかりません。", 404)
        state.active_topic_code = theme.topic_code
        state.pending_followup = None
        _ensure_preset_drafts_for_topic(state, theme.topic_code)
        state.last_mascot_message = theme.prompt_ja
        self._persist_spot_state(session_id, srow, camp, profile, wm, state)
        return build_view_fn(session_id)

    @staticmethod
    def _pick_followup_target(state: SpotSurveyState, topic_code: str) -> Optional[SpotEvaluatedEntry]:
        """追い質問の対象を1件選ぶ：まだ追い質問をしていない回答のうち、☔→☁️→☀️の順、同じなら新しいもの."""
        asked = {
            e.parent_entry_id
            for e in state.entries
            if e.entry_kind == "FOLLOWUP_ANSWER" and e.parent_entry_id
        }
        if state.pending_followup:
            asked.add(state.pending_followup.parent_entry_id)
        pool = [
            e for e in state.entries
            if e.topic_code == topic_code and e.entry_kind != "FOLLOWUP_ANSWER" and e.entry_id not in asked
        ]
        if not pool:
            return None
        order = {"RAINY": 0, "CLOUDY": 1, "SUNNY": 2}
        indexed = list(enumerate(pool))
        indexed.sort(key=lambda t: (order.get(t[1].rating or "", 3), -t[0]))
        return indexed[0][1]

    async def _generate_ai_followup(
        self,
        profile: RespondentProfileInput,
        theme: SpotThemeSpec,
        entry: SpotEvaluatedEntry,
        same_topic_entries: List[SpotEvaluatedEntry],
        all_entries: Optional[List[SpotEvaluatedEntry]] = None,
    ) -> Tuple[str, str]:
        """評価内容に応じた温かい相槌＋1ポイント換算のピンポイント追い質問を Gemini 3.5 Flash で生成する."""
        weather_text = _WEATHER_JA.get(entry.rating or "", "コメント回答")
        other_spots = [
            f"{e.spot_name}({_WEATHER_BADGE.get(e.rating or '', '')})"
            for e in same_topic_entries
            if e.entry_id != entry.entry_id and e.entry_kind != "FOLLOWUP_ANSWER"
        ]
        other_str = "、".join(other_spots[:4]) if other_spots else "まだ他になし"
        
        # これまでにこのセッションで聞いた追い質問（同じ観点を繰り返さないため）
        asked_before = [
            e.question_text for e in (all_entries or []) if e.entry_kind == "FOLLOWUP_ANSWER" and e.question_text
        ][-6:]
        asked_str = "\n".join(f"- {q[:70]}" for q in asked_before) if asked_before else "（まだなし）"
        angles = _FOLLOWUP_ANGLES.get(theme.topic_code, _FOLLOWUP_ANGLES_DEFAULT)

        # テーマごとの必須の聞き方
        custom_directive = ""
        if theme.topic_code == "REASON_FOR_LIVING":
            custom_directive = (
                "※【必須】回答に出てきた決め手について『なぜそれが決め手になったのか』を具体的に聞き、"
                "あわせて『次に住まいを探すとしても今のエリアを選ぶか、その理由』も1問の中で聞いてください。"
            )
        elif theme.topic_code in ("ELEMENTARY_SCHOOL_FREE", "JUNIOR_HIGH_SCHOOL_FREE"):
            custom_directive = "※【必須】「お子さんが通っている習い事や塾はありますか？教室名と、そこを選んだ決め手」について聞いてください。"

        system_prompt = (
            "あなたは地域の暮らし調査『Area Voice』の親しみやすい聞き手（小梅ちゃん）です。\n"
            "回答者がこのテーマのスポット・項目をすべて答え終えました。その中の1件について、"
            "①短い自然な共感・相槌（1文・35文字以内）と、②具体的なエピソードや本音を引き出す『追い質問（1問のみ・80文字以内）』をJSONで返してください。\n"
            "【絶対ルール】\n"
            "1. 答えの例をカッコ書きなどで提示しない・誘導しない。\n"
            "2. 『これまでに聞いた追い質問』と同じ観点（例：混雑・時間帯・曜日）は二度と聞かない。\n"
            "3. 下の『このテーマで聞くとよい観点』から、回答者のコメントにまだ書かれていないものを1つ選んで聞く。\n"
            "4. 『☔だめ』の評価なら、困った具体的な体験か、どう変われば助かるかを聞く。\n"
            "5. 一言で終わらない聞き方にする（「どんなことがありましたか」「なぜそう感じますか」のように、場面や理由を話したくなる問いにする）。\n"
            "6. すでにコメントに書かれていることは聞き直さない。\n"
            f"{custom_directive}\n"
            '出力形式: {"empathy": "...", "followup_question": "..."} のJSONのみ。'
        )
        safe_spot = wrap_untrusted_respondent_text(entry.spot_name)
        safe_comment = wrap_untrusted_respondent_text(entry.comment_text)
        user_prompt = (
            f"テーマ: {theme.title}\n"
            f"世帯属性: 年代={profile.age_band}, 世帯={profile.household_type}, 子年齢帯={','.join(profile.child_school_stages or []) or 'なし'}, ペット={'あり' if profile.has_pets else 'なし'}\n"
            f"同テーマのほかの回答: {other_str}\n"
            f"今回の対象: {safe_spot}\n"
            f"つけた評価: {weather_text}\n"
            f"回答者のコメント: {safe_comment}\n"
            f"このテーマで聞くとよい観点: {'、'.join(angles)}\n"
            f"これまでに聞いた追い質問:\n{asked_str}\n"
        )

        try:
            res = await self.gateway.generate_structured_json(system_prompt, user_prompt, timeout_sec=9.0)
            if res and isinstance(res[0], dict):
                emp = str(res[0].get("empathy") or "").strip()[:80]
                fq = str(res[0].get("followup_question") or "").strip()[:140]
                if fq:
                    if not fq.endswith(("？", "?", "か。", "さい。")):
                        fq = fq.rstrip("。") + "？"
                    return (emp or "具体的なご意見ありがとうございます！", fq)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Spot followup LLM fallback err=%s", type(exc).__name__)

        # 決定論フォールバック
        if custom_directive:
            if theme.topic_code == "SHOPPING_EVERYDAY":
                return "ありがとうございます！", "ちなみに、小さいお子さんと一緒にお買い物に出かけやすいスポットはありますか？理由もあわせて教えてください。"
            if theme.topic_code == "REASON_FOR_LIVING":
                return "貴重なご意見ありがとうございます！", "もし次に引っ越すとしたら、また今のエリアを選びますか？それとも他の場所が良いですか？"
            if theme.topic_code in ("ELEMENTARY_SCHOOL_FREE", "JUNIOR_HIGH_SCHOOL_FREE"):
                return "ありがとうございます！", "お子さんが通っている習い事や塾はありますか？もしあれば、教室名とそこを選んだ決め手を教えてください。"

        if theme.topic_code == "REASON_FOR_LIVING":
            return (
                "貴重なお話をありがとうございます！",
                "その点が決め手になったのはなぜですか？また、次に住まいを探すとしても今のエリアを選びますか？その理由も教えてください。",
            )
        if entry.rating == "RAINY":
            return (
                f"「{entry.spot_name}」の率直なご意見、ありがとうございます。",
                f"「{entry.spot_name}」で実際に困ったのはどんなことでしたか？どう変われば助かるかもあわせて教えてください。",
            )
        angle = angles[len(asked_before) % len(angles)]
        return (
            f"「{entry.spot_name}」について教えていただきありがとうございます！",
            f"「{entry.spot_name}」について、{angle}という点で印象に残っていることがあれば、具体的に教えてください。",
        )

    async def evaluate_spot_card(
        self,
        session_id: str,
        req: SpotEvaluateRequest,
        build_view_fn: Any,
    ) -> SessionView:
        srow, camp, profile, wm, state = self._load_active_session_context(session_id)

        existing_turns = self.repo.list_turns(session_id)
        if any(t.client_turn_id == req.client_turn_id for t in existing_turns):
            return build_view_fn(session_id)

        card = next((c for c in state.draft_cards if c.card_id == req.card_id), None)
        # テーマはカード自身のテーマを正とする（画面から送られたテーマ名とずれていても、別テーマに記録しない）
        topic_for_card = card.topic_code if card else req.topic_code
        theme = next((t for t in state.themes if t.topic_code == topic_for_card), state.themes[0])

        clean_name = _scrub_text_and_flags(req.spot_name)[0].strip()
        if not clean_name or clean_name == "地図で指定したスポット（名前を入力してください）":
            raise InterviewAppError(
                ErrorCode.VALIDATION_ERROR,
                "スポット名（お店や場所の名前、または「駅前の公園」などの目印）を入力してください。",
                400,
            )

        requires_rating = card.requires_weather_rating if card else True
        if requires_rating and req.rating not in ("SUNNY", "CLOUDY", "RAINY"):
            raise InterviewAppError(
                ErrorCode.VALIDATION_ERROR,
                "☀️晴れ・☁️曇り・☔雨のいずれかを選択してください。",
                400,
            )

        clean_comment_raw, pii_masked, inj_flags = _scrub_text_and_flags(req.comment)
        clean_comment = clean_comment_raw.strip()
        n_chars = substantive_char_len(clean_comment)
        # 同じ質問ですでに別のスポットを評価済みなら、2か所目以降として短めでもOK
        _own_id = card.saved_entry_id if card else None
        _has_other_spot = any(
            e.topic_code == theme.topic_code and e.entry_kind == "SPOT_EVAL" and e.entry_id != _own_id
            for e in state.entries
        )
        min_chars = MIN_COMMENT_CHARS_EXTRA if (_has_other_spot and requires_rating) else MIN_COMMENT_CHARS
        if n_chars < min_chars:
            wm.last_turn_short_warning = True
            self._persist_spot_state(session_id, srow, camp, profile, wm, state)
            raise InterviewAppError(
                ErrorCode.VALIDATION_ERROR,
                (
                    f"評価の理由を、もう少し詳しく（{min_chars}文字以上）教えてください。あと {min_chars - n_chars} 文字です。"
                    if requires_rating
                    else f"ご回答を、もう少し詳しく（{min_chars}文字以上）教えてください。あと {min_chars - n_chars} 文字です。"
                ),
                400,
            )
        wm.last_turn_short_warning = False

        # 同じ内容のコピペ回答は受け付けない（ほかのカードとほぼ同じ文章）
        own_entry_id = card.saved_entry_id if card else None
        norm_c = _norm_for_compare(clean_comment)
        for e in state.entries:
            if e.entry_id == own_entry_id or not e.comment_text:
                continue
            ratio = difflib.SequenceMatcher(None, norm_c, _norm_for_compare(e.comment_text)).ratio()
            if ratio >= 0.9:
                raise InterviewAppError(
                    ErrorCode.VALIDATION_ERROR,
                    f"「{e.spot_name}」と同じ内容の回答です。この場所ならではの理由やエピソードを書いてください。",
                    400,
                )

        eff_lat = req.lat if req.lat is not None else (card.lat if card else None)
        eff_lng = req.lng if req.lng is not None else (card.lng if card else None)
        eff_place_id = req.place_id or (card.place_id if card else None)
        is_item_card = bool(card and card.entry_kind == "ITEM_EVAL")

        # 地図の質問では、場所（ピン）が決まっていないスポットは登録できない
        if not is_item_card and theme.mode != "ITEM_CARDS" and (eff_lat is None or eff_lng is None):
            raise InterviewAppError(
                ErrorCode.VALIDATION_ERROR,
                f"「{clean_name}」の場所が未確定です。候補ボタンを選ぶか、上の地図をタップしてピンを立ててから保存してください。",
                400,
            )

        # 同じテーマに同じ名前のスポットは二重登録しない
        if not is_item_card:
            norm_n = _norm_for_compare(clean_name)
            for e in state.entries:
                if (
                    e.topic_code == theme.topic_code
                    and e.entry_kind == "SPOT_EVAL"
                    and e.entry_id != own_entry_id
                    and (_norm_for_compare(e.spot_name) == norm_n or (eff_place_id and e.place_id == eff_place_id))
                ):
                    raise InterviewAppError(
                        ErrorCode.VALIDATION_ERROR,
                        f"「{e.spot_name}」はこの質問ですでに登録されています。別の場所を教えてください（不要ならこのカードを削除してください）。",
                        400,
                    )

        now_iso = utc_now_iso()
        is_update = bool(card and card.saved_entry_id)

        if is_update and card and card.saved_entry_id:
            existing_entry = next((e for e in state.entries if e.entry_id == card.saved_entry_id), None)
            if existing_entry:
                existing_entry.spot_name = clean_name
                existing_entry.rating = req.rating
                existing_entry.comment_text = clean_comment
                existing_entry.lat = eff_lat
                existing_entry.lng = eff_lng
                existing_entry.place_id = eff_place_id
                existing_entry.input_modality = req.input_modality
                card.spot_name = clean_name
                card.rating = req.rating
                card.comment = clean_comment
                card.lat = eff_lat
                card.lng = eff_lng
                card.place_id = eff_place_id
                state.last_mascot_message = f"「{clean_name}」の評価内容を更新しました！"
                self._persist_spot_state(session_id, srow, camp, profile, wm, state)
                return build_view_fn(session_id)

        pin_obj = (
            MapPinData(lat=eff_lat, lng=eff_lng, label=clean_name, pin_kind="STORE_OR_FACILITY")
            if eff_lat is not None and eff_lng is not None
            else None
        )
        badge = _WEATHER_BADGE.get(req.rating or "", "📝回答")
        formatted_answer = f"【{badge}｜{clean_name}】{clean_comment}"

        ans_turn, _, _ = self.repo.commit_respondent_turn_idempotent(
            session_id=session_id,
            client_turn_id=req.client_turn_id,
            topic_code=theme.topic_code,
            input_modality=req.input_modality,
            raw_text=formatted_answer,
            scrubbed_text=formatted_answer,
            pii_masked=pii_masked,
            prompt_injection_flags=inj_flags,
            updated_memory=wm,
            map_pin=pin_obj,
            map_pins=[pin_obj] if pin_obj else [],
        )

        # ポイントは「テーマ単位」：そのテーマで最初に決定した回答にテーマのポイントを付ける
        theme_already_answered = any(
            e.topic_code == theme.topic_code and e.entry_kind in ("SPOT_EVAL", "ITEM_EVAL")
            for e in state.entries
        )
        entry_points = 0 if theme_already_answered else int(theme.theme_points or 0)
        entry = SpotEvaluatedEntry(
            entry_id=f"ENT-{uuid.uuid4().hex[:10].upper()}",
            topic_code=theme.topic_code,
            entry_kind="ITEM_EVAL" if is_item_card else "SPOT_EVAL",
            preset_id=card.preset_id if card else None,
            spot_name=clean_name,
            place_id=eff_place_id,
            lat=eff_lat,
            lng=eff_lng,
            rating=req.rating,
            question_text=theme.prompt_ja,
            comment_text=clean_comment,
            input_modality=req.input_modality,
            points_awarded=entry_points,
            turn_id=ans_turn.turn_id,
            created_at=now_iso,
        )
        state.entries.append(entry)

        if card:
            card.spot_name = clean_name
            card.rating = req.rating
            card.comment = clean_comment
            card.lat = eff_lat
            card.lng = eff_lng
            card.place_id = eff_place_id
            card.match_status = "NO_PIN_NEEDED" if is_item_card else ("MATCHED" if pin_obj else "NO_PIN_NEEDED")
            card.saved_entry_id = entry.entry_id

        # AIの追い質問は、このテーマのカードをすべて評価し終えてから1問だけ出す（2026-12-15方針）。
        # まだ未評価のカードが残っている間は出さない。上限60ptまで課金保護。
        open_cards_left = [
            c for c in state.draft_cards
            if c.topic_code == theme.topic_code and not c.saved_entry_id
        ]
        target = self._pick_followup_target(state, theme.topic_code) if not open_cards_left else None
        # 追い質問は重点テーマ（学校・子育て・安心な道・住んだ理由）か、☔の回答があるときだけ
        wants_followup = target is not None and (
            theme.topic_code in FOLLOWUP_TOPICS or target.rating == "RAINY"
        )
        too_many = sum(1 for e in state.entries if e.entry_kind == "FOLLOWUP_ANSWER") >= 12
        if theme.topic_code != "NEWCOMER_ADVICE" and wants_followup and not too_many:
            same_topic = [e for e in state.entries if e.topic_code == theme.topic_code]
            empathy, followup_q = await self._generate_ai_followup(
                profile, theme, target, same_topic, all_entries=list(state.entries)
            )
            state.pending_followup = SpotPendingFollowup(
                followup_id=f"FUP-{uuid.uuid4().hex[:10].upper()}",
                parent_entry_id=target.entry_id,
                topic_code=theme.topic_code,
                spot_name=target.spot_name,
                place_id=target.place_id,
                lat=target.lat,
                lng=target.lng,
                empathy_text=empathy,
                question_text=followup_q,
                point_value=0,
                created_at=now_iso,
            )
            ai_msg = f"{empathy}\n{followup_q}"
        else:
            if not open_cards_left:
                state.pending_followup = None
            ai_msg = (
                f"「{clean_name}」のご回答ありがとうございます！（+{entry_points}ポイント獲得！）"
                if entry_points
                else f"「{clean_name}」のご回答ありがとうございます！"
            )

        state.last_mascot_message = ai_msg
        wm.spot_survey_state = state
        srow_fresh = self.repo.get_session_raw(session_id)
        rw = self._recompute_points_and_rewards(srow_fresh, camp, profile, wm, state)

        try:
            target_t = TopicCode(theme.topic_code)
        except ValueError:
            target_t = TopicCode.SHOPPING_ERRANDS

        ai_turn = self.repo.append_interviewer_turn(
            session_id=session_id,
            client_turn_id=f"spot-ai-{req.client_turn_id}",
            topic_code=theme.topic_code,
            slot_focus=SlotFocus.FEELING_REASON.value,
            question_text=ai_msg,
            planner_decision=PlannerDecision(
                action="FOLLOWUP_CURRENT_TOPIC",
                target_topic=target_t,
                slot_focus=SlotFocus.FEELING_REASON,
                rationale_ja="スポット評価保存に伴うAI相槌＋1pt追い質問生成",
                used_deterministic_guard=False,
            ),
            telemetry=LLMTelemetry(provider="gemini_or_rule", model="spot-followup-v1", latency_ms=0),
            new_session_state=SessionState.INTERVIEWING,
            new_turn_state=TurnState.AWAITING_RESPONDENT,
            active_topic_code=state.active_topic_code,
            topic_followup_count=0,
            working_memory=wm,
            reward_summary=rw,
        )

        sentiment_map = {"SUNNY": "POSITIVE", "CLOUDY": "MIXED", "RAINY": "NEGATIVE"}
        cur_eps = list(self.repo.list_episodes(session_id))
        cur_eps.append(
            ExtractedEpisodeRecord(
                episode_id=str(uuid.uuid4()),
                session_id=session_id,
                episode_index=len(cur_eps) + 1,
                topic_code=theme.topic_code,
                source_turn_ids=[ans_turn.turn_id, ai_turn.turn_id],
                self_contained_voice_text=formatted_answer,
                raw_quotes=[clean_comment],
                candidate_place_id=eff_place_id,
                candidate_place_name=clean_name,
                place_confidence="CONFIRMED" if (eff_place_id or pin_obj) else "CANDIDATE",
                lat=eff_lat,
                lng=eff_lng,
                pin_source="SPOT_EVAL_MAP" if pin_obj else None,
                sentiment=sentiment_map.get(req.rating or "", "NEUTRAL"),  # type: ignore[arg-type]
                created_at=now_iso,
            )
        )
        self.repo.replace_session_episodes(session_id, cur_eps)
        return build_view_fn(session_id)

    async def submit_spot_followup(
        self,
        session_id: str,
        req: SpotFollowupSubmitRequest,
        build_view_fn: Any,
    ) -> SessionView:
        srow, camp, profile, wm, state = self._load_active_session_context(session_id)
        pending = state.pending_followup
        if pending is None or pending.followup_id != req.followup_id:
            return build_view_fn(session_id)

        if req.skip:
            state.pending_followup = None
            state.last_mascot_message = "承知しました！次の質問に進みますね。"
            self._persist_spot_state(session_id, srow, camp, profile, wm, state)
            return build_view_fn(session_id)

        existing_turns = self.repo.list_turns(session_id)
        if any(t.client_turn_id == req.client_turn_id for t in existing_turns):
            return build_view_fn(session_id)

        clean_raw, pii_masked, inj_flags = _scrub_text_and_flags(req.answer_text)
        clean_ans = clean_raw.strip()
        if substantive_char_len(clean_ans) < 4:
            raise InterviewAppError(
                ErrorCode.VALIDATION_ERROR,
                "追い質問へのご回答をもう少し具体的（5文字以上）にお願いします（答えにくい場合は「スキップ」も選べます）。",
                400,
            )

        now_iso = utc_now_iso()
        pin_obj = (
            MapPinData(lat=pending.lat, lng=pending.lng, label=pending.spot_name, pin_kind="STORE_OR_FACILITY")
            if pending.lat is not None and pending.lng is not None
            else None
        )
        ans_turn, _, _ = self.repo.commit_respondent_turn_idempotent(
            session_id=session_id,
            client_turn_id=req.client_turn_id,
            topic_code=pending.topic_code,
            input_modality=req.input_modality,
            raw_text=clean_ans,
            scrubbed_text=clean_ans,
            pii_masked=pii_masked,
            prompt_injection_flags=inj_flags,
            updated_memory=wm,
            map_pin=pin_obj,
            map_pins=[pin_obj] if pin_obj else [],
        )

        fup_entry = SpotEvaluatedEntry(
            entry_id=f"ENT-{uuid.uuid4().hex[:10].upper()}",
            topic_code=pending.topic_code,
            entry_kind="FOLLOWUP_ANSWER",
            spot_name=pending.spot_name,
            place_id=pending.place_id,
            lat=pending.lat,
            lng=pending.lng,
            rating=None,
            question_text=pending.question_text,
            comment_text=clean_ans,
            input_modality=req.input_modality,
            points_awarded=0,
            parent_entry_id=pending.parent_entry_id,
            turn_id=ans_turn.turn_id,
            created_at=now_iso,
        )
        state.entries.append(fup_entry)
        state.pending_followup = None
        ack_msg = "詳しいお話をありがとうございます！次の質問に進みますね。"
        state.last_mascot_message = ack_msg
        wm.spot_survey_state = state

        srow_fresh = self.repo.get_session_raw(session_id)
        rw = self._recompute_points_and_rewards(srow_fresh, camp, profile, wm, state)

        try:
            target_t = TopicCode(pending.topic_code)
        except ValueError:
            target_t = TopicCode.SHOPPING_ERRANDS

        ai_turn = self.repo.append_interviewer_turn(
            session_id=session_id,
            client_turn_id=f"fup-ack-{req.client_turn_id}",
            topic_code=pending.topic_code,
            slot_focus=SlotFocus.INITIAL_TOPIC.value,
            question_text=ack_msg,
            planner_decision=PlannerDecision(
                action="FOLLOWUP_CURRENT_TOPIC",
                target_topic=target_t,
                slot_focus=SlotFocus.INITIAL_TOPIC,
                rationale_ja="1pt追い質問への回答完了",
                used_deterministic_guard=True,
            ),
            telemetry=LLMTelemetry(provider="deterministic", model="spot-followup-ack", latency_ms=0),
            new_session_state=SessionState.INTERVIEWING,
            new_turn_state=TurnState.AWAITING_RESPONDENT,
            active_topic_code=state.active_topic_code,
            topic_followup_count=0,
            working_memory=wm,
            reward_summary=rw,
        )

        cur_eps = list(self.repo.list_episodes(session_id))
        cur_eps.append(
            ExtractedEpisodeRecord(
                episode_id=str(uuid.uuid4()),
                session_id=session_id,
                episode_index=len(cur_eps) + 1,
                topic_code=pending.topic_code,
                source_turn_ids=[ans_turn.turn_id, ai_turn.turn_id],
                self_contained_voice_text=f"【💬追い質問｜{pending.spot_name}】{clean_ans}",
                raw_quotes=[clean_ans],
                candidate_place_id=pending.place_id,
                candidate_place_name=pending.spot_name,
                place_confidence="CONFIRMED" if (pending.place_id or pin_obj) else "CANDIDATE",
                lat=pending.lat,
                lng=pending.lng,
                pin_source="SPOT_FOLLOWUP" if pin_obj else None,
                sentiment="NEUTRAL",
                created_at=now_iso,
            )
        )
        self.repo.replace_session_episodes(session_id, cur_eps)
        return build_view_fn(session_id)

    async def complete_spot_session(
        self,
        session_id: str,
        req: SpotCompleteRequest,
        build_view_fn: Any,
        enqueue_outbox_fn: Any,
    ) -> SessionView:
        srow, camp, profile, wm, state = self._load_active_session_context(session_id, allow_ended=True)
        if str(srow.get("state")) in _ENDED_STATES:
            return build_view_fn(session_id)

        total_pts = compute_earned_points(state)
        is_sim = bool(srow.get("is_employee_simulation"))
        min_req = 1 if is_sim else state.min_complete_points
        if total_pts < min_req:
            raise InterviewAppError(
                ErrorCode.VALIDATION_ERROR,
                f"完了するにはあと {min_req - total_pts} ポイント必要です（現在 {total_pts} / {state.min_complete_points} ポイント）。まだ答えていない質問にお答えください。",
                400,
            )

        if req.closing_note and req.closing_note.strip():
            scrub_note, _, _ = _scrub_text_and_flags(req.closing_note.strip())
            if substantive_char_len(scrub_note) >= 3:
                now_iso = utc_now_iso()
                state.entries.append(
                    SpotEvaluatedEntry(
                        entry_id=f"ENT-{uuid.uuid4().hex[:10].upper()}",
                        topic_code="CLOSING",
                        entry_kind="ITEM_EVAL",
                        spot_name="最後のひとこと",
                        question_text="最後に言い残したことや感想があれば教えてください",
                        comment_text=scrub_note.strip(),
                        input_modality=InputModality.TEXT,
                        points_awarded=0,
                        created_at=now_iso,
                    )
                )

        closing_msg = (
            "たくさんのスポット評価と詳しいコメントをお寄せいただき、本当にありがとうございました！\n"
            "本日は地域のリアルな声をお聞かせいただき感謝いたします。続いて謝礼のお受け取り手続きへお進みください。"
        )
        wm.spot_survey_state = state
        srow_fresh = self.repo.get_session_raw(session_id)
        rw = self._recompute_points_and_rewards(
            srow_fresh, camp, profile, wm, state, is_completed_override=True
        )
        self.repo.append_interviewer_turn(
            session_id=session_id,
            client_turn_id=f"spot-complete-{uuid.uuid4().hex[:8]}",
            topic_code=TopicCode.CLOSING.value,
            slot_focus=SlotFocus.WRAPUP_CHECK.value,
            question_text=closing_msg,
            planner_decision=PlannerDecision(
                action="WRAP_UP_INTERVIEW",
                target_topic=TopicCode.CLOSING,
                slot_focus=SlotFocus.WRAPUP_CHECK,
                rationale_ja="スポット評価アンケート完了",
                used_deterministic_guard=True,
            ),
            telemetry=LLMTelemetry(provider="deterministic", model="spot-closing", latency_ms=0),
            new_session_state=SessionState.COMPLETED,
            new_turn_state=TurnState.SESSION_COMPLETED,
            active_topic_code=TopicCode.CLOSING.value,
            topic_followup_count=0,
            working_memory=wm,
            reward_summary=rw,
            completed_at=utc_now_iso(),
        )

        if not is_sim:
            try:
                enqueue_outbox_fn(session_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Outbox enqueue warning session=%s err=%s", session_id, type(exc).__name__)
            try:
                await sheets_export_service.export_session(session_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Immediate sheets export deferred to cron session=%s err=%s", session_id, type(exc).__name__)

        return build_view_fn(session_id)
