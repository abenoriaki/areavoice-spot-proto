from __future__ import annotations

import csv
import io
from typing import Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, Field

PlaybookSegmentCode = Literal[
    "COMMON",
    "FAMILY_SCHOOL_AGE",
    "FAMILY_PRESCHOOL",
    "YOUNG_ADULT_NO_KIDS",
    "MIDDLE_AGED_NO_KIDS",
    "SENIOR_60_PLUS",
]

PlaybookCategoryCode = Literal[
    "education_childcare",
    "daily_shopping",
    "mobility_access",
    "leisure_dining",
    "medical_public",
    "history_culture_hobby",
    "safety_impression",
    "housing_relocation",
]

PlaybookPriority = Literal["MUST", "STANDARD", "DEEP"]
PlaybookInputMode = Literal["TEXT_OR_VOICE", "MULTI_SPOT_CARDS", "MAP_PIN"]

SEGMENT_LABELS_JA: Dict[str, str] = {
    "COMMON": "共通ルール・基本質問見本（全年代・全世帯共通）",
    "FAMILY_SCHOOL_AGE": "子育て世帯（小・中学生以上｜主に30〜40代）",
    "FAMILY_PRESCHOOL": "子育て世帯（未就学児｜主に20〜30代）",
    "YOUNG_ADULT_NO_KIDS": "20代・30代 単身・共働き（子なし）",
    "MIDDLE_AGED_NO_KIDS": "40代・50代 単身・夫婦（子なし）",
    "SENIOR_60_PLUS": "60代・70代以上 シニア世帯",
}

CATEGORY_LABELS_JA: Dict[str, str] = {
    "education_childcare": "🏫 教育・子育て環境（学校・園・通学路・習い事）",
    "daily_shopping": "🛒 日常の買物（スーパー使い分け・雨天や荷物の日）",
    "leisure_dining": "🍽️ 公園・休日・外食（公園・お出かけ先・おすすめ飲食店）",
    "mobility_access": "🚲 移動・駐輪・歩道（駅動線・自転車・段差・駐輪場）",
    "medical_public": "🏥 医療・公共施設（かかりつけ医・小児科・図書館等）",
    "history_culture_hobby": "🏛️ 歴史・文化・地域遺産・趣味健康（祭り・残したい場所・運動・銭湯等）",
    "safety_impression": "🛡️ 防犯・防災・街の印象と要望（夜道・水害・暮らしやすさ・不満）",
    "housing_relocation": "🏠 住まい・満足度・住み替え意向（住んだ理由・家賃感・住み替え希望と重視条件）",
}

DEFAULT_COMMON_GUIDANCE_MEMO = (
    "・定型質問を順番に読み上げるのではなく、回答者が挙げた『具体的な場所・お店・学校・道・出来事』を手がかりに自然な会話を広げること。\n"
    "・それぞれの場所や出来事に対して、①良い点・困っている点（良し悪し）、②その時の感情・思い（ほっとする・誇らしい・楽しい・ヒヤッとする・寂しい・不安など）、③これからへの期待・要望（「本当はこうなってほしい」「こんな場所やお店が増えてほしい」「これだけは街に残してほしい」）を引き出すこと。\n"
    "・★重点テーマ（優先順①②③）では表面的な感想で終わらせず3〜4往復じっくり深掘りし、通常テーマは1〜2往復でテンポよく確認すること。"
)


class SegmentCategoryWeights(BaseModel):
    segment_code: PlaybookSegmentCode
    segment_label_ja: str = ""
    focus_categories: List[PlaybookCategoryCode] = Field(default_factory=list)
    disabled_categories: List[PlaybookCategoryCode] = Field(default_factory=list)
    guidance_memo: str = Field(default="", max_length=2000)
    education_childcare: int = Field(default=0, ge=0, le=100)
    daily_shopping: int = Field(default=20, ge=0, le=100)
    mobility_access: int = Field(default=15, ge=0, le=100)
    leisure_dining: int = Field(default=15, ge=0, le=100)
    medical_public: int = Field(default=15, ge=0, le=100)
    history_culture_hobby: int = Field(default=15, ge=0, le=100)
    safety_impression: int = Field(default=15, ge=0, le=100)
    housing_relocation: int = Field(default=20, ge=0, le=100)

    def as_dict(self) -> Dict[PlaybookCategoryCode, int]:
        return {
            "education_childcare": self.education_childcare,
            "daily_shopping": self.daily_shopping,
            "mobility_access": self.mobility_access,
            "leisure_dining": self.leisure_dining,
            "medical_public": self.medical_public,
            "history_culture_hobby": self.history_culture_hobby,
            "safety_impression": self.safety_impression,
            "housing_relocation": self.housing_relocation,
        }


class PlaybookItem(BaseModel):
    item_id: str = Field(..., min_length=1, max_length=64)
    segment_code: PlaybookSegmentCode = "COMMON"
    category_code: PlaybookCategoryCode = "daily_shopping"
    priority: PlaybookPriority = "MUST"
    input_ui_mode: PlaybookInputMode = "TEXT_OR_VOICE"
    theme_title: str = Field(..., min_length=1, max_length=120)
    question_variations: List[str] = Field(default_factory=list)
    ideal_answer_sample: str = Field(default="", max_length=1000)
    followup_flow_sample: str = Field(default="", max_length=1500)
    avoid_ng_note: str = Field(default="", max_length=600)
    enabled: bool = True


