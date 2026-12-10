from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Dict, List, Optional

from app.schemas.interview import (
    ConsentSubmitRequest,
    InputModality,
    PersonaBatchRunResponse,
    PersonaSimulationRunRequest,
    PersonaSimulationSummaryItem,
    RespondentProfileInput,
    SessionStartRequest,
    SessionState,
    TurnRecord,
    TurnSubmitRequest,
)
from app.services.interview_orchestrator import InterviewOrchestrator, orchestrator
from app.services.planner_and_prompts import has_children

_NON_PARENT_FORBIDDEN_WORDS = (
    "通学",
    "登下校",
    "お子さん",
    "お子様",
    "お子さま",
    "子育て",
    "保育園",
    "幼稚園",
    "ベビーカー",
    "児童館",
    "小児科",
    "学区",
)


@dataclass(frozen=True)
class PersonaScript:
    persona_code: str
    label_ja: str
    profile: RespondentProfileInput
    topic_answers: Dict[str, List[str]]
    default_answer: str


PERSONA_CATALOG: Dict[str, PersonaScript] = {
    "P01_SINGLE_COMMUTER": PersonaScript(
        persona_code="P01_SINGLE_COMMUTER",
        label_ja="20代単身・駅近通勤（子なし属性ゲート＆複数店舗検証）",
        profile=RespondentProfileInput(
            age_band="20S",
            residence_zone="西蒲田（サンライズ・西口側）",
            residence_years_band="Y1_3",
            relation_to_area="CURRENT_RESIDENT",
            housing_type="RENTAL_MANSION",
            household_type="SINGLE",
            children_count=0,
            mobility_modes=["WALK", "TRAIN_BUS"],
            active_time_bands=["MORNING", "LATE_NIGHT"],
            recruitment_channel="QA_SIM",
        ),
        topic_answers={
            "DAILY_ANCHOR": [
                "毎朝の通勤でJR蒲田駅の西口からサンライズ蒲田のアーケードを通って歩いています。仕事帰りはグランデュオ蒲田にもよく寄ります。",
                "平日の朝は人通りが適度で歩きやすく、夜遅い時間はバーボンロード側を避けて明るいアーケード中央を通っています。",
            ],
            "SHOPPING_ERRANDS": [
                "平日の仕事帰りは夜遅くまで開いているライフ西蒲田店で食品を買い、週末のまとめ買いは価格の安いオーケー仲六郷店を使い分けています。",
                "日用品はサンライズ商店街のドラッグストアで買うことが多く、ポイントが貯まりやすいので重宝しています。",
            ],
            "MOBILITY_TIME": [
                "普段はJR蒲田駅西口と東急池上線を徒歩で利用しています。平坦で信号も少なく歩きやすいです。",
                "金曜の深夜だけは西口駅前の居酒屋通りが賑やかなので街灯の明るいサンライズ通りを選んで帰ります。雨の日もアーケードで濡れずに助かります。",
            ],
            "FAMILY_OR_LEISURE": [
                "休日はグランデュオ蒲田の本屋やカフェと、西口の老舗喫茶店を使い分けてリフレッシュしています。",
            ],
            "MEDICAL_CLINICS": [
                "風邪のときは西口近くのクリニックに行きます。Web予約が取りやすく、東邦大学医療センター大森病院も近いので安心です。",
            ],
            "CULTURE_NATURE_SPOTS": [
                "池上本門寺の参道が好きです。くず餅屋さんが並んでいて歴史を感じます。春は呑川沿いの桜並木がきれいで、平日の朝早くが空いていておすすめです。",
            ],
            "LOCAL_CHALLENGES_NEEDS": [
                "西口周辺の駐輪場が夕方に満車になりやすいのと、深夜23時以降に静かに作業できるカフェがもう少し増えると助かります。",
            ],
            "HOUSING_AND_RELOCATION": [
                "品川や羽田空港へ1本で出られる交通の便が良くてここに住みました。賃貸マンションで一人暮らしですが、最近の更新で家賃は少し高いと感じています。",
                "もう少し広い部屋への住み替えを検討していて、防犯面とゴミ出しの楽さから同じ沿線のマンションを考えています。価格、広さ、駅からの距離が特に気になります。",
            ],
            "VARIATION_GAP": [
                "蒲田駅西口は下町の活気があって外食には最高に便利ですが、週末夜は駅前が少し騒がしい両面があります。",
            ],
            "NEWCOMER_ADVICE": [
                "住む前は賑やかすぎる印象がありましたが、西蒲田の住宅街に入ると静かなので昼と夜の両方歩いてみるのがおすすめです。",
            ],
            "CLOSING": ["特にありません。とても話しやすかったです。"],
        },
        default_answer="平日の夜と休日とで通りの明るさや混み具合を見て、ライフ西蒲田店とグランデュオ蒲田を使い分けています。",
    ),
    "P02_PARENTS_ELEM": PersonaScript(
        persona_code="P02_PARENTS_ELEM",
        label_ja="30代子育て・対象学区該当（学校・公園外食・防犯・5000円個別招待検証）",
        profile=RespondentProfileInput(
            age_band="30S",
            residence_zone="蒲田東口・あすと側",
            residence_years_band="Y3_10",
            relation_to_area="CURRENT_RESIDENT",
            household_type="FAMILY_WITH_CHILDREN",
            children_count=2,
            child_school_stages=["PRESCHOOL", "ELEMENTARY"],
            school_district="蒲田小学校・蒲田中学校区",
            mobility_modes=["BICYCLE", "WALK", "STROLLER"],
            active_time_bands=["MORNING", "EVENING", "WEEKEND"],
            recruitment_channel="QA_SIM",
        ),
        topic_answers={
            "SHOPPING_ERRANDS": [
                "普段の食材は品揃えの良いマルエツ蒲田店を使い、週末のまとめ買いは安いオーケー梅屋敷店、急ぎの牛乳などはあすと近くのまいばすけっとと3店舗を使い分けています。",
                "子ども連れだと通路が広くてカートを押しやすいマルエツ蒲田店が一番買いやすいです。",
            ],
            "MOBILITY_TIME": [
                "普段は京急蒲田駅からあすと商店街を通る平坦なルートをベビーカーや自転車で通っています。",
                "第一京浜の大きな交差点は車通りと右左折が多いので子どもの登下校でも気をつけるよう伝えており、夜は街灯の明るいあすとアーケード内を通るようにしています。",
                "雨の日はあすと商店街の屋根がある区間を通り、ひどい雨の朝はバスに切り替えています。",
            ],
            "CHILDCARE_PARKS_DINING": [
                "休日は遊具が豊富で小学生も満足できる西六郷公園（タイヤ公園）と、近場で未就学児を見守りやすい蒲田本町公園の2つをよく使い分けています。",
                "子連れ外食はグランデュオ蒲田のレストラン街と、あすと周辺のファミレスによく行きます。ベビーカーのまま入れて子ども用の椅子があるので助かります。",
            ],
            "MEDICAL_CLINICS": [
                "子どもが熱を出したときはささだ小児科クリニックに行きます。予約が取りやすく先生も丁寧ですが、夜間休日に診てもらえる病院が少ない点は困ります。東邦大学医療センター大森病院が近いのは安心です。",
            ],
            "SCHOOL_EDUCATION": [
                "蒲田小学校は地域の方の見守り活動や運動会などの行事が盛んで、先生方も落ち着いた雰囲気だと感じています。",
                "周囲では公立の蒲田中学校へ進むご家庭が多いですが、高学年になると駅周辺の進学塾に通って中学受験を検討するご家庭も3割ほどいる印象です。スイミングや英語教室も駅近くに揃っています。",
            ],
            "CULTURE_NATURE_SPOTS": [
                "子どもと稗田神社のお祭りに毎年行きます。地域の人が集まって昔ながらの雰囲気が好きです。夏は近くの緑道で蛍が見られると聞いて家族で見に行きました。",
            ],
            "LOCAL_CHALLENGES_NEEDS": [
                "子どもが少し騒いでも気兼ねなくゆったり座れる広めのファミリー向け飲食店やカフェがもう少し増えると嬉しいです。また夕方の小児科予約が取りにくい時があります。",
                "特に週末の昼どきに駅前で家族4人で並ばず入れるお店が少ないと感じます。",
            ],
            "HOUSING_AND_RELOCATION": [
                "共働きで品川と横浜の両方に出やすく、平坦で商店街が多いのがここに住んだ理由です。現在は持ち家マンションに家族4人で暮らしています。",
                "子どもが大きくなって手狭になってきたので、同じ蒲田小学校区内で広めのマンションへの住み替えを検討しています。セキュリティや管理の安心感からマンション希望で、価格・広さ・駅からの距離・学区が一番気になります。",
            ],
            "VARIATION_GAP": [
                "交通利便性と買い物環境は抜群な一方、大通り沿いは交通量が多いので一本入った住宅街側とのギャップがあります。",
            ],
            "NEWCOMER_ADVICE": [
                "ここ数年で駅周辺もさらにきれいになりました。子育て世帯なら通学路の歩道幅と駐輪場の空き状況を最初に確認しておくとすごく暮らしやすいです。",
            ],
            "CLOSING": ["子育て環境まで細かく聞いてもらえて話しやすかったです。"],
        },
        default_answer="子ども連れの週末と平日の夕方で、あすと商店街とグランデュオ蒲田を使い分けています。",
    ),
    "P03_LONG_SENIOR": PersonaScript(
        persona_code="P03_LONG_SENIOR",
        label_ja="60代夫婦・居住10年以上（長期変化・伝聞切り分け検証）",
        profile=RespondentProfileInput(
            age_band="60S",
            residence_zone="梅屋敷・東邦医大通り周辺",
            residence_years_band="GE_10",
            relation_to_area="CURRENT_RESIDENT",
            household_type="COUPLE",
            children_count=0,
            mobility_modes=["WALK", "TRAIN_BUS"],
            active_time_bands=["MORNING", "DAYTIME"],
            recruitment_channel="QA_SIM",
        ),
        topic_answers={
            "DAILY_ANCHOR": [
                "毎日の散歩と買い物で梅屋敷駅からぷらもーる梅屋敷商店街と東邦医大通りを歩いています。",
                "平坦でベンチや個人商店が多く、午前中は落ち着いて歩けるのが気に入っています。",
            ],
            "SHOPPING_ERRANDS": [
                "普段の生鮮品はぷらもーる梅屋敷商店街の八百屋・鮮魚店で買って、日持ちする食品はオーケー梅屋敷店、贈答品はグランデュオ蒲田と使い分けています。",
            ],
            "MOBILITY_TIME": [
                "梅屋敷駅とJR蒲田駅東口へのバスを普段使い分けています。",
                "裏の通りは夜になると少し暗いとご近所から聞いたことがありますが、私自身は昼間に明るい商店街通りしか歩かないので安心です。",
            ],
            "FAMILY_OR_LEISURE": [
                "夫婦で平日の昼間にアロマスクエア周辺を散歩して、梅屋敷の老舗蕎麦屋や喫茶店でお昼を食べるのが楽しみです。",
            ],
            "CULTURE_NATURE_SPOTS": [
                "梅屋敷公園は昔、和中散の薬屋さんがあった場所で由緒があって好きです。梅の季節は2月下旬の午前中がきれいで、ベンチで一休みするのが楽しみです。",
            ],
            "LOCAL_CHALLENGES_NEEDS": [
                "昔ながらの個人商店が少しずつ減っており、歩いてすぐ寄れるベンチ付きの休憩スペースがもっとあるとシニアには助かります。",
            ],
            "HOUSING_AND_RELOCATION": [
                "商店街や東邦大学医療センター大森病院が近くて坂道がないのがここに住んだ理由です。夫婦二人で持ち家の戸建てに暮らしています。",
                "階段が少しずつ負担になってきたので、将来は駅や病院に近いフラットなマンションかシニア向け住宅への住み替えも考えています。価格や広さ、病院からの距離が気になります。",
            ],
            "VARIATION_GAP": [
                "京急線が高架化されて踏切待ちが解消し便利になった一方、昔ながらの下町風情が少し減った寂しさもあります。",
            ],
            "NEWCOMER_ADVICE": [
                "坂道がほとんどなくて年を重ねても歩きやすい街なので、商店街の特売日とバス路線を覚えるととても快適ですよ。",
            ],
            "CLOSING": ["特に言い残しはありません。"],
        },
        default_answer="午前中の落ち着いた時間帯にぷらもーる梅屋敷商店街とオーケー梅屋敷店を歩いて回っています。",
    ),
    "P04_VAGUE_SPEAKER": PersonaScript(
        persona_code="P04_VAGUE_SPEAKER",
        label_ja="40代単身・あいまい場所＆ひらがな店名（場所ピン留め検証）",
        profile=RespondentProfileInput(
            age_band="40S",
            residence_zone="新蒲田・道塚方面",
            residence_years_band="Y1_3",
            relation_to_area="CURRENT_RESIDENT",
            housing_type="RENTAL_MANSION",
            household_type="SINGLE",
            children_count=0,
            mobility_modes=["BICYCLE", "WALK"],
            active_time_bands=["EVENING", "WEEKEND"],
            recruitment_channel="QA_SIM",
        ),
        topic_answers={
            "DAILY_ANCHOR": [
                "近くのスーパーと駅の裏の細い道をよく通っています。",
                "JR蒲田駅西口から道塚方面へ抜ける通りにあるライフ西蒲田店とサンライズ商店街のことです。",
            ],
            "SHOPPING_ERRANDS": [
                "せいゆうと近所のドラッグストアを使い分けています。",
                "サンライズ側の西友と、蒲田駅西口のマツモトキヨシです。西友は24時間営業で遅い帰りに寄れて、マツモトキヨシは日用品が安いからです。",
            ],
            "MOBILITY_TIME": [
                "JR蒲田駅西口まで自転車で通っていますが、夕方は歩行者が多くて押し歩きしています。",
                "環八通り近くの交差点は大型車が多いので、夜は街灯のある西蒲田の本通り側へ迂回しています。",
            ],
            "FAMILY_OR_LEISURE": [
                "休日は蒲田本町の黒湯銭湯と、グランデュオ蒲田のレストラン街の2か所によく行きます。",
            ],
            "CULTURE_NATURE_SPOTS": [
                "あまり詳しくないですが、駅の近くの古い商店街は昔からの雰囲気があっていいなと思います。季節だと呑川の桜くらいです。",
            ],
            "LOCAL_CHALLENGES_NEEDS": [
                "駅西口の一時利用の自転車駐輪場がすぐ満車になるので、時間貸し駐輪場がもっと増えると助かります。",
            ],
            "HOUSING_AND_RELOCATION": [
                "都心に出やすくて銭湯や飲食店が多いので住み始めました。賃貸マンションで家賃は妥当だと感じており、今のところ引っ越し予定はありません。",
            ],
            "VARIATION_GAP": [
                "黒湯温泉の銭湯や個人飲食店が多くて飽きない一方、道幅の狭い通りが多い点は最初は戸惑いました。",
            ],
            "NEWCOMER_ADVICE": [
                "住む前のイメージよりずっと買い物選択肢が多い街なので、自転車の駐輪場だけ先に確保しておくのがおすすめです。",
            ],
            "CLOSING": ["特になしです。"],
        },
        default_answer="夕方や夜にJR蒲田駅西口のライフ西蒲田店と西友を使い分けています。",
    ),
    "P05_BUSY_SKIPPER": PersonaScript(
        persona_code="P05_BUSY_SKIPPER",
        label_ja="30代夫婦・短文＆スキップ混在（深掘り過多防止・完走検証）",
        profile=RespondentProfileInput(
            age_band="30S",
            residence_zone="西蒲田（サンライズ・西口側）",
            residence_years_band="LT_1",
            relation_to_area="CURRENT_RESIDENT",
            housing_type="RENTAL_MANSION",
            household_type="COUPLE",
            children_count=0,
            mobility_modes=["WALK"],
            active_time_bands=["MORNING", "EVENING"],
            recruitment_channel="QA_SIM",
        ),
        topic_answers={
            "DAILY_ANCHOR": [
                "平日の朝晩に東急池上線の蒲田駅から西口広場とグランデュオ蒲田を通って通勤しています。",
            ],
            "SHOPPING_ERRANDS": [
                "特にないです、だいたいネットスーパーなのでパスでお願いします。",
            ],
            "MOBILITY_TIME": [
                "東急蒲田駅からサンライズ商店街を通るルートで、夜もアーケードが明るくて安心して歩けます。",
            ],
            "FAMILY_OR_LEISURE": [
                "週末にグランデュオ蒲田のカフェと東急プラザの飲食店へ夫婦で行きます。駅直結で雨に濡れないからです。",
            ],
            "CULTURE_NATURE_SPOTS": [
                "引っ越してきたばかりなので詳しくないですが、呑川沿いの桜並木は通勤途中に見てきれいだなと思いました。",
            ],
            "LOCAL_CHALLENGES_NEEDS": [
                "駅周辺に緑の多い広い広場やテラス席のあるベーカリーが増えると嬉しいです。",
            ],
            "HOUSING_AND_RELOCATION": [
                "共働きの通勤アクセスが良くて引っ越してきました。賃貸マンションで家賃は少し高めですが、しばらく住み替え予定はありません。",
            ],
            "VARIATION_GAP": [
                "引っ越してきたばかりですが、複数路線が使えて都心にも羽田にも出やすい利便性が想像以上でした。",
            ],
            "NEWCOMER_ADVICE": [
                "東急線とJRの乗り換え動線が駅ビル内で完結するので共働き通勤にはとても楽です。",
            ],
            "CLOSING": ["特にありません。"],
        },
        default_answer="特に変わらないです。",
    ),
}


