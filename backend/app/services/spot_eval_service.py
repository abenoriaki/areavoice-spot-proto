"""地図スポット特定 × ☀️晴れ・☁️曇り・☔雨 3段階評価 ＋ 1ポイントAI追い質問エンジン."""

from __future__ import annotations

import json
import logging
import re
import uuid
from typing import Any, Dict, List, Optional, Tuple

from app.core.config import settings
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
    r"(?:によく行きます|に行きます|に行く|を使います|を使う|かな|とか|など|です|ます|ですね|ますね|くらい|ぐらい)+$"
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


def build_spot_themes(profile: Optional[RespondentProfileInput]) -> List[SpotThemeSpec]:
    """元バージョン（v6）の全質問項目を網羅しつつ、属性に応じた優先順・切り口でテーマ配列を構築する."""
    stages = set(profile.child_school_stages or []) if profile else set()
    has_preschool = "PRESCHOOL" in stages
    has_elem = "ELEMENTARY" in stages
    has_jh = "JUNIOR_HIGH" in stages
    has_hs = "HIGH_SCHOOL_PLUS" in stages
    hs_local_past = bool(profile and profile.attended_local_school_in_past)
    has_kids_any = has_children(profile)
    include_edu = has_preschool or has_elem or has_jh or (has_hs and hs_local_past)
    working = is_working_respondent(profile)
    senior = is_senior_respondent(profile)

    elem_names = [s for s in (profile.elementary_schools if profile else []) if s]
    jh_names = [s for s in (profile.junior_high_schools if profile else []) if s]
    past_names = [s for s in (profile.past_local_schools if profile else []) if s]
    school_label_joined = "・".join(dict.fromkeys([*elem_names, *jh_names, *past_names])) or "お子さまの通学校"

    # 1. お買い物（全世帯共通・あえて「好きな/よく行く」と限定しない中立発問）
    t_shopping = SpotThemeSpec(
        topic_code="SHOPPING_ERRANDS",
        short_label="🛒 お買い物",
        title="ご近所のお店・スーパー・ドラッグストア",
        mode="MAP_SPOTS",
        prompt_ja="ご近所にあるお店やスーパー、ドラッグストアなどがあれば教えてください（※複数回答OK！「よく行く店」だけでなく「あまり行かない店・ちょっと微妙な店」もぜひ挙げてください）",
        sub_hint_ja="音声または文字で「マルエツとオーケーと〇〇商店」のようにまとめて入力できます。地域辞書にないお店は地図タップで場所を指定できます。",
        input_placeholder="例：マルエツとオーケーと近所の〇〇薬局（複数まとめてOK）",
        recommended_points=3,
        requires_map_pin=True,
    )

    # 2. 通学校・園（子育て世帯・高校以上の地元校経験世帯）
    edu_presets: List[SpotPresetItemSpec] = []
    if has_elem or has_jh or (has_hs and hs_local_past):
        prefix = f"【{school_label_joined}】"
        edu_presets = [
            SpotPresetItemSpec(
                preset_id="EDU_ATMOS",
                title=f"{prefix}クラスの雰囲気・先生・学校行事",
                subtitle="落ち着き具合、先生の対応、行事の盛り上がりなど",
                placeholder="良い点や、正直ちょっと気になっている点・微妙な点があれば教えてください",
            ),
            SpotPresetItemSpec(
                preset_id="EDU_AFTERSCHOOL",
                title=f"{prefix}放課後の過ごし方・学童・児童館・預かり",
                subtitle="放課後にどこで過ごすか、預かりの入りやすさや満足度など",
                placeholder="学童・放課後ひろば・児童館や友達と遊ぶ場所の使い勝手・困りごとなど",
            ),
            SpotPresetItemSpec(
                preset_id="EDU_EXAM_TREND",
                title=f"{prefix}教育熱心度・中学受験や進学の傾向",
                subtitle="周囲の中学受験率の肌感覚、進学先への熱量など",
                placeholder="クラスの何割くらいが受験するか、落ち着いた進学環境かなど率直な印象を教えてください",
            ),
            SpotPresetItemSpec(
                preset_id="EDU_PTA",
                title=f"{prefix}PTA活動・保護者同士の雰囲気",
                subtitle="役員負担の重さ・デジタル化・保護者の関わりやすさ",
                placeholder="PTAや保護者会の負担感、雰囲気で良い点・改善してほしい点など",
            ),
        ]
        edu_prompt = f"{school_label_joined}について、項目ごとに☀️晴れ・☁️曇り・☔雨で評価とコメントを教えてください（児童館や放課後スポットを地図から追加することもできます）。"
    else:
        edu_presets = [
            SpotPresetItemSpec(
                preset_id="PRE_ATMOS",
                title="通っている保育園・幼稚園の雰囲気・先生・預かり保育",
                subtitle="入園のしやすさ、延長・預かり保育の使い勝手、先生の様子",
                placeholder="通わせてみて良い点や、もう少しこうだったらと思う点など",
            ),
            SpotPresetItemSpec(
                preset_id="PRE_DROPOFF",
                title="毎日の送迎ルート・駐輪やベビーカーのしやすさ",
                subtitle="雨の日の送迎、園周辺の道幅や駐輪スペースなど",
                placeholder="送迎で助かっていることや、ヒヤッとする・不便な点など",
            ),
            SpotPresetItemSpec(
                preset_id="PRE_ELEM_REP",
                title="これから進む予定の小学校区の評判・印象",
                subtitle="ママ友・パパ友から聞く噂や、入学前に気になっていること",
                placeholder="周囲で聞く評判や、期待・不安に感じていることなど",
            ),
        ]
        edu_prompt = "お子さまの園環境やこれから進む小学校区について、項目ごとに☀️晴れ・☁️曇り・☔雨で評価とコメントを教えてください。"

    t_school = SpotThemeSpec(
        topic_code="SCHOOL_EDUCATION",
        short_label="🏫 通学校・園",
        title="通学校・園の項目別評価",
        mode="HYBRID",
        prompt_ja=edu_prompt,
        sub_hint_ja="1項目につき +1ポイント貯まります。児童館など具体的な施設は上の入力欄・地図からも追加できます。",
        input_placeholder="例：新蒲田児童館、わくわくスクールなど（任意でスポット追加）",
        recommended_points=4,
        requires_map_pin=True,
        preset_items=edu_presets,
    )

    # 3. 習い事・塾・スポーツクラブ（年齢帯に応じた切り口）
    if has_jh:
        lessons_prompt = "お子さま（中学生）が通っている、またはご近所にある進学塾・個別指導塾・スポーツクラブなどを教えてください（※複数回答OK・『近くにこういう塾が欲しい』も歓迎です）"
        lessons_ph = "例：早稲田アカデミー、公文、近くのサッカースクールなど"
    elif has_elem:
        lessons_prompt = "放課後や休日にお子さま（小学生）が通う塾・児童館・預かりサービス・習い事教室があれば教えてください（※複数回答OK）"
        lessons_ph = "例：スイミング、くもん、英語教室、児童館など"
    elif has_preschool:
        lessons_prompt = "未就学のお子さまが通っている（または気になっている）体操・スイミング・リトミック・幼児教室などがあれば教えてください（※複数回答OK）"
        lessons_ph = "例：ベビースイミング、幼児教室、音楽教室など"
    else:
        lessons_prompt = "お子さまが小・中学生の頃に通っていた（または周辺にあった）塾・習い事・スポーツクラブなどがあれば教えてください（※複数回答OK）"
        lessons_ph = "例：駅前の進学塾、スイミングスクールなど"

    t_lessons = SpotThemeSpec(
        topic_code="LESSONS_CRAM",
        short_label="✏️ 習い事・塾",
        title="放課後の塾・習い事・スポーツクラブ",
        mode="MAP_SPOTS",
        prompt_ja=lessons_prompt,
        sub_hint_ja="教室名だけでもOKです（場所がわかる場合は地図ピンも付けられます）。送迎のしやすさや月謝・先生の微妙な点などもぜひ教えてください。",
        input_placeholder=lessons_ph,
        recommended_points=2,
        requires_map_pin=False,
    )

    # 4. 子育て外出（公園・飲食店・預かり） vs 大人の休日・外食
    if has_preschool and not (has_elem or has_jh):
        parks_prompt = "小さなお子さまと行くご近所の公園、子連れで行く飲食店、一時預かりスポットなどを教えてください（※複数回答OK・ベビーカーで入りづらかった店や遊具が微妙な公園もぜひ！）"
    else:
        parks_prompt = "お子さまと一緒に行く公園や遊び場、家族で入る飲食店・ファミレスなどを教えてください（※複数回答OK・混雑や入りづらさなど☁️曇り・☔雨の本音も大歓迎です）"

    t_child_parks = SpotThemeSpec(
        topic_code="CHILDCARE_PARKS_DINING",
        short_label="🌳 公園・子連れ外食",
        title="お子さまと行く公園・飲食店・お出かけ先",
        mode="MAP_SPOTS",
        prompt_ja=parks_prompt,
        sub_hint_ja="公園名やお店の名前を複数まとめて入力できます。名前がわからない小さな公園は「地図を直接タップ」で追加できます。",
        input_placeholder="例：西蒲田公園とタイヤ公園とサイゼリヤ（複数まとめてOK）",
        recommended_points=3,
        requires_map_pin=True,
    )

    leisure_prompt = (
        "普段のお散歩や地域の集まり、馴染みの喫茶店・飲食店・銭湯など、休日や空いた時間に関わる場所を教えてください（※複数回答OK・最近変わって残念な場所なども歓迎です）"
        if senior
        else "休日の外食・カフェ・居酒屋・リフレッシュ場所など、ご近所のお店やスポットを教えてください（※複数回答OK・『入ったけど微妙だった店』もぜひ教えてください）"
    )
    t_adult_leisure = SpotThemeSpec(
        topic_code="FAMILY_OR_LEISURE",
        short_label="🍵 馴染みの店・余暇" if senior else "🍽️ 休日・外食・カフェ",
        title="休日の過ごし方・飲食店・リフレッシュ場所",
        mode="MAP_SPOTS",
        prompt_ja=leisure_prompt,
        sub_hint_ja="音声・文字で複数まとめて入力できます。辞書にない個人店は地図タップでピンを立ててください。",
        input_placeholder="例：歓迎本店とコメダ珈琲と近所のパン屋（複数まとめてOK）",
        recommended_points=3,
        requires_map_pin=True,
    )

    # 5. 病院・小児科・薬局
    med_prompt = (
        "お子さまの小児科・耳鼻科・歯医者や、ご家族が使う病院・クリニック・薬局を教えてください（※複数回答OK・待ち時間や予約の取りづらさ等もぜひ！）"
        if has_kids_any
        else "ご近所にある病院・クリニック・歯科・薬局などを教えてください（※複数回答OK・かかりつけ医のほか『混んでいて微妙だった病院』等も歓迎です）"
    )
    t_medical = SpotThemeSpec(
        topic_code="MEDICAL_CLINICS",
        short_label="🏥 病院・薬局",
        title="ご近所の病院・クリニック・薬局",
        mode="MAP_SPOTS",
        prompt_ja=med_prompt,
        sub_hint_ja="複数まとめて入力OKです。予約のしやすさ、先生の対応、待ち時間などの本音を☀️☁️☔で教えてください。",
        input_placeholder="例：東邦大病院と〇〇小児科とスギ薬局（複数まとめてOK）",
        recommended_points=2,
        requires_map_pin=True,
    )

    # 6. 安全・防犯・防災（安心な道・危ない道）
    safety_prompt = (
        "お子さまの通学路や普段歩く道で「見守りがあり安心な場所」や、逆に「車や自転車が多くて危ない・夜暗くて避けている道・交差点」を教えてください（※複数OK）"
        if has_kids_any
        else "普段通る道で「明るくて安心な通り」や、逆に「夜道が不安・自転車や車が多くてヒヤッとする交差点・水害が心配な場所」を教えてください（※複数OK）"
    )
    t_safety = SpotThemeSpec(
        topic_code="SAFETY_DISASTER",
        short_label="🛡️ 安心・危ない道",
        title="安心な道・危ない交差点・防災",
        mode="MAP_SPOTS",
        prompt_ja=safety_prompt,
        sub_hint_ja="通りの名前や「〇〇交差点」と入力するか、地図上の「＋地図タップで追加」から直接ピンを立てて☀️☁️☔評価してください。",
        input_placeholder="例：サンライズ商店街、環八の交差点、駅西口の裏通りなど",
        recommended_points=2,
        requires_map_pin=True,
    )

    # 7. 通勤・駅の使い勝手（勤務者のみ）
    t_commute = SpotThemeSpec(
        topic_code="COMMUTE",
        short_label="🚃 通勤・使う駅",
        title="通勤で使う駅・出入口・バス停",
        mode="MAP_SPOTS",
        prompt_ja="お仕事や外出で使う駅（西口・東口など）・路線・バス停・駐輪場などを挙げて、使い勝手を☀️☁️☔で評価してください。",
        sub_hint_ja="朝の混雑、遅延時の代替ルート、駅前の駐輪場やバス便の便利さ・不便さなどを教えてください。",
        input_placeholder="例：JR蒲田駅西口、京急蒲田駅、梅屋敷駅など",
        recommended_points=2,
        requires_map_pin=True,
    )

    # 8. 普段の生活動線で寄るスポット
    t_daily = SpotThemeSpec(
        topic_code="DAILY_ANCHOR",
        short_label="☀️ 普段の動線",
        title="平日の生活動線で立ち寄る場所",
        mode="MAP_SPOTS",
        prompt_ja="平日の朝から夜までの流れの中で、よく前を通る場所や立ち寄るコンビニ・パン屋・郵便局・銀行・図書館などがあれば教えてください（※複数OK）",
        sub_hint_ja="ちょっとした立ち寄りスポットでも +1ポイントになります。",
        input_placeholder="例：セブンイレブン、郵便局、区民ホール・図書館など",
        recommended_points=2,
        requires_map_pin=True,
    )

    # 9. 街の雰囲気（項目評価カード）
    fit_title = (
        "子育て世帯にとっての暮らしやすさ・治安の肌感覚"
        if has_kids_any
        else (
            "年齢を重ねて暮らす場所としての安心感・住み心地"
            if senior
            else "単身・大人世帯にとっての暮らしやすさ・居心地"
        )
    )
    t_town = SpotThemeSpec(
        topic_code="TOWN_CHARACTER",
        short_label="🏘️ 街の雰囲気",
        title="街の雰囲気・暮らしやすさ評価",
        mode="ITEM_CARDS",
        prompt_ja="この街全体の雰囲気や、昼夜・平日休日の違いについて☀️晴れ・☁️曇り・☔雨で評価とコメントを教えてください。",
        sub_hint_ja="「便利だけどガヤガヤしている（☁️曇り）」のような微妙なニュアンス大歓迎です！",
        recommended_points=2,
        requires_map_pin=False,
        preset_items=[
            SpotPresetItemSpec(
                preset_id="TOWN_DAY_NIGHT",
                title="街全体の雰囲気（昼と夜・平日と休日のギャップ）",
                subtitle="駅前の賑わい、住宅街の静かさ、夜の雰囲気の変化など",
                placeholder="どんな雰囲気の街だと感じるか、時間帯で変わる点などを教えてください",
            ),
            SpotPresetItemSpec(
                preset_id="TOWN_LIFE_FIT",
                title=fit_title,
                subtitle="ご近所づきあい、街の客層、普段暮らしていて感じる居心地",
                placeholder="良いところと、正直ちょっと気になるところの両方があればぜひ教えてください",
            ),
        ],
    )

    # 10. 季節・自然
    t_season = SpotThemeSpec(
        topic_code="SEASON_NATURE",
        short_label="🌸 季節・自然",
        title="季節の移り変わりや自然を感じる場所",
        mode="MAP_SPOTS",
        prompt_ja="桜並木や川沿い、緑道、公園など、この辺りで季節や自然を感じる場所があれば教えてください（※複数OK）",
        sub_hint_ja="お花見や散歩で好きな点、虫・手入れ・混雑など気になる点もあれば教えてください。",
        input_placeholder="例：呑川沿いの桜、多摩川台、西蒲田公園など",
        recommended_points=1,
        requires_map_pin=True,
    )

    # 11. 歴史・文化・行事
    t_culture = SpotThemeSpec(
        topic_code="CULTURE_NATURE_SPOTS",
        short_label="⛩️ 歴史・行事",
        title="歴史・文化スポットや地域のお祭り・行事",
        mode="MAP_SPOTS",
        prompt_ja="神社仏閣や商店街のお祭り、黒湯温泉・銭湯など、地域の歴史や文化を感じるスポットがあれば教えてください（※複数OK）",
        sub_hint_ja="これから住む人にも知ってほしい場所や、ずっと残してほしい場所などを教えてください。",
        input_placeholder="例：蒲田八幡神社、梅屋敷のお祭り、改正湯など",
        recommended_points=1,
        requires_map_pin=True,
    )

    # 12. 住まい・引っ越しギャップ
    t_housing = SpotThemeSpec(
        topic_code="HOUSING_AND_RELOCATION",
        short_label="🏠 住まい",
        title="この街に住む決め手と、住んでみてのギャップ",
        mode="ITEM_CARDS",
        prompt_ja="このエリアに住むと決めた理由と、実際に住んでみて「想像と違ったこと」を☀️☁️☔で評価してください。",
        recommended_points=1,
        requires_map_pin=False,
        preset_items=[
            SpotPresetItemSpec(
                preset_id="HOUSING_GAP",
                title="住む前の期待と、実際に住んでみての実感・ギャップ",
                subtitle="交通利便性・家賃相場・騒音・買い物など住んでわかった本音",
                placeholder="決め手になったことと、住んでみて意外だったこと（良い意味でも悪い意味でも）を教えてください",
            ),
        ],
    )

    # 13. 地域の困りごと・要望
    t_needs = SpotThemeSpec(
        topic_code="LOCAL_CHALLENGES_NEEDS",
        short_label="💡 困りごと・要望",
        title="地域の困りごと・「もっとこうなってほしい」要望",
        mode="HYBRID",
        prompt_ja="暮らしの中で「ここがもう少しこうだったら」「こんなお店・施設が欲しい」と思うことを教えてください（特定の場所があれば地図からも追加できます）。",
        input_placeholder="例：〇〇交差点の駐輪場、西口のカフェなど（任意で場所追加）",
        recommended_points=1,
        requires_map_pin=True,
        preset_items=[
            SpotPresetItemSpec(
                preset_id="LOCAL_NEEDS_MAIN",
                title="街への要望・足りていないお店や施設",
                subtitle="日常の不満や「これがあればもっと良くなるのに！」という本音",
                placeholder="不便をどうやってしのいでいるか、どんなお店・改善があると嬉しいか教えてください",
            ),
        ],
    )

    # 14. これから住む人への一言
    t_advice = SpotThemeSpec(
        topic_code="NEWCOMER_ADVICE",
        short_label="🎁 住む人への一言",
        title="これから引っ越してくる人へ伝えたいリアルな一言",
        mode="ITEM_CARDS",
        prompt_ja="最後に、これからこの街に住もうか迷っている人へ「住んでいるからこそ伝えたいコツや注意点」があれば教えてください（+1ポイント）。",
        recommended_points=1,
        requires_map_pin=False,
        preset_items=[
            SpotPresetItemSpec(
                preset_id="ADVICE_MAIN",
                title="これから住む人へのアドバイス・知っておくべきリアル",
                subtitle="エリア選びのコツ、時間帯の注意、おすすめの暮らし方など",
                placeholder="良い面も気をつける面も含めて、率直なひとことをお願いします！",
                requires_weather_rating=False,
            ),
        ],
    )

    # 属性別の優先順並べ替え
    if include_edu:
        ordered: List[SpotThemeSpec] = [
            t_shopping,
            t_school,
            t_lessons,
            t_child_parks,
            t_medical,
            t_safety,
        ]
        if working:
            ordered.append(t_commute)
        ordered.extend([t_daily, t_town, t_season, t_culture, t_needs, t_advice])
        return ordered

    if senior:
        ordered_senior: List[SpotThemeSpec] = [
            t_shopping,
            t_medical,
            t_culture,
            t_season,
            t_adult_leisure,
            t_safety,
        ]
        if working:
            ordered_senior.append(t_commute)
        ordered_senior.extend([t_daily, t_town, t_housing, t_needs, t_advice])
        return ordered_senior

    ordered_adult: List[SpotThemeSpec] = [t_shopping]
    if working:
        ordered_adult.append(t_commute)
    ordered_adult.extend(
        [
            t_adult_leisure,
            t_safety,
            t_medical,
            t_daily,
            t_town,
            t_season,
            t_culture,
            t_housing,
            t_needs,
            t_advice,
        ]
    )
    return ordered_adult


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