class InterviewPlaybookConfig(BaseModel):
    common_guidance_memo: str = Field(default=DEFAULT_COMMON_GUIDANCE_MEMO, max_length=3000)
    segment_weights: List[SegmentCategoryWeights] = Field(default_factory=list)
    items: List[PlaybookItem] = Field(default_factory=list)


def build_default_segment_weights() -> List[SegmentCategoryWeights]:
    """世代・世帯ごとの『★重点テーマ（優先順）』と『ワンポイント狙いメモ』の推奨初期値."""
    return [
        SegmentCategoryWeights(
            segment_code="FAMILY_SCHOOL_AGE",
            segment_label_ja=SEGMENT_LABELS_JA["FAMILY_SCHOOL_AGE"],
            focus_categories=["education_childcare", "daily_shopping", "leisure_dining"],
            disabled_categories=[],
            guidance_memo=(
                "【実験メインターゲット】優先順：①教育・子育て環境（学校の雰囲気・先生やPTA・進学傾向・通学路の安心感や心配・習い事への思いや要望）"
                " → ②日常の買物（複数店の使い分け理由・雨や荷物が多い日の本音・欲しい店）"
                " → ③公園・休日のお出かけ・子連れ外食の順で、すべて重点的に親としての感情・思い・期待・要望まで丁寧に引き出す。"
            ),
            education_childcare=40,
            daily_shopping=34,
            leisure_dining=28,
            mobility_access=15,
            medical_public=15,
            history_culture_hobby=12,
            safety_impression=15,
        ),
        SegmentCategoryWeights(
            segment_code="FAMILY_PRESCHOOL",
            segment_label_ja=SEGMENT_LABELS_JA["FAMILY_PRESCHOOL"],
            focus_categories=["education_childcare", "daily_shopping", "leisure_dining"],
            disabled_categories=[],
            guidance_memo=(
                "【実験メインターゲット】優先順：①保育・子育て環境（保育園・幼稚園の雰囲気や進学予定の小学校区の評判・送迎ルートの安心感や負担・習い事ニーズ）"
                " → ②日常の買物の使い分けと本音"
                " → ③公園・休日のお出かけ・子連れ外食の順で、すべて重点的に日々の実感・思い・要望を引き出す。"
            ),
            education_childcare=40,
            daily_shopping=34,
            leisure_dining=28,
            medical_public=18,
            mobility_access=15,
            history_culture_hobby=12,
            safety_impression=15,
        ),
        SegmentCategoryWeights(
            segment_code="YOUNG_ADULT_NO_KIDS",
            segment_label_ja=SEGMENT_LABELS_JA["YOUNG_ADULT_NO_KIDS"],
            focus_categories=["daily_shopping", "mobility_access"],
            disabled_categories=["education_childcare"],
            guidance_memo=(
                "仕事帰りや在宅勤務時の買物・食事のリアルな使い勝手、駅までの通勤動線や夜道の安心感、"
                "休日の過ごし方・おすすめ飲食店・趣味リフレッシュ場所への愛着や「もっとこうなってほしい」要望を引き出す。"
            ),
            education_childcare=0,
            daily_shopping=35,
            mobility_access=28,
            leisure_dining=18,
            medical_public=12,
            history_culture_hobby=15,
            safety_impression=15,
        ),
        SegmentCategoryWeights(
            segment_code="MIDDLE_AGED_NO_KIDS",
            segment_label_ja=SEGMENT_LABELS_JA["MIDDLE_AGED_NO_KIDS"],
            focus_categories=["daily_shopping", "mobility_access"],
            disabled_categories=["education_childcare"],
            guidance_memo=(
                "日常の買物の質や使い分け、駅・移動動線の快適さ、かかりつけ医療や趣味・健康づくりの時間、"
                "地域の歴史や落ち着いて過ごせる飲食店への愛着・要望を引き出す。"
            ),
            education_childcare=0,
            daily_shopping=35,
            mobility_access=28,
            leisure_dining=18,
            medical_public=15,
            history_culture_hobby=15,
            safety_impression=15,
        ),
        SegmentCategoryWeights(
            segment_code="SENIOR_60_PLUS",
            segment_label_ja=SEGMENT_LABELS_JA["SENIOR_60_PLUS"],
            focus_categories=["history_culture_hobby", "medical_public"],
            disabled_categories=["education_childcare"],
            guidance_memo=(
                "この地域の歴史や文化・お祭り、これから先もずっと残したい地域遺産（寺社・史跡・風景・老舗など）、"
                "日頃の趣味や健康づくり（散歩・体操・銭湯・地域の集まり等）、およびかかりつけ医療や平坦で歩きやすい道について、愛着・誇り・気がかり・要望を温かく深く引き出す。"
            ),
            education_childcare=0,
            history_culture_hobby=38,
            medical_public=40,
            mobility_access=18,
            daily_shopping=15,
            leisure_dining=15,
            safety_impression=15,
        ),
    ]