# 2026-12-08 質問設計v6：新テーマ（生活環境・街がら・通勤・習い事）の模擬回答
_V6_EXTRA_ANSWERS: Dict[str, Dict[str, List[str]]] = {
    "P01_SINGLE_COMMUTER": {
        "TOWN_CHARACTER": [
            "一言でいうと気取らない下町です。西口の飲み屋街で隣の席の人と自然に話が始まったときに、そう感じました。",
            "平日の昼は落ち着いていますが、金曜の夜は駅前がかなり賑やかになります。",
        ],
        "COMMUTE": [
            "品川方面へJR京浜東北線で通っています。始発駅ではないですが本数が多いので便利です。朝8時台は混むので1本早めています。",
        ],
    },
    "P02_PARENTS_ELEM": {
        "TOWN_CHARACTER": [
            "子どもに声をかけてくれる商店街の人が多くて、人情のある街だと思います。あすとの八百屋さんが息子の名前を覚えてくれていました。",
            "夕方の商店街は買い物客で活気がありますが、夜9時を過ぎると急に静かになります。",
        ],
        "LESSONS_CRAM": [
            "上の子は東口のスイミングスクールに通っています。学校から近くて、送迎バスがあるのが決め手でした。",
        ],
    },
    "P03_LONG_SENIOR": {
        "TOWN_CHARACTER": [
            "昔からのご近所付き合いが残っていて、困ったときに声をかけ合える街です。町会の夏祭りで顔なじみが増えました。",
            "ただ最近はマンションが増えて、知らない顔も多くなりました。",
        ],
    },
    "P04_VAGUE_SPEAKER": {
        "TOWN_CHARACTER": [
            "なんか、ごちゃっとしてるけど落ち着く感じです。あの辺の商店街を歩いてるとそう思います。",
            "夜はちょっと雰囲気が変わります。",
        ],
    },
    "P05_BUSY_SKIPPER": {
        "TOWN_CHARACTER": ["にぎやかです。", "特に変わらないです。"],
        "COMMUTE": ["渋谷方面に東急線で通っています。乗り換えが楽です。"],
    },
}
for _code, _extra in _V6_EXTRA_ANSWERS.items():
    _ps = PERSONA_CATALOG.get(_code)
    if _ps is None:
        continue
    _ps.topic_answers.update(_extra)
    if "SEASON_NATURE" not in _ps.topic_answers and "CULTURE_NATURE_SPOTS" in _ps.topic_answers:
        _ps.topic_answers["SEASON_NATURE"] = list(_ps.topic_answers["CULTURE_NATURE_SPOTS"])
    if "SAFETY_DISASTER" not in _ps.topic_answers and "MOBILITY_TIME" in _ps.topic_answers:
        _ps.topic_answers["SAFETY_DISASTER"] = list(_ps.topic_answers["MOBILITY_TIME"])