def init_spot_survey_state(profile: RespondentProfileInput) -> SpotSurveyState:
    themes = build_spot_themes(profile)
    first_topic = themes[0].topic_code if themes else "SHOPPING_ERRANDS"
    target_pts = max(10, int(settings.SPOT_TARGET_POINTS or 18))
    min_pts = max(5, min(target_pts, int(settings.SPOT_MIN_COMPLETE_POINTS or 15)))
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
    low = s.lower()
    for alias, canonical in _BRAND_NORMALIZATION_MAP:
        if alias.lower() in low or alias in s:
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


def split_raw_spot_mentions(raw_input: str) -> List[str]:
    parts = [p.strip() for p in _SPLIT_DELIM_RE.split(raw_input or "") if p and p.strip()]
    cleaned: List[str] = []
    for p in parts:
        norm = _normalize_mention_text(p)
        if norm and len(norm) <= 60 and norm not in cleaned:
            cleaned.append(norm)
    return cleaned[:8]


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
            wm.spot_survey_state = init_spot_survey_state(profile)
        return srow, camp, profile, wm, wm.spot_survey_state

    def _recompute_points_and_rewards(
        self,
        srow: Dict[str, Any],
        camp: Any,
        profile: RespondentProfileInput,
        wm: SessionWorkingMemory,
        state: SpotSurveyState,
        is_completed_override: bool = False,
    ) -> RewardSummary:
        total_pts = sum(int(e.points_awarded or 1) for e in state.entries)
        state.earned_points = total_pts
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

        if is_completed and meets:
            reason = (
                f"合計 {total_pts} ポイント（スポット評価・追い質問回答）のご協力をいただき、"
                f"{pol.base_reward_yen:,}円分のデジタルギフト対象として確定しました。"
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
            bonus_amount_yen=0,
            earned_amount_yen=pol.base_reward_yen if (is_completed and meets) else 0,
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

        mentions = split_raw_spot_mentions(cleaned_input)
        # 長めの自然文（「駅前のマルエツによく行って、週末はオーケーに行きます」等）はAI抽出も併用
        if len(cleaned_input) >= 16 and len(mentions) <= 1 and any(
            particle in cleaned_input for particle in ("て、", "たり", "には", "へは", "行って", "使って")
        ):
            ai_names = await self.gateway.extract_spot_names(theme.prompt_ja, [cleaned_input])
            if ai_names:
                mentions = [_normalize_mention_text(n) for n in ai_names if _normalize_mention_text(n)]

        if not mentions:
            mentions = [_normalize_mention_text(cleaned_input)[:50]]

        existing_names = {
            c.spot_name.lower()
            for c in state.draft_cards
            if c.topic_code == theme.topic_code and c.entry_kind == "SPOT_EVAL"
        }
        added_count = 0
        flagged_count = 0

        new_cards: List[SpotDraftCard] = []
        for m in mentions:
            if not m:
                continue
            status, matched_place, cands = _match_place_against_dictionary(
                m, camp.area_brief.known_places, theme.requires_map_pin
            )
            display_name = matched_place.name if matched_place else m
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
                place_id=matched_place.place_id if matched_place else None,
                lat=matched_place.lat if matched_place else None,
                lng=matched_place.lng if matched_place else None,
                candidates=cands,
            )
            new_cards.append(card)
            added_count += 1

        if new_cards:
            state.draft_cards = [*new_cards, *state.draft_cards]

        if added_count > 0:
            if flagged_count > 0:
                state.last_mascot_message = (
                    f"{added_count}件のスポットカードを追加しました！🚩マークが付いた場所は、上の地図をタップしてピンを立ててから☀️☁️☔評価を入れてくださいね。"
                )
            else:
                state.last_mascot_message = (
                    f"{added_count}件のスポットを地図にピン留めしました！それぞれ☀️晴れ・☁️曇り・☔雨を選んで理由を教えてください（1件ごとに +1ポイント！）。"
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
        state.draft_cards.insert(0, card)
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

    async def _generate_ai_followup(
        self,
        profile: RespondentProfileInput,
        theme: SpotThemeSpec,
        entry: SpotEvaluatedEntry,
        same_topic_entries: List[SpotEvaluatedEntry],
    ) -> Tuple[str, str]:
        """評価内容に応じた温かい相槌＋1ポイント換算のピンポイント追い質問を Gemini 3.5 Flash で生成する."""
        weather_text = _WEATHER_JA.get(entry.rating or "", "コメント回答")
        other_spots = [
            f"{e.spot_name}({_WEATHER_BADGE.get(e.rating or '', '')})"
            for e in same_topic_entries
            if e.entry_id != entry.entry_id and e.entry_kind != "FOLLOWUP_ANSWER"
        ]
        other_str = "、".join(other_spots[:4]) if other_spots else "まだ他になし"

        system_prompt = (
            "あなたは不動産環境調査『Area Voice』の親しみやすい聞き手（小梅ちゃん）です。\n"
            "回答者がスポットまたは項目に対して『☀️晴れ・☁️曇り・☔雨』の評価と理由コメントを入力しました。\n"
            "あなたの役割は、①短い自然な共感・相槌（1文・35文字以内）と、②さらに一歩だけ具体的なエピソードや本音を引き出す『追い質問（1問のみ・75文字以内）』をJSONで返すことです。\n"
            "【絶対ルール】\n"
            "1. カッコ書きで答えの例（「（例えば品揃えや価格など）」等）を絶対に提示しない・誘導しない。\n"
            "2. 『☁️曇り』『☔雨』の場合は、どんな場面・時間帯でそう感じるか、今どう対処・使い分けしているか、またはどう改善されたら助かるかを1つだけ聞く。\n"
            "3. 『☀️晴れ』の場合は、いつ・誰とどんな目的で使うか、または『逆に、混む時間帯やここだけは少し惜しいと感じる点はありますか？』とゆらぎ（両義性）を優しく聞く。\n"
            "4. 同じテーマで他のスポットも挙がっている場合は、他のお店・場所との使い分けを聞いてもよい。\n"
            "5. すでにコメント内に書かれていることは聞き直さない。\n"
            '出力形式: {"empathy": "...", "followup_question": "..."} のJSONのみ。'
        )
        safe_spot = wrap_untrusted_respondent_text(entry.spot_name)
        safe_comment = wrap_untrusted_respondent_text(entry.comment_text)
        user_prompt = (
            f"テーマ: {theme.title}\n"
            f"世帯属性: 年代={profile.age_band}, 世帯={profile.household_type}, 子年齢帯={','.join(profile.child_school_stages or []) or 'なし'}\n"
            f"同テーマの他スポット: {other_str}\n"
            f"今回の対象: {safe_spot}\n"
            f"つけた評価: {weather_text}\n"
            f"回答者のコメント: {safe_comment}\n"
        )

        try:
            res = await self.gateway.generate_structured_json(system_prompt, user_prompt, timeout_sec=9.0)
            if res and isinstance(res[0], dict):
                emp = str(res[0].get("empathy") or "").strip()[:80]
                fq = str(res[0].get("followup_question") or "").strip()[:140]
                if fq:
                    if not fq.endswith(("？", "?", "か。", "さい。")):
                        fq = fq.rstrip("。") + "？"
                    return (emp or "具体的なご評価ありがとうございます！", fq)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Spot followup LLM fallback err=%s", type(exc).__name__)

        # 決定論フォールバック（LLM未設定・一時制限時でも自然につながる追い質問）
        if entry.rating == "CLOUDY":
            return (
                f"「{entry.spot_name}」の☁️曇り評価、リアルな実感でとても参考になります！",
                f"「{entry.spot_name}」で特に微妙・惜しいと感じるのはどんな時間帯や場面ですか？また、どう改善されたら嬉しいですか？",
            )
        if entry.rating == "RAINY":
            return (
                f"「{entry.spot_name}」の率直な☔雨評価、ありがとうございます。",
                f"その点について、普段はどうやって避けたり別のお店・ルートで対処したりしていますか？",
            )
        if other_spots:
            return (
                f"「{entry.spot_name}」の評価ありがとうございます！",
                f"先ほど挙げていただいた{other_spots[0]}などと比べて、どんな時に「{entry.spot_name}」を使い分けていますか？",
            )
        return (
            f"「{entry.spot_name}」の評価ありがとうございます！",
            f"「{entry.spot_name}」は主にどんな時間帯や場面で使いますか？もし「良いけれどここだけは少し惜しい」という点があればあわせて教えてください。",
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
        theme = next((t for t in state.themes if t.topic_code == req.topic_code), state.themes[0])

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
        if substantive_char_len(clean_comment) < 4:
            wm.last_turn_short_warning = True
            self._persist_spot_state(session_id, srow, camp, profile, wm, state)
            raise InterviewAppError(
                ErrorCode.VALIDATION_ERROR,
                "評価の理由やコメントをもう少し具体的（5文字以上）に入力してください。",
                400,
            )
        wm.last_turn_short_warning = False

        eff_lat = req.lat if req.lat is not None else (card.lat if card else None)
        eff_lng = req.lng if req.lng is not None else (card.lng if card else None)
        eff_place_id = req.place_id or (card.place_id if card else None)
        is_item_card = bool(card and card.entry_kind == "ITEM_EVAL")

        if not is_item_card and theme.requires_map_pin and (eff_lat is None or eff_lng is None):
            raise InterviewAppError(
                ErrorCode.VALIDATION_ERROR,
                f"「{clean_name}」の場所が未確定です。候補ボタンを選ぶか、上の地図をタップしてピンを立ててから保存してください。",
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
            points_awarded=1,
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

        # 最後のアドバイス項目以外は、AI相槌＋1ポイント換算の追い質問を生成（上限40ptまで課金保護）
        total_pts_now = sum(int(e.points_awarded or 1) for e in state.entries)
        if theme.topic_code != "NEWCOMER_ADVICE" and total_pts_now < 40:
            same_topic = [e for e in state.entries if e.topic_code == theme.topic_code]
            empathy, followup_q = await self._generate_ai_followup(profile, theme, entry, same_topic)
            state.pending_followup = SpotPendingFollowup(
                followup_id=f"FUP-{uuid.uuid4().hex[:10].upper()}",
                parent_entry_id=entry.entry_id,
                topic_code=theme.topic_code,
                spot_name=clean_name,
                place_id=eff_place_id,
                lat=eff_lat,
                lng=eff_lng,
                empathy_text=empathy,
                question_text=followup_q,
                point_value=1,
                created_at=now_iso,
            )
            ai_msg = f"{empathy}\n{followup_q}"
        else:
            state.pending_followup = None
            ai_msg = f"「{clean_name}」のご評価ありがとうございます！（+1ポイント獲得！）"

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
            state.last_mascot_message = "承知しました！ほかに思いつく場所があれば追加いただくか、次のテーマへ進んでくださいね。"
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
            points_awarded=1,
            parent_entry_id=pending.parent_entry_id,
            turn_id=ans_turn.turn_id,
            created_at=now_iso,
        )
        state.entries.append(fup_entry)
        state.pending_followup = None
        new_pts = sum(int(e.points_awarded or 1) for e in state.entries)
        ack_msg = (
            f"詳しいお話をありがとうございます！追い質問ボーナス +1ポイント獲得です（現在 {new_pts} / {state.target_points} pt）✨ "
            "同じテーマで他のスポットを追加するか、「次のテーマへ」で進んでくださいね。"
        )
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

        total_pts = sum(int(e.points_awarded or 1) for e in state.entries)
        is_sim = bool(srow.get("is_employee_simulation"))
        min_req = 1 if is_sim else state.min_complete_points
        if total_pts < min_req:
            raise InterviewAppError(
                ErrorCode.VALIDATION_ERROR,
                f"完了するにはあと {min_req - total_pts} ポイント必要です（現在 {total_pts} / {state.min_complete_points} ポイント）。スポット評価またはAI追い質問にお答えください。",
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
                        points_awarded=1,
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