def build_default_playbook_items() -> List[PlaybookItem]:
    """実対面インタビュー26件＋社内検証知見をもとに構築した初期プレイブック見本."""
    return [
        # --- 子育て（小・中学生）重点見本 ---
        PlaybookItem(
            item_id="PB-EDU-SCHOOL-ATMOS",
            segment_code="FAMILY_SCHOOL_AGE",
            category_code="education_childcare",
            priority="MUST",
            input_ui_mode="TEXT_OR_VOICE",
            theme_title="通学中の学校のクラスの雰囲気・先生・学校行事",
            question_variations=[
                "まずお子さまの学校環境から伺います。通われている学校のクラスの雰囲気や、先生方の様子はいかがですか？",
                "お子さまの通っている学校について教えてください。普段のクラスの雰囲気や、児童の皆さんの落ち着き具合についてどう感じていらっしゃいますか？",
            ],
            ideal_answer_sample=(
                "クラスの雰囲気、先生の面倒見、いじめの有無、地域との連携や学校行事について具体的なエピソードや個人的な感想を引き出す。"
            ),
            followup_flow_sample=(
                "回答「落ち着いています」\n"
                "→ 追い質問①「クラスの雰囲気についてもう少し詳しくお聞かせいただけますか？例えば、活発なクラスですか？」\n"
                "→ 追い質問②「先生方の教え方や、保護者へのサポート体制について感じていることはありますか？」"
            ),
            avoid_ng_note="『荒れていますか？』などネガティブな回答を誘導しない。あくまでフラットに、相手から具体的なエピソードやコメントを引き出す。",
        ),
        PlaybookItem(
            item_id="PB-EDU-SCHOOL-FUTURE",
            segment_code="FAMILY_SCHOOL_AGE",
            category_code="education_childcare",
            priority="MUST",
            input_ui_mode="TEXT_OR_VOICE",
            theme_title="進学・受験の傾向や保護者間の情報交換",
            question_variations=[
                "学校での進学や受験について伺います。周りのご家庭では、どのような進学を検討されている方が多い印象ですか？",
                "進学についてお聞きします。高学年になると中学受験をされるお子さんは多いでしょうか？それとも地元の中学校へ進む方が主流ですか？",
            ],
            ideal_answer_sample=(
                "公立中へ進む割合、中学受験をする割合、通っている塾の多さなど、保護者目線での進学への熱量やリアルな声を引き出す。"
            ),
            followup_flow_sample=(
                "回答「受験する子もいます」\n"
                "→ 追い質問①「クラスの何割くらいが受験を意識されている印象でしょうか？」\n"
                "→ 追い質問②「駅の近くなど、通いやすい進学塾は充実していると感じますか？」"
            ),
            avoid_ng_note="誘導しない。回答者自身の選択だけでなく、周りの環境や保護者の雰囲気について広く聞く。",
        ),
        PlaybookItem(
            item_id="PB-EDU-ROUTE-SAFETY",
            segment_code="FAMILY_SCHOOL_AGE",
            category_code="education_childcare",
            priority="MUST",
            input_ui_mode="MAP_PIN",
            theme_title="通学路の見守り地点・子どもだけで避けさせている道（地図特定）",
            question_variations=[
                "お子さまの通学路で、見守りの方が立っていて安心な交差点や、逆に子どもだけでは避けている道・繁華街はありますか？（下の📍ピンマークから地図でも示せます）",
                "登下校や放課後に歩く道で、親御さん目線で安心な場所や気をつけさせている場所はありますか？（下の📍ピンマークで地図指定もできます）",
            ],
            ideal_answer_sample=(
                "朝夕に見守りボランティアが立つ交差点や、車通り・踏切・夜のキャッチ等で避けている通りを地図座標付きで特定する。"
            ),
            followup_flow_sample=(
                "回答「駅前の飲み屋通りは通らせないようにしています」\n"
                "→ 追い質問「差し支えなければ下の📍ピンマークから、特に避けている通りのあたりを地図で教えていただけますか？」"
            ),
            avoid_ng_note="「（緑のおじさん等）」のような不要な補足語は入れない。",
        ),
        PlaybookItem(
            item_id="PB-EDU-LESSONS",
            segment_code="FAMILY_SCHOOL_AGE",
            category_code="education_childcare",
            priority="MUST",
            input_ui_mode="MULTI_SPOT_CARDS",
            theme_title="通っている習い事・学童の評判と、ほかに欲しい教室",
            question_variations=[
                "お子さまが放課後や休日に通っている習い事や塾・学童があれば教えてください。（複数入力可）",
                "いまお子さまが通っている習い事やスポーツ教室・塾などはありますか？（複数入力可）",
            ],
            ideal_answer_sample=(
                "教室名・場所（自転車送迎か子ども一人で通えるか）・先生や施設の評判、さらに「本当は近くに通わせたいのに選択肢がなくて困っている習い事」と理由。"
            ),
            followup_flow_sample=(
                "回答「駅近くのスイミングと英語に通っています」\n"
                "→ 追い質問①「お子さま一人で通えていますか？それとも自転車などで送り迎えされていますか？」\n"
                "→ 追い質問②「いま通っているもの以外に、近くにこういう習い事や塾があれば通わせたいと思うものはありますか？」"
            ),
            avoid_ng_note="",
        ),
        # --- 子育て（未就学児）重点見本 ---
        PlaybookItem(
            item_id="PB-PRE-NURSERY-SCHOOL",
            segment_code="FAMILY_PRESCHOOL",
            category_code="education_childcare",
            priority="MUST",
            input_ui_mode="TEXT_OR_VOICE",
            theme_title="保育園・幼稚園の入りやすさ・雰囲気と進学予定小学校の評判",
            question_variations=[
                "まず子育て環境から伺います。現在通われている保育園・幼稚園の雰囲気や、入園のしやすさはいかがでしたか？",
                "お子さまの園の雰囲気や、日々の送り迎えで感じていることを教えていただけますか？",
            ],
            ideal_answer_sample=(
                "園の雰囲気・延長保育や送迎時の駐輪のしやすさ、ママ友・パパ友の間で聞く進学予定の小学校区の評判。"
            ),
            followup_flow_sample=(
                "回答「小規模園でアットホームですが園庭がありません」\n"
                "→ 追い質問①「普段のお散歩ではどこの公園によく連れて行ってもらっていますか？」\n"
                "→ 追い質問②「これから上がる予定の小学校について、周りの保護者の方から聞く評判はありますか？」"
            ),
            avoid_ng_note="未就学児のみの世帯に「部活」「PTA役員経験」など小学生前提の質問をしない。",
        ),
        # --- 20〜30代 単身・共働き（子なし）重点見本 ---
        PlaybookItem(
            item_id="PB-YNG-DINING-HOLIDAY",
            segment_code="YOUNG_ADULT_NO_KIDS",
            category_code="leisure_dining",
            priority="MUST",
            input_ui_mode="MULTI_SPOT_CARDS",
            theme_title="仕事帰りの食事・お気に入り飲食店・カフェと休日の外出圏",
            question_variations=[
                "この街や隣駅周辺で、普段よく行く飲食店やカフェ・友人に勧めたいお店を教えてください。（複数入力可）",
                "外食やカフェ利用で気に入っているお店があれば、良い点・気になる点とあわせて教えてください。（複数入力可）",
            ],
            ideal_answer_sample=(
                "具体的な店名（ラーメン・定食・餃子・カフェ・居酒屋等）、一人での入りやすさや価格帯、休日に電車で出る街（川崎・大井町・品川・横浜等）との使い分け。"
            ),
            followup_flow_sample=(
                "回答「大井町トラックスに休日よくランチと買い物に行きます」\n"
                "→ 追い質問①「休日に『大井町トラックス』へ行くときは、電車や自転車など何で行かれることが多いですか？」\n"
                "→ 追い質問②「『大井町トラックス』の中では、特にどのお店によく入りますか？（候補があればチップ提示・施設内なので地図ピンは求めない）」"
            ),
            avoid_ng_note="休日の質問で「普段何を使って」と言わず「休日に〜へ行くときは」と自然に聞く。商業施設内の店舗に地図ピンを求めない。",
        ),
        # --- 40〜50代 単身・夫婦（子なし）重点見本 ---
        PlaybookItem(
            item_id="PB-MID-SHOPPING-SPECIALTY",
            segment_code="MIDDLE_AGED_NO_KIDS",
            category_code="daily_shopping",
            priority="MUST",
            input_ui_mode="MULTI_SPOT_CARDS",
            theme_title="スーパー・商店街・隣駅店舗の目利き使い分け",
            question_variations=[
                "普段の食料品の買い物で、よく利用するスーパーや商店街のお店を教えてください。（複数入力可）",
                "日々の食材を買うお店について、メインのお店と使い分けているお店があれば教えてください。（複数入力可）",
            ],
            ideal_answer_sample=(
                "「魚はオオゼキ、普段のまとめ買いはオーケー、野菜は商店街の八百屋、24時間の西友は買い足し」のような食材・品質・時間帯別のリアルな使い分け。"
            ),
            followup_flow_sample=(
                "回答「サミットに土日に車で行きます」\n"
                "→ 追い質問①「『サミット』の駐車場は週末でも停めやすいですか？」\n"
                "→ 追い質問②「『サミット』で特に気に入っている売り場や、逆に『もうちょっとこうだったら』と思う点はありますか？」"
            ),
            avoid_ng_note="「土日に行く理由は？」と聞いた直後に「気に入っている点は？」と聞くと回答が重複するため、理由の重複質問をしない。",
        ),
        # --- 60代・70代以上 シニア重点見本 ---
        PlaybookItem(
            item_id="PB-SEN-MEDICAL-MOBILITY",
            segment_code="SENIOR_60_PLUS",
            category_code="medical_public",
            priority="MUST",
            input_ui_mode="MULTI_SPOT_CARDS",
            theme_title="かかりつけ病院・専門クリニックの評判と、坂道・バスの負担感",
            question_variations=[
                "普段かかっている病院・クリニック（内科・眼科・整形外科・歯科など）があれば教えてください。（複数入力可）",
                "健康管理や通院で頼りにしている病院・クリニックがあれば、良い点・気になるところとあわせて教えてください。（複数入力可）",
            ],
            ideal_answer_sample=(
                "総合病院（東邦医大・牧田・労災・赤十字等）と近隣クリニックの使い分け、先生の丁寧さ・検査設備・待ち時間、通院時の自転車の坂道（陸橋・川沿い高低差）や路線バスの本数。"
            ),
            followup_flow_sample=(
                "回答「東邦医大と駅前の眼科に通っています」\n"
                "→ 追い質問①「その眼科を選ばれている理由や、混む時間帯・予約のしやすさはいかがですか？」\n"
                "→ 追い質問②「通院やお買い物の移動で、坂道・陸橋や歩道の段差など負担に感じる場所はありますか？」"
            ),
            avoid_ng_note="シニア子なし世帯に学校・小児科・ベビーカーの質問は絶対に行わない。",
        ),
        # --- 全属性共通（買い物・移動駐輪・街の印象の良否見本） ---
        PlaybookItem(
            item_id="PB-COM-BIKE-PARKING",
            segment_code="COMMON",
            category_code="mobility_access",
            priority="MUST",
            input_ui_mode="TEXT_OR_VOICE",
            theme_title="自転車の利用実態と「駅周りのどこの駐輪場を使っているか」",
            question_variations=[
                "普段よく使う駅の周りで、駐輪場はすぐ停められますか？",
                "駅まで自転車で行かれる際、駅周辺の駐輪場の空き具合や停めやすさはどうですか？",
            ],
            ideal_answer_sample=(
                "停められる／停められないだけでなく、「線路沿いの2時間無料枠」「工学院地下の1日100円駐輪場」「満車なので徒歩に変えている」など具体的な利用場所と実態。"
            ),
            followup_flow_sample=(
                "回答「なかなか停められない」\n"
                "→ 追い質問「混んでいるときは、普段駅の周りのどこの駐輪場に停めることが多いですか？（または徒歩に切り替えたりしますか？）」"
            ),
            avoid_ng_note="「停められない」の一言だけで次の話題へ飛ばず、必ず『どこの駐輪場を使っているか／どう対処しているか』を1回聞く。",
        ),
        PlaybookItem(
            item_id="PB-COM-IMPRESSION-PROS-CONS",
            segment_code="COMMON",
            category_code="safety_impression",
            priority="MUST",
            input_ui_mode="TEXT_OR_VOICE",
            theme_title="街の「暮らしやすい点」と「不便・心配に感じる点」の自然な深掘り",
            question_variations=[
                "実際に住んでみて、この街の「ここは暮らしやすいな」と感じるところはどこですか？（いくつでも結構です）",
                "反対に、住んでいて「ここは不便だな」「ちょっと心配だな」と感じるところはありますか？（いくつでも結構です）",
            ],
            ideal_answer_sample=(
                "複数挙げられた中から、具体的エピソードや場所（📍地図指定）を引き出すと価値が高い点だけを自然に深掘りする。"
            ),
            followup_flow_sample=(
                "回答「地面が平ら。駅に何でもある。駅前が怖いし臭い。自転車が盗まれやすい」\n"
                "→ ❌ 悪い追い質問：「『地面が平ら』と感じるのはどんな場面ですか？」（歩いている時・自転車の時に決まっており不自然！）／「どの駅のことですか？」（最寄り駅が既知なのに聞くのは不自然！）\n"
                "→ ⭕ 良い追い質問：「駅前が怖い・自転車が盗まれやすいとのことですが、特にどの辺りの場所か下の📍ピンマークで教えていただけますか？」→「どんな時間帯や様子で怖いと感じますか？」"
            ),
            avoid_ng_note="「引っかかるところ」のような曖昧な表現は使わず「不便だな・心配だなと感じるところ」と聞く。自明な事実（「坂がない」等）に「どんな場面ですか？」と突っ込まない。",
        ),
        # --- シニア重点＆各世代共通：地域の歴史・文化・残したい地域遺産・趣味と健康 ---
        PlaybookItem(
            item_id="PB-HIST-HERITAGE-SENIOR",
            segment_code="SENIOR_60_PLUS",
            category_code="history_culture_hobby",
            priority="MUST",
            input_ui_mode="MAP_PIN",
            theme_title="その地域の歴史・文化と、次世代へ残したい地域遺産（寺社・史跡・風景・老舗・祭り）",
            question_variations=[
                "この地域の昔からの歴史や文化、お祭り・行事などで、今も大切にされていることや印象に残っていることはありますか？",
                "この街で「これから先もずっと残してほしい」と思う地域の遺産（歴史ある寺社や建物、並木道や水辺の風景、昔ながらの老舗など）があれば教えてください。（下の📍ピンマークで場所も示せます）",
                "長く暮らしていらっしゃる中で、この地域ならではの文化や気風、後世に残したい場所についてお聞かせいただけますか？",
            ],
            ideal_answer_sample=(
                "地域の具体的な寺社・史跡（例：梅屋敷の由来・聖蹟蒲田梅屋敷公園、稗田神社や蒲田八幡神社のお祭り、池上本門寺のお会式など）、"
                "黒湯温泉・銭湯文化、昔ながらの商店街や個人店、桜並木・緑道の風景など、具体的な場所名（または📍地図ピン）とそこにまつわる思い出・魅力まで引き出す。"
            ),
            followup_flow_sample=(
                "回答「秋のお神輿のお祭りと、昔ながらの黒湯の銭湯は残ってほしいですね」\n"
                "→ 追質問1：「お祭りはどこの神社や商店街のあたりで行われるものですか？（よろしければ下の📍ピンマークでも教えていただけます）」\n"
                "→ 追質問2：「黒湯の銭湯も素敵ですね。普段よく行かれる一軒があれば、どんな雰囲気がお好きか教えてください。」"
            ),
            avoid_ng_note="居住年数が短い方（10年未満）には「昔から比べて」と決めつけず、「住んでみて知った地域の歴史やお祭り」として聞くこと。",
        ),
        PlaybookItem(
            item_id="PB-HOBBY-HEALTH-SENIOR",
            segment_code="SENIOR_60_PLUS",
            category_code="history_culture_hobby",
            priority="MUST",
            input_ui_mode="MULTI_SPOT_CARDS",
            theme_title="シニア層の趣味・健康づくり・地域コミュニティ（ウォーキング・銭湯・体操・サークル）",
            question_variations=[
                "普段、健康づくりやご趣味（ウォーキング・散歩、体操・スポーツ施設、銭湯、習い事や地域の集まりなど）でよく行く場所や続けていることはありますか？（複数回答可）",
                "日頃のお体の健康維持や趣味の楽しみで、この辺りで通われている施設や決まったお散歩コースがあれば教えてください。（複数回答可）",
            ],
            ideal_answer_sample=(
                "具体的なコースや施設名（例：呑川緑道や多摩川土手の朝散歩、区民センター・地域センターの体操やサークル、体育館・プール、黒湯温泉・銭湯、園芸・囲碁・カラオケ・図書館など）、"
                "通う頻度・時間帯、一緒に楽しむ仲間や続けやすい環境条件（平坦でベンチがある・お風呂で温まれる等）を引き出す。"
            ),
            followup_flow_sample=(
                "回答「毎朝、緑道を1時間ほど歩いています。週2回は地域センターの体操にも行きます」\n"
                "→ 追質問1：「毎朝歩かれている緑道は、どの辺りの区間をよく歩かれますか？ベンチやトイレなど歩きやすい工夫もありますか？」\n"
                "→ 追質問2：「地域センターの体操は、ご近所の方との交流の場にもなっていますか？」"
            ),
            avoid_ng_note="「運動していますか？」と詰問調で聞かず、趣味・散歩・銭湯・地域の集まりなど幅広い楽しみとして温かく聞く。",
        ),
        PlaybookItem(
            item_id="PB-HIST-HOBBY-COMMON",
            segment_code="COMMON",
            category_code="history_culture_hobby",
            priority="STANDARD",
            input_ui_mode="TEXT_OR_VOICE",
            theme_title="各世代の趣味・健康リフレッシュ習慣と、地域の歴史・お祭り・残したい風景",
            question_variations=[
                "普段、ご自身の趣味や健康づくり・リフレッシュ（ランニングやジム、銭湯・サウナ、習い事など）でよく使う場所やコースはありますか？（複数回答可）",
                "住んでいて感じるこの地域の歴史や文化、地元のお祭り・商店街イベント、あるいは「これからも残してほしい街の風景・お店」があれば教えてください。",
            ],
            ideal_answer_sample=(
                "子育て層なら子どもと参加する地域のお祭り・盆踊りや親自身のリフレッシュ先、単身・共働き層ならランニングコース・24時間ジム・黒湯銭湯サウナや愛着のある老舗・路地風景など、"
                "世代ごとの暮らしと地域の歴史・文化・健康習慣の接点を具体的に引き出す。"
            ),
            followup_flow_sample=(
                "回答「黒湯の銭湯のサウナによく行きます。あと商店街の夏祭りは昔ながらの雰囲気で好きです」\n"
                "→ 追質問1：「黒湯の銭湯はどちらによく行かれますか？仕事帰りや休日など行くタイミングも教えてください。」"
            ),
            avoid_ng_note="「特に知らない・参加していない」と答えた場合は無理に答えさせず、気持ちよく次の話題へ進む。",
        ),
        PlaybookItem(
            item_id="PB-HOUSING-RELOCATION-COMMON",
            segment_code="COMMON",
            category_code="housing_relocation",
            priority="MUST",
            input_ui_mode="TEXT_OR_VOICE",
            theme_title="現在の居住環境・住んだ理由・家賃感（賃貸のみ）・住み替え意向と希望条件",
            question_variations=[
                "現在のお住まいやこの街に住もうと思われた一番のきっかけ・理由は何でしたか？",
                "今後、住み替えや引っ越しを検討されることはありますか？",
            ],
            ideal_answer_sample=(
                "住んだ理由、賃貸/持ち家・居住形態（マンション/戸建て/社宅/シニア施設等）・家族構成、"
                "賃貸なら家賃の割高感・妥当感、住み替え検討の有無、検討中なら希望エリア・戸建てかマンションかとその理由・重視条件（価格・広さ・駅距離・学区等）を自然な対話で引き出す。"
            ),
            followup_flow_sample=(
                "回答「賃貸マンションですが手狭になってきたので住み替えを考えています」\n"
                "→ 追質問1：「今の広さや立地に対して、家賃は高いと感じますか？」\n"
                "→ 追質問2：「住み替えるならどのあたりのエリアで、戸建てとマンションのどちらを考えていますか？」\n"
                "→ 追質問3：「そちらを考えている理由と、検討するときに特に気になること（価格・広さ・駅距離・学区など）を教えてください。」"
            ),
            avoid_ng_note="持ち家・社宅・施設居住者に「家賃」を聞かない。住み替え予定なしの人に「戸建てかマンションか」を無理に聞かない。子なし世帯に「学区」を例示しない。",
        ),
    ]