PERSONA_CATALOG["P01_SINGLE_COMMUTER"].profile.work_style = "COMMUTE_DAILY"
PERSONA_CATALOG["P05_BUSY_SKIPPER"].profile.work_style = "OFFICE_WORKER"


def _normalize_question_for_dup_check(text: str) -> str:
    return re.sub(r"[\s、。！？!?「」『』・]", "", (text or "").strip())


def audit_session_quality(
    turns: List[TurnRecord],
    profile: RespondentProfileInput,
    max_followups_per_topic: int,
) -> tuple[int, int, int]:
    """生成された対話履歴から (重複質問数, 属性違反数, 深掘り上限超過数) を決定論監査する."""
    interviewer_turns = [t for t in turns if t.role == "INTERVIEWER"]
    seen_norm_questions: set[str] = set()
    seen_slot_pairs: set[str] = set()
    duplicate_count = 0
    attr_violations = 0
    followup_exceeded = 0

    topic_followups: Dict[str, int] = {}
    with_kids = has_children(profile)

    for t in interviewer_turns:
        if t.topic_code == "CLOSING":
            continue
        norm_q = _normalize_question_for_dup_check(t.scrubbed_text)
        if norm_q in seen_norm_questions:
            duplicate_count += 1
        seen_norm_questions.add(norm_q)

        if t.slot_focus and t.planner_decision and t.planner_decision.action != "OFFER_BONUS_STAGE":
            q_prefix = t.planner_decision.question_id or t.topic_code
            pair_key = f"{q_prefix}:{t.slot_focus}"
            if pair_key in seen_slot_pairs:
                duplicate_count += 1
            seen_slot_pairs.add(pair_key)

        if not with_kids:
            if any(w in t.scrubbed_text for w in _NON_PARENT_FORBIDDEN_WORDS):
                attr_violations += 1

        if t.planner_decision and t.planner_decision.action == "FOLLOWUP_CURRENT_TOPIC":
            topic_followups[t.topic_code] = topic_followups.get(t.topic_code, 0) + 1
            if topic_followups[t.topic_code] > max_followups_per_topic:
                followup_exceeded += 1

    return duplicate_count, attr_violations, followup_exceeded