def ensure_complete_playbook(raw: Optional[InterviewPlaybookConfig]) -> InterviewPlaybookConfig:
    """未設定・一部欠損時でも5セグメントの★重点テーマ優先順＋狙いメモが揃った完全な構成を返す."""
    default_weights = build_default_segment_weights()
    if raw is None:
        return InterviewPlaybookConfig(
            common_guidance_memo=DEFAULT_COMMON_GUIDANCE_MEMO,
            segment_weights=default_weights,
            items=build_default_playbook_items(),
        )

    common_memo = (raw.common_guidance_memo or "").strip() or DEFAULT_COMMON_GUIDANCE_MEMO
    by_seg = {w.segment_code: w for w in raw.segment_weights}
    merged_weights: List[SegmentCategoryWeights] = []
    for dw in default_weights:
        if dw.segment_code in by_seg:
            existing = by_seg[dw.segment_code]
            updates: Dict[str, object] = {}
            if not existing.segment_label_ja:
                updates["segment_label_ja"] = dw.segment_label_ja
            if not existing.focus_categories and not existing.disabled_categories:
                # 旧スキーマ（数値のみ保存されていたデータ）からの移行時：上位テーマから focus_categories を補完
                updates["focus_categories"] = list(dw.focus_categories)
                updates["disabled_categories"] = list(dw.disabled_categories)
            if not existing.guidance_memo.strip():
                updates["guidance_memo"] = dw.guidance_memo
            if updates:
                existing = existing.model_copy(update=updates)
            merged_weights.append(existing)
        else:
            merged_weights.append(dw)

    items = list(raw.items) if raw.items else build_default_playbook_items()
    return InterviewPlaybookConfig(
        common_guidance_memo=common_memo,
        segment_weights=merged_weights,
        items=items,
    )


def resolve_playbook_segment_code(
    age_band: Optional[str],
    has_kids: bool,
    preschool_only: bool,
) -> PlaybookSegmentCode:
    if has_kids:
        return "FAMILY_PRESCHOOL" if preschool_only else "FAMILY_SCHOOL_AGE"
    ab = (age_band or "UNKNOWN").strip().upper()
    if ab in ("60S", "70_PLUS"):
        return "SENIOR_60_PLUS"
    if ab in ("40S", "50S"):
        return "MIDDLE_AGED_NO_KIDS"
    return "YOUNG_ADULT_NO_KIDS"


def get_weights_for_segment(
    config: Optional[InterviewPlaybookConfig],
    segment_code: PlaybookSegmentCode,
) -> SegmentCategoryWeights:
    ensured = ensure_complete_playbook(config)
    for w in ensured.segment_weights:
        if w.segment_code == segment_code:
            return w
    return build_default_segment_weights()[0]


def format_playbook_guidance_for_prompt(
    config: Optional[InterviewPlaybookConfig],
    segment_code: PlaybookSegmentCode,
) -> str:
    """回答者世代の『★重点テーマ（優先順）』＋『共通・世代別の聞き方の狙いメモ』をAIプロンプトへ整形する."""
    ensured = ensure_complete_playbook(config)
    weights = get_weights_for_segment(ensured, segment_code)
    w_map = weights.as_dict()
    focus_list = list(weights.focus_categories or [])
    disabled_set = set(weights.disabled_categories or [])
    for k, v in w_map.items():
        if v <= 0:
            disabled_set.add(k)

    priority_lines: List[str] = [
        f"対象セグメント: {SEGMENT_LABELS_JA.get(segment_code, segment_code)}"
    ]
    for rank_idx, cat_code in enumerate(focus_list, start=1):
        if cat_code in disabled_set:
            continue
        priority_lines.append(
            f"  - 【★重点テーマ 第{rank_idx}優先】 {CATEGORY_LABELS_JA.get(cat_code, cat_code)}\n"
            f"      → 前半から優先して取り上げ、事実確認だけで終わらせず、その場所・出来事に対する『良し悪し・感情（安心/不安/愛着/誇り等）・思い・これからへの期待や要望』まで3〜4往復じっくり自然な会話で引き出すこと！"
        )

    for cat_code, label_ja in CATEGORY_LABELS_JA.items():
        if cat_code in focus_list or cat_code in disabled_set:
            continue
        priority_lines.append(
            f"  - 【○通常テーマ】 {label_ja}（基本の利用実態と良し悪し・思いを1〜2往復でテンポよく確認し、話が盛り上がれば拾う）"
        )

    if disabled_set:
        off_labels = " ／ ".join(CATEGORY_LABELS_JA.get(c, c) for c in disabled_set)
        priority_lines.append(f"  - 【ー対象外（聞かない）】 {off_labels}")

    seg_memo = (weights.guidance_memo or "").strip() or "（特記事項なし）"

    return (
        "【A. インタビュー共通の対話ゴール（定型質問の棒読み禁止・AIならではの深掘り）】\n"
        + ensured.common_guidance_memo.strip()
        + "\n\n【B. この回答者世代の『★重点テーマ（優先順位順）』と深掘りメリハリ】\n"
        + "\n".join(priority_lines)
        + "\n\n【C. この世代に対するディレクターからの狙いメモ】\n"
        + seg_memo
    )