async def run_persona_simulations(
    req: PersonaSimulationRunRequest,
    orch: Optional[InterviewOrchestrator] = None,
) -> PersonaBatchRunResponse:
    """複数住民ペルソナを一括実行し、完走性・非重複・属性遵守ゲートを検証する."""
    engine = orch or orchestrator
    target_codes = req.persona_codes or list(PERSONA_CATALOG.keys())
    summaries: List[PersonaSimulationSummaryItem] = []

    for code in target_codes:
        script = PERSONA_CATALOG.get(code)
        if script is None:
            continue

        started = engine.start_session(
            SessionStartRequest(
                campaign_id=req.campaign_id,
                recruitment_channel="QA_SIMULATOR",
                is_employee_simulation=True,
                persona_code=script.persona_code,
            )
        )
        sid = started.session_id
        engine.submit_consent(sid, ConsentSubmitRequest())
        view = engine.submit_profile(sid, script.profile)

        topic_cursor: Dict[str, int] = {}
        safety_step = 0

        while view.state not in (
            SessionState.COMPLETED,
            SessionState.REWARD_CLAIMED,
            SessionState.INTAKE_SYNCED,
        ) and safety_step < 52:
            safety_step += 1

            if view.state == SessionState.BONUS_OFFERED:
                view = await engine.decide_bonus(sid, accept_bonus=req.include_bonus)
                continue

            topic = view.active_topic_code
            candidates = script.topic_answers.get(topic) or [script.default_answer]
            idx = topic_cursor.get(topic, 0)
            answer_text = candidates[idx] if idx < len(candidates) else script.default_answer
            topic_cursor[topic] = idx + 1

            res = await engine.submit_turn(
                sid,
                TurnSubmitRequest(
                    client_turn_id=f"sim-{script.persona_code}-step-{safety_step}",
                    answer_text=answer_text,
                    input_modality=InputModality.TEXT,
                ),
            )
            view = res.session

        camp = engine.repo.get_campaign(view.campaign_id)
        max_fu = camp.interview_policy.max_followups_per_topic if camp else 3
        dup_cnt, attr_cnt, fu_cnt = audit_session_quality(
            turns=view.turns,
            profile=script.profile,
            max_followups_per_topic=max_fu,
        )
        passed = (
            view.state == SessionState.COMPLETED
            and dup_cnt == 0
            and attr_cnt == 0
            and fu_cnt == 0
        )
        summaries.append(
            PersonaSimulationSummaryItem(
                session_id=sid,
                persona_code=script.persona_code,
                persona_label=script.label_ja,
                final_state=view.state.value,
                respondent_turns=view.respondent_turn_count,
                extracted_episodes_count=len(view.episodes),
                duplicate_question_count=dup_cnt,
                attribute_violation_count=attr_cnt,
                max_followup_exceeded_count=fu_cnt,
                earned_reward_yen=view.reward_summary.earned_amount_yen,
                passed_quality_gate=passed,
            )
        )

    return PersonaBatchRunResponse(
        campaign_id=req.campaign_id,
        total_personas=len(summaries),
        all_passed=bool(summaries) and all(item.passed_quality_gate for item in summaries),
        items=summaries,
    )