def export_playbook_items_csv(config: Optional[InterviewPlaybookConfig]) -> str:
    ensured = ensure_complete_playbook(config)
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf)
    writer.writerow(
        [
            "item_id",
            "segment_code",
            "category_code",
            "priority",
            "input_ui_mode",
            "enabled",
            "theme_title",
            "question_variations",
            "ideal_answer_sample",
            "followup_flow_sample",
            "avoid_ng_note",
        ]
    )
    for it in ensured.items:
        writer.writerow(
            [
                it.item_id,
                it.segment_code,
                it.category_code,
                it.priority,
                it.input_ui_mode,
                "1" if it.enabled else "0",
                it.theme_title,
                " | ".join(it.question_variations),
                it.ideal_answer_sample,
                it.followup_flow_sample,
                it.avoid_ng_note,
            ]
        )
    return buf.getvalue()


def import_playbook_items_csv(
    csv_text: str,
    existing_items: List[PlaybookItem],
    mode: Literal["merge", "replace"] = "merge",
) -> Tuple[List[PlaybookItem], int]:
    cleaned = (csv_text or "").lstrip("\ufeff").strip()
    if not cleaned:
        return existing_items, 0
    reader = csv.DictReader(io.StringIO(cleaned))
    parsed: List[PlaybookItem] = []
    valid_segs = set(SEGMENT_LABELS_JA.keys())
    valid_cats = set(CATEGORY_LABELS_JA.keys())
    for idx, row in enumerate(reader, start=1):
        title = (row.get("theme_title") or row.get("テーマ") or "").strip()
        if not title:
            continue
        seg = (row.get("segment_code") or row.get("属性区分") or "COMMON").strip().upper()
        if seg not in valid_segs:
            seg = "COMMON"
        cat = (row.get("category_code") or row.get("カテゴリ") or "daily_shopping").strip()
        if cat not in valid_cats:
            cat = "daily_shopping"
        prio = (row.get("priority") or row.get("必須度") or "MUST").strip().upper()
        if prio not in ("MUST", "STANDARD", "DEEP"):
            prio = "MUST"
        ui_mode = (row.get("input_ui_mode") or row.get("入力UI") or "TEXT_OR_VOICE").strip().upper()
        if ui_mode not in ("TEXT_OR_VOICE", "MULTI_SPOT_CARDS", "MAP_PIN"):
            ui_mode = "TEXT_OR_VOICE"
        en_raw = (row.get("enabled") or "1").strip().lower()
        enabled = en_raw not in ("0", "false", "no", "off")
        q_raw = (row.get("question_variations") or row.get("質問例") or "").strip()
        q_list = [s.strip() for s in q_raw.split("|") if s.strip()]
        iid = (row.get("item_id") or f"PB-CSV-{idx:03d}").strip()[:64]
        parsed.append(
            PlaybookItem(
                item_id=iid,
                segment_code=seg,  # type: ignore[arg-type]
                category_code=cat,  # type: ignore[arg-type]
                priority=prio,  # type: ignore[arg-type]
                input_ui_mode=ui_mode,  # type: ignore[arg-type]
                theme_title=title[:120],
                question_variations=q_list[:5],
                ideal_answer_sample=(row.get("ideal_answer_sample") or row.get("答え見本") or "").strip()[:1000],
                followup_flow_sample=(row.get("followup_flow_sample") or row.get("追い質問サンプル") or "").strip()[:1500],
                avoid_ng_note=(row.get("avoid_ng_note") or row.get("NG注意") or "").strip()[:600],
                enabled=enabled,
            )
        )

    if mode == "replace":
        return parsed, len(parsed)

    by_id: Dict[str, PlaybookItem] = {it.item_id: it for it in existing_items}
    for p in parsed:
        by_id[p.item_id] = p
    return list(by_id.values()), len(parsed)
