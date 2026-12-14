from __future__ import annotations

import logging
import math
import re
from typing import Any, Dict, List, Optional, Tuple

import httpx

from app.core.config import settings
from app.schemas.interview import AreaBrief, MapPinData

logger = logging.getLogger("areavoice.interview.external_place_lookup")

# -----------------------------------------------------------------------------
# Layer 1: 広域生活圏・隣駅商業施設・都市モビリティ知識辞書（0ms 即時解決）
# 対象エリア内だけでなく、住民が日常・休日によく利用する隣駅・沿線拠点・都市サービスを網羅
# -----------------------------------------------------------------------------
WIDE_AREA_LIVING_SPHERE_GAZETTEER: List[Dict[str, str]] = [
    {
        "keywords": "ラゾーナ|ラゾーナ川崎|LAZONA",
        "canonical": "ラゾーナ川崎（JR川崎駅西口直結）",
        "note": "蒲田からJR京浜東北線で1駅（約4分）の大型商業施設。スーパー三和、ビックカメラ、アカチャンホンポ、ユニクロ、映画館（109シネマズ）、多数の飲食店・フードコートがあり、蒲田・梅屋敷住民の休日お出かけの定番拠点。回答者が『ラゾーナ』と呼ぶ場合は『プラザ』を無理に付けず『ラゾーナ』と呼ぶこと。",
    },
    {
        "keywords": "アトレ大森",
        "canonical": "アトレ大森（JR大森駅直結）",
        "note": "蒲田からJR京浜東北線で東京方面へ1駅（約3分）の駅ビル商業施設。成城石井、東急ストア、ユニクロ、書籍、レストラン街などがある。",
    },
    {
        "keywords": "アトレ川崎",
        "canonical": "アトレ川崎（JR川崎駅直結）",
        "note": "蒲田からJR京浜東北線で横浜方面へ1駅の川崎駅ビル商業施設。",
    },
    {
        "keywords": r"^アトレ$|アトレに|アトレへ|アトレで|アトレよく",
        "canonical": "アトレ（大森駅直結『アトレ大森』または川崎駅直結『アトレ川崎』）",
        "note": "蒲田駅自体にはアトレはないが、1駅隣の大森駅に『アトレ大森』、逆方向の1駅隣の川崎駅に『アトレ川崎』がある。『どの場所ですか？』と無知な聞き方をせず、『大森駅のアトレですか、それとも川崎駅のアトレですか？』と選択肢チップ付きで確認すること。",
    },
    {
        "keywords": "アゼリア|川崎アゼリア",
        "canonical": "川崎アゼリア（JR川崎駅東口地下街）",
        "note": "JR川崎駅と京急川崎駅を結ぶ大型地下街。惣菜・食品・飲食店が充実。",
    },
    {
        "keywords": "チネチッタ|ラチッタデッラ|ラ・チッタデッラ",
        "canonical": "ラ チッタデッラ（川崎駅東口）",
        "note": "川崎駅東口の映画館（チネチッタ）・レストラン・ライブ複合施設。",
    },
    {
        "keywords": "イトーヨーカドー大森|大森のヨーカドー|ヨーカドー",
        "canonical": "イトーヨーカドー大森店（大森駅・大森海岸駅近く）",
        "note": "大森駅東口側の大型ショッピングセンター。ファミリー層の週末買い物・フードコート利用が多い。",
    },
    {
        "keywords": "ユザワヤ",
        "canonical": "ユザワヤ 蒲田店（JR蒲田駅南口すぐ）",
        "note": "JR蒲田駅南口にある創業地・大型手芸・ホビー用品専門店。",
    },
    {
        "keywords": "アプリコ",
        "canonical": "大田区民ホール・アプリコ（JR蒲田駅東口徒歩約3分）",
        "note": "蒲田駅東口にある大田区の代表的な文化ホール・コンサート・地域イベント施設。",
    },
    {
        "keywords": "観覧車|かまたえん",
        "canonical": "東急プラザ蒲田 屋上『かまたえん（幸せの観覧車）』",
        "note": "蒲田駅直結・東急プラザ蒲田の屋上遊園地にある都内唯一の屋上観覧車。地域の象徴的な風景。",
    },
    {
        "keywords": "羽田エアポートガーデン|羽田空港",
        "canonical": "羽田空港・羽田エアポートガーデン",
        "note": "京急蒲田駅から空港線ですぐアクセスできる大型複合施設・空港展望・飲食スポット。",
    },
    {
        "keywords": "イノベーションシティ|HICity|天空橋",
        "canonical": "羽田イノベーションシティ（天空橋駅直結）",
        "note": "京急空港線・東京モノレール天空橋駅直結の複合施設（足湯スカイデッキ・イベント・飲食店）。",
    },
    {
        "keywords": "平和島|BIGFUN|ビッグファン",
        "canonical": "平和島公園・BIGFUN平和島",
        "note": "大田区平和島の大型レジャー・映画・温浴・ドンキホーテ・アスレチック公園エリア。",
    },
    {
        "keywords": "ふるさとの浜辺|大森ふるさとの浜辺公園|ふる浜|古浜|ふるさとの森",
        "canonical": "大森ふるさとの浜辺公園（地元通称：ふる浜）",
        "note": "梅屋敷・大森東側から自転車等でアクセスできる砂浜と長いローラー滑り台のある区立海浜公園。地元の子育て世帯からは『ふる浜』とも呼ばれる。",
    },
    {
        "keywords": "マチノマ|マチノマ大森",
        "canonical": "マチノマ大森（大田区大森西3丁目）",
        "note": "梅屋敷駅・大森町駅エリアから徒歩・自転車圏の商業施設。1階に『ライフ マチノマ大森店』、フードコート・休憩スペース、100円ショップ（ダイソー）、ノジマ、クリニックモール等が入る。",
    },
    {
        "keywords": "トラックス|大井町トラックス|OIMACHI TRACKS",
        "canonical": "OIMACHI TRACKS（大井町トラックス：JR大井町駅直結の大型複合商業施設）",
        "note": "蒲田からJR京浜東北線で2駅（約7分）の大井町駅直結の大型複合商業施設（ショップ・レストラン・シネマ・ホテル等）。施設内の飲食店（ラーメン店・カフェ等）が話題に出た際は、建物内のため地図ピン（📍地図）は案内せず、Web検索結果の店舗名候補を ui_choice_chips に提示すること。",
    },
    {
        "keywords": "サミット",
        "canonical": "サミットストア（大田区内の実在店舗：大田中央店／久が原店／大森西店）",
        "note": "大田区内には『サミットストア 大田中央店（大田区中央7丁目）』『サミットストア 久が原店（久が原3丁目）』『サミットストア 大森西店（大森西2丁目）』などがある（※実在しない店舗名は絶対に出さないこと！）。単に『サミット』と出た場合はこれら実在店舗を ui_choice_chips に出すこと。",
    },
    {
        "keywords": "オオゼキ|オーゼキ",
        "canonical": "オオゼキ（池上店／大森駅前店／上池台店など）",
        "note": "鮮魚（刺身）・精肉・青果の鮮度と特売で人気の食品スーパー。西蒲田・蓮沼側からは東急池上線池上駅前の『オオゼキ 池上店』へ自転車で買い出しに行く住民が多く、大森側には『オオゼキ 大森駅前店』もある。",
    },
    {
        "keywords": "ベニースーパー|ベニスーパー|ベニスパー",
        "canonical": "ベニースーパー 西蒲田店（西蒲田1丁目・光明幼稚園近く）",
        "note": "西蒲田1丁目にある地域密着スーパー。野菜などが手頃で店員も親しみやすく、近隣住民の日常買い足しに使われる。",
    },
    {
        "keywords": "貝殻公園|中蒲田公園|仲蒲田公園",
        "canonical": "中蒲田公園（通称：貝殻公園／仲蒲田公園）",
        "note": "京急蒲田駅近く・東口側の広めの公園。遊具の形から地元では『貝殻公園』とも呼ばれ、京急線の電車が見え、ボール遊びスペースや夏の水遊び場があり子どもに人気。",
    },
    {
        "keywords": "タイヤ公園|西六郷公園",
        "canonical": "西六郷公園（通称：タイヤ公園・西六郷1丁目）",
        "note": "JR京浜東北線沿いの大田区名物公園。タイヤの怪獣・大型滑り台・屋内休憩スペースがあり、土日は混み合うが平日昼間は空いている。",
    },
    {
        "keywords": "カムカム|カムカム新蒲田|鹿川新蒲田",
        "canonical": "カムカム新蒲田（新蒲田一丁目複合施設）",
        "note": "大田区の複合公共施設。区民活動施設・ホール・音楽スタジオ・小学生や中高生のフリースペースや自習室・子育て支援施設が揃う。",
    },
    {
        "keywords": "ささだ|笹田小児科|ささだ小児科",
        "canonical": "ささだ小児科クリニック（東矢口・スギドラッグ東矢口店と同一フロア併設）",
        "note": "スギ薬局と同じフロアに入っている小児科。感染症疑い時の個室対応や、診察後すぐ隣のスギ薬局で処方薬を受け取れる動線が子育て世帯に好評。",
    },
    {
        "keywords": "大川こども|大川子供|大川小児科",
        "canonical": "大川こども・内科クリニック（矢口渡・多摩川寄り）",
        "note": "日曜午前や祝日・休日にも診療していることで西蒲田・矢口周辺の子育て世帯に広く知られる小児科・内科クリニック。",
    },
    {
        "keywords": "かげ山小児科|影山小児科|影山クリニック|おはな小児科|オハナ小児科|えすはこども",
        "canonical": "池上・大森エリアの人気小児科（かげ山小児科／池上オハナ小児科／えすはこどもクリニック等）",
        "note": "西蒲田・蒲田エリアから自転車や電車で5〜10分圏の池上駅周辺（かげ山小児科・池上オハナ小児科）や大森赤十字病院近く（えすはこどもクリニック）をかかりつけにする子育て世帯も多い。",
    },
    {
        "keywords": "とんかつ檍|とんかつ青き|とんかつ青木|とんかつ大きい",
        "canonical": "とんかつ 檍（あおき：蒲田本店［蒲田5丁目］／京急蒲田店［あすと内］）",
        "note": "蒲田を代表する行列とんかつ名店（音声入力では『青木』『大きい』と誤変換されやすい）。JR東口側の蒲田本店と京急蒲田あすと内の京急蒲田店がある。",
    },
    {
        "keywords": "歓迎|ホアンヨン|你好|ニイハオ|ニーハオ|春香園|金春|コンパル",
        "canonical": "蒲田名物・羽根つき餃子の名店（歓迎［ホアンヨン］／你好［ニイハオ］／春香園／金春［コンパル］）",
        "note": "蒲田発祥の羽根つき餃子を代表する中華料理店群。駅周辺やあすと・サンライズ周辺に本店・別館がある。",
    },
    {
        "keywords": "ともちん|ニューともちん|煮干しマニア|NIBOSHIMANIA|ナポレオン軒",
        "canonical": "蒲田の人気ラーメン店（新橋ニューともちんラーメン西口駅前店／NIBOSHIMANIA／中華そばナポレオン軒京急蒲田店）",
        "note": "蒲田駅西口駅前の24時間営業『新橋ニューともちんラーメン』、西蒲田の行列店『NIBOSHIMANIA』、京急蒲田あすと内の『中華そば ナポレオン軒』など地元で人気のラーメン店。",
    },
    {
        "keywords": "蒲田温泉|ゆ〜シティ|ゆーシティ|改正湯|はすぬま温泉|黒湯",
        "canonical": "蒲田の黒湯温泉・銭湯（蒲田温泉／ゆ〜シティ蒲田／改正湯／はすぬま温泉など）",
        "note": "大田区・蒲田名物の天然黒湯温泉銭湯。地元住民の日常入浴や休日のリフレッシュ先として親しまれている。",
    },
    {
        "keywords": "ボヌール|リヨンセレブ|ソングバード|SONGBIRD",
        "canonical": "蒲田・梅屋敷の人気ベーカリー（ブーランジェリー ボヌール梅屋敷店／リヨンセレブ梅屋敷店／SONGBIRD BAKERY）",
        "note": "ぷらもーる梅屋敷商店街の『ボヌール』『リヨンセレブ』、呑川沿いの『SONGBIRD BAKERY』など地元住民が通うパン屋。",
    },
    {
        "keywords": "かきぬま|吉津屋|さわみつ|肉の山牛|ゆーきや",
        "canonical": "商店街の生鮮専門店（梅屋敷『かきぬま』『肉の山牛』『ゆーきや』／西口サンロード『吉津屋』／グランデュオ『さわみつ青果』）",
        "note": "スーパーとは別に『野菜や果物が安い』『お肉が良い』という理由で地元住民が使い分ける青果店・精肉店。",
    },
    {
        "keywords": "本門寺|池上本門寺",
        "canonical": "池上本門寺（東急池上線 池上駅）",
        "note": "蒲田駅から東急池上線で2駅の由緒ある寺院・広い境内と公園・お会式で有名。",
    },
    {
        "keywords": "多摩川|六郷土手",
        "canonical": "多摩川河川敷・多摩川緑地（六郷土手周辺）",
        "note": "蒲田エリア南端の多摩川沿い緑地。散歩・ランニング・サイクリング・子どもの遊び場として定番。",
    },
    {
        "keywords": "呑川|呑み川|のみがわ",
        "canonical": "呑川・呑川緑道（西蒲田〜蒲田〜大森西〜京急蒲田・梅屋敷北側を流れる川沿い遊歩道・桜並木）",
        "note": "蒲田エリアを横断する川沿いルート・緑道。春は桜並木が有名で、日常の散歩・ジョギング・犬の散歩の定番コース。",
    },
    {
        "keywords": "ループ|LUUP|luup",
        "canonical": "LUUP（ループ：電動キックボード・電動アシスト自転車シェア）",
        "note": "駅周辺や街角ポートで貸し出されている電動マイクロモビリティ。",
    },
    {
        "keywords": "コストコ",
        "canonical": "コストコホールセール 川崎倉庫店（川崎区殿町・産業道路沿い）",
        "note": "蒲田・川崎エリアから車等でまとめ買いに行く人が多い大型会員制倉庫店。",
    },
    {
        "keywords": "タリーズ|TULLY",
        "canonical": "タリーズコーヒー（グランデュオ蒲田店 ／ 東急プラザ蒲田店の2店舗）",
        "note": "蒲田駅周辺には『タリーズコーヒー グランデュオ蒲田店』と『タリーズコーヒー 東急プラザ蒲田店』の2店舗がある（※『タリーズコーヒー 蒲田五丁目店』という店舗は実在しないため絶対に出さないこと！）。すでに回答者が『グランデュオと東急プラザを使い分けている』と両方答えている場合は店舗の再確認はせず理由へ進むこと。未特定の場合は『グランデュオのタリーズですか？東急プラザのタリーズですか？（別の場所の場合は地図からも示せます）』と確認すること。",
    },
    {
        "keywords": "東急ストア",
        "canonical": "東急ストア（東急ストア 蒲田店 ／ 東急ストア プラザ蒲田店の2店舗）",
        "note": "蒲田駅には1階の『東急ストア 蒲田店』と東急プラザ地下1階の『東急ストア プラザ蒲田店』の2店舗がある。単に『東急ストア』と出た場合はこの2店舗のどちらかを ui_choice_chips 付きで確認すること。",
    },
    {
        "keywords": "成城石井",
        "canonical": "成城石井 グランデュオ蒲田店（グランデュオ蒲田 西館地下1階）",
        "note": "グランデュオ蒲田にある店舗は正式名称『成城石井 グランデュオ蒲田店』。返答時は『成城石井 グランデュオ蒲田店ですね！』と正式店名を確定させて受けること。",
    },
    {
        "keywords": "さわもと|澤本クリニック",
        "canonical": "梅屋敷さわもとクリニック（大森西6丁目・梅屋敷周辺）",
        "note": "正式名称は『梅屋敷さわもとクリニック』。単に『さわもとクリニック』と出た場合は『梅屋敷さわもとクリニックのことですか？』と確認し、続けて『梅屋敷さわもとクリニックのいいと思うところ（例えば比較的空いている、先生が親切、夜間診療を行っているなど）を教えてください』と1問ずつ聞くこと。",
    },
    {
        "keywords": "びわこ|琵琶湖",
        "canonical": "喫茶 琵琶湖（梅屋敷ぷらもーる商店街の老舗純喫茶）",
        "note": "ぷらもーる梅屋敷商店街にある有名な老舗純喫茶『喫茶 琵琶湖』。必ず拾って場所の確認とそこへ行く理由・いいと思う点を深掘りすること。",
    },
    {
        "keywords": "公文|くもん|KUMON",
        "canonical": "公文式教室（蒲田・梅屋敷エリア内に複数教室あり）",
        "note": "公文（くもん）が出た場合は絶対に素通りせず、①『どこの公文教室に通われていますか？（だいたいの場所や地図ピンでも大丈夫です）』→ ②『その公文教室を選んだ理由・通う理由を教えてください』の順で必ず深掘りすること！",
    },
]

# メモリ内キャッシュ（外部APIへの同一クエリ重複通信をゼロにする）
_EXTERNAL_LOOKUP_CACHE: Dict[str, str] = {}

_STOP_QUERY_WORDS = frozenset(
    {
        "ない",
        "なし",
        "特にない",
        "わからない",
        "わかりません",
        "覚えていない",
        "ほぼ毎日",
        "毎日",
        "週末",
        "平日",
        "スーパー",
        "コンビニ",
        "ドラッグストア",
        "公園",
        "病院",
        "小学校",
        "中学校",
        "区役所",
        "図書館",
        "自転車",
        "電車",
        "バス",
        "徒歩",
        "家族",
        "子供",
        "子ども",
        "一人",
    }
)

_CANDIDATE_PLACE_TOKEN_RE = re.compile(
    r"([ァ-ヶー]{3,16}|[一-龠々ぁ-んァ-ヶー]{2,18}(?:店|屋|亭|堂|庵|軒|苑|館|園|病院|医院|クリニック|歯科|小児科|薬局|神社|寺|モール|プラザ|ビル|通り|商店街|緑道|教室|スタジオ|スクール|塾|カフェ|ベーカリー|パン|うなぎ|鰻|寿司|鮨|餃子|焼肉|中華|そば|蕎麦|うどん))"
)


def match_wide_area_gazetteer(text: str) -> List[str]:
    """広域生活圏辞書（隣駅商業施設・LUUP等）にヒットした解説メモを返す."""
    s = (text or "").strip()
    if not s:
        return []
    notes: List[str] = []
    for entry in WIDE_AREA_LIVING_SPHERE_GAZETTEER:
        if re.search(entry["keywords"], s, flags=re.I):
            notes.append(f"・{entry['canonical']}: {entry['note']}")
    return notes


def extract_unknown_place_queries(text: str, area_brief: AreaBrief) -> List[str]:
    """回答者テキストから地域辞書・広域辞書に未登録の固有名詞候補を最大2件抽出する."""
    s = (text or "").strip()
    if not s or s.startswith("📍地図で") or len(s) > 160:
        return []

    known_names_norm = [re.sub(r"\s+", "", p.name) for p in (area_brief.known_places or [])]
    for p in area_brief.known_places or []:
        known_names_norm.extend(re.sub(r"\s+", "", a) for a in (p.aliases or []))

    candidates: List[str] = []
    # 短い回答そのものが店名・施設名らしい場合（例：「うなぎの寿々喜」「東急ストア」「サミット」）
    compact = re.sub(r"[。、！？!?\s]", "", s)
    if (
        2 <= len(compact) <= 18
        and compact not in _STOP_QUERY_WORDS
        and not any(w in compact for w in ("行きます", "使います", "あります", "ません", "です", "ます", "から", "ので", "けど", "しらない", "知らない", "いらない"))
    ):
        candidates.append(s)

    for m in _CANDIDATE_PLACE_TOKEN_RE.finditer(s):
        tok = m.group(1).strip()
        if tok and tok not in _STOP_QUERY_WORDS and tok not in candidates:
            candidates.append(tok)

    filtered: List[str] = []
    for c in candidates:
        c_norm = re.sub(r"\s+", "", c)
        if any(c_norm in kn or kn in c_norm for kn in known_names_norm if kn):
            continue
        if match_wide_area_gazetteer(c):
            continue
        filtered.append(c)
        if len(filtered) >= 2:
            break
    return filtered


async def _query_google_places_text(
    query: str,
    center_lat: float,
    center_lng: float,
    api_key: str,
) -> Optional[str]:
    """Google Places Text Search API (New v1) で周辺〜隣駅圏（半径15km）の施設情報を検索する."""
    url = "https://places.googleapis.com/v1/places:searchText"
    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": api_key,
        "X-Goog-FieldMask": "places.displayName,places.formattedAddress,places.primaryTypeDisplayName",
    }
    payload = {
        "textQuery": query,
        "languageCode": "ja",
        "maxResultCount": 2,
        "locationBias": {
            "circle": {
                "center": {"latitude": center_lat, "longitude": center_lng},
                "radius": 15000.0,
            }
        },
    }
    try:
        async with httpx.AsyncClient(timeout=2.2) as client:
            resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code == 200:
                places = resp.json().get("places") or []
                if places:
                    lines: List[str] = []
                    for pl in places[:2]:
                        dname = (pl.get("displayName") or {}).get("text") or query
                        addr = re.sub(r"^日本、〒\d{3}-\d{4}\s*", "", pl.get("formattedAddress") or "")
                        ptype = (pl.get("primaryTypeDisplayName") or {}).get("text") or ""
                        type_part = f"（{ptype}）" if ptype else ""
                        lines.append(f"{dname}{type_part}［所在地: {addr}］")
                    return f"・『{query}』の外部地図検索結果: " + " ／ ".join(lines)
    except Exception as exc:
        logger.debug("Google Places lookup skipped for %s: %s", query, type(exc).__name__)
    return None


async def search_google_place_candidates(
    query: str,
    center_lat: float,
    center_lng: float,
    api_key: str,
    radius_m: float = 3000.0,
    max_results: int = 3,
) -> List[Dict[str, Any]]:
    """地域辞書にないスポット名を Google Places Text Search (New) で探し、地図ピン候補を返す.

    対象エリア中心から半径 radius_m（既定3km）の範囲を優先して検索する。失敗時は空リスト。
    戻り値: [{"place_id", "name", "address", "lat", "lng"}, ...]
    """
    q = (query or "").strip()
    if not q or not api_key:
        return []
    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": api_key,
        "X-Goog-FieldMask": "places.id,places.displayName,places.formattedAddress,places.location",
    }
    payload = {
        "textQuery": q,
        "languageCode": "ja",
        "regionCode": "JP",
        "maxResultCount": max(1, min(int(max_results), 5)),
        "locationBias": {
            "circle": {
                "center": {"latitude": center_lat, "longitude": center_lng},
                "radius": float(radius_m),
            }
        },
    }
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.post(
                "https://places.googleapis.com/v1/places:searchText", headers=headers, json=payload
            )
        if resp.status_code != 200:
            logger.info("Google Places candidates HTTP %s for %s", resp.status_code, q)
            return []
        out: List[Dict[str, Any]] = []
        for pl in resp.json().get("places") or []:
            loc = pl.get("location") or {}
            lat, lng = loc.get("latitude"), loc.get("longitude")
            if lat is None or lng is None:
                continue
            # エリアから極端に遠い候補（同名の別地域の店など）は除外する
            if _haversine_meters(center_lat, center_lng, float(lat), float(lng)) > radius_m * 2:
                continue
            addr = re.sub(r"^日本、(〒\d{3}-\d{4}\s*)?", "", pl.get("formattedAddress") or "")
            out.append(
                {
                    "place_id": f"gplace:{pl.get('id') or ''}",
                    "name": ((pl.get("displayName") or {}).get("text") or q)[:80],
                    "address": addr[:120],
                    "lat": float(lat),
                    "lng": float(lng),
                }
            )
        return out[:max_results]
    except Exception as exc:  # ネットワーク不調時は辞書外扱いのまま（地図タップで指定）
        logger.debug("Google Places candidates skipped for %s: %s", q, type(exc).__name__)
        return []


async def _query_osm_nominatim(
    query: str,
    center_lat: float,
    center_lng: float,
) -> Optional[str]:
    """APIキー未設定・制限時でも動作する OpenStreetMap Nominatim 広域周辺検索（半径約20km）."""
    viewbox = f"{center_lng - 0.20:.4f},{center_lat + 0.18:.4f},{center_lng + 0.20:.4f},{center_lat - 0.18:.4f}"
    params = {
        "q": query,
        "format": "jsonv2",
        "accept-language": "ja",
        "countrycodes": "jp",
        "viewbox": viewbox,
        "bounded": "1",
        "limit": "2",
    }
    headers = {"User-Agent": "AreaVoiceInterviewV2/2.0 (local-research-assistant)"}
    try:
        async with httpx.AsyncClient(timeout=1.8) as client:
            resp = await client.get(
                "https://nominatim.openstreetmap.org/search",
                params=params,
                headers=headers,
            )
            if resp.status_code == 200:
                rows = resp.json()
                if isinstance(rows, list) and rows:
                    items: List[str] = []
                    for r in rows[:2]:
                        name = str(r.get("name") or query).strip()
                        disp = str(r.get("display_name") or "")
                        short_addr = "・".join([p.strip() for p in disp.split(",")[:4] if p.strip()])
                        cat = str(r.get("type") or "")
                        items.append(f"{name}（{cat} / {short_addr}）")
                    return f"・『{query}』の広域地図検索結果: " + " ／ ".join(items)
    except Exception as exc:
        logger.debug("OSM Nominatim lookup skipped for %s: %s", query, type(exc).__name__)
    return None


async def _query_openai_web_search(
    query: str,
    area_name: str,
    openai_api_key: str,
) -> Optional[str]:
    """OpenAI Responses API (web_search_preview) を用いて個人のクリニック・習い事教室・飲食店・隣駅施設をリアルタイムWeb検索する."""
    if not openai_api_key:
        return None
    area_hint = area_name.replace("エリア", "").replace("・", " ").strip()
    url = f"{(settings.OPENAI_API_BASE or 'https://api.openai.com/v1').rstrip('/')}/responses"
    headers = {
        "Authorization": f"Bearer {openai_api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": "gpt-4o-mini",
        "tools": [
            {
                "type": "web_search_preview",
                "search_context_size": "low",
                "user_location": {"type": "approximate", "country": "JP"},
            }
        ],
        "input": (
            f"「{area_hint}」またはその近隣駅（川崎・大森等）にある「{query}」という施設・店舗・クリニックについてWeb検索し、"
            "正式名称・最寄り駅（何口側か）・住所の町名・何の施設（診療科や業種）かを1〜2文（120文字以内）で簡潔に事実のみ答えてください。"
            "複数店舗ある場合は候補を列挙してください。"
        ),
    }
    try:
        async with httpx.AsyncClient(timeout=3.8) as client:
            resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code == 200:
                data = resp.json()
                out_texts: List[str] = []
                for item in data.get("output") or []:
                    if item.get("type") == "message":
                        for c in item.get("content") or []:
                            if c.get("type") in ("output_text", "text") and c.get("text"):
                                out_texts.append(str(c["text"]).strip())
                merged = " ".join(out_texts).strip()
                merged = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", merged)
                merged = re.sub(r"\s+", " ", merged)[:260]
                if merged:
                    return f"・『{query}』のリアルタイムWeb検索補足: {merged}"
    except Exception as exc:
        logger.debug("OpenAI web_search_preview skipped for %s: %s", query, type(exc).__name__)
    return None


_TENANT_GENRE_KEYWORDS = (
    "ラーメン",
    "中華",
    "イタリアン",
    "パスタ",
    "カフェ",
    "喫茶",
    "パン",
    "ベーカリー",
    "焼肉",
    "寿司",
    "鮨",
    "うどん",
    "そば",
    "蕎麦",
    "定食",
    "居酒屋",
    "レストラン",
    "フードコート",
    "本屋",
    "書店",
    "雑貨",
)


async def resolve_external_place_supplements(
    latest_text: str,
    area_brief: AreaBrief,
    area_name: str = "",
    openai_api_key: str = "",
    allow_live_http: bool = True,
    context_facility_name: str = "",
) -> List[str]:
    """回答内の隣駅商業施設・複合施設内テナント・未知のクリニック・個人店等を広域辞書＋Google Places＋Web検索APIで即時補足する."""
    notes: List[str] = match_wide_area_gazetteer(latest_text)
    if context_facility_name:
        for ctx_note in match_wide_area_gazetteer(context_facility_name):
            if ctx_note not in notes:
                notes.append(ctx_note)

    if not allow_live_http:
        return notes
    use_openai_search = bool(
        openai_api_key and (settings.LLM_PRIMARY_PROVIDER or "").lower() == "openai"
    )

    # 大井町トラックス・ラゾーナ川崎・駅ビル等の複合施設について話している最中に「ラーメン屋」「カフェ」等のジャンル名が出た場合、施設内テナント名をWeb検索して候補チップ化する
    stripped_latest = (latest_text or "").strip()
    if (
        context_facility_name
        and use_openai_search
        and len(stripped_latest) <= 36
        and any(gk in stripped_latest for gk in _TENANT_GENRE_KEYWORDS)
    ):
        tenant_q = f"{context_facility_name} {stripped_latest} テナント 店舗名"
        t_cache_key = f"TENANT:{tenant_q}"
        if t_cache_key in _EXTERNAL_LOOKUP_CACHE:
            if _EXTERNAL_LOOKUP_CACHE[t_cache_key]:
                notes.append(_EXTERNAL_LOOKUP_CACHE[t_cache_key])
        else:
            tenant_res = await _query_openai_web_search(tenant_q, context_facility_name, openai_api_key)
            if tenant_res:
                enriched_tenant = (
                    f"{tenant_res} （※『{context_facility_name}』の建物内テナントのため地図ピン指定は不要［suggest_map_pin: false］とし、"
                    "該当する店舗名候補を ui_choice_chips に並べて『〇〇でしょうか？（一覧になければ自由入力や「店名は覚えていない」も選べます）』と確認すること！）"
                )
                _EXTERNAL_LOOKUP_CACHE[t_cache_key] = enriched_tenant
                notes.append(enriched_tenant)
            else:
                _EXTERNAL_LOOKUP_CACHE[t_cache_key] = ""

    unknown_queries = extract_unknown_place_queries(latest_text, area_brief)
    gmaps_key = (settings.GOOGLE_MAPS_API_KEY or "").strip()
    area_short = area_name.replace("エリア", "").split("・")[0].strip()

    for q in unknown_queries:
        cache_key = f"{area_brief.center_lat:.3f},{area_brief.center_lng:.3f}:{q}"
        if cache_key in _EXTERNAL_LOOKUP_CACHE:
            cached = _EXTERNAL_LOOKUP_CACHE[cache_key]
            if cached:
                notes.append(cached)
            continue

        scoped_q = f"{area_short} {q}".strip() if area_short and area_short not in q else q
        resolved: Optional[str] = None
        if gmaps_key:
            resolved = await _query_google_places_text(
                scoped_q, area_brief.center_lat, area_brief.center_lng, gmaps_key
            )
        if not resolved and use_openai_search:
            resolved = await _query_openai_web_search(q, area_name or area_short, openai_api_key)
        # ※海外OpenStreetMap (Nominatim) への毎ターン直列問い合わせは1〜3秒の対話遅延要因になるため、
        # Google Maps キー未設定時は61件地域辞書＋広域辞書（0ms）を優先し、未知施設はv6ルールどおり地図ピン・目印確認に委ねる

        _EXTERNAL_LOOKUP_CACHE[cache_key] = resolved or ""
        if resolved:
            notes.append(resolved)

    return notes


def _haversine_meters(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


async def _reverse_geocode_single_pin(lat: float, lng: float, gmaps_key: str) -> str:
    """緯度経度から交差点名・通り名・建物名・町丁目を逆引きする（キャッシュ付）."""
    r_key = f"revgeo:{lat:.5f},{lng:.5f}"
    if r_key in _EXTERNAL_LOOKUP_CACHE:
        return _EXTERNAL_LOOKUP_CACHE[r_key]

    found_parts: List[str] = []
    if gmaps_key:
        try:
            async with httpx.AsyncClient(timeout=2.5) as client:
                resp = await client.get(
                    "https://maps.googleapis.com/maps/api/geocode/json",
                    params={
                        "latlng": f"{lat:.6f},{lng:.6f}",
                        "language": "ja",
                        "key": gmaps_key,
                    },
                )
            if resp.status_code == 200:
                results = (resp.json() or {}).get("results") or []
                intersections: List[str] = []
                routes_or_pois: List[str] = []
                chome_addr = ""
                for res in results[:6]:
                    types = set(res.get("types") or [])
                    fmt = str(res.get("formatted_address") or "")
                    fmt_clean = re.sub(r"^日本、〒\d{3}-\d{4}\s*", "", fmt).strip()
                    if "intersection" in types and fmt_clean:
                        intersections.append(fmt_clean)
                    for comp in res.get("address_components") or []:
                        c_types = set(comp.get("types") or [])
                        c_name = str(comp.get("long_name") or "").strip()
                        if c_name and ("route" in c_types or "point_of_interest" in c_types or "establishment" in c_types or "premise" in c_types):
                            if not re.match(r"^[\d\-−ー丁目番地号]+$", c_name) and c_name not in routes_or_pois:
                                routes_or_pois.append(c_name)
                    if not chome_addr and fmt_clean and ("sublocality" in types or "premise" in types or "street_address" in types):
                        chome_addr = re.sub(r"(\d+丁目).*$", r"\1付近", fmt_clean)
                        if chome_addr == fmt_clean:
                            chome_addr = re.sub(r"[\d\-−ー]+$", "", fmt_clean).strip() + "付近"
                if intersections:
                    found_parts.append(intersections[0])
                if routes_or_pois:
                    found_parts.extend(routes_or_pois[:2])
                if chome_addr and chome_addr not in found_parts:
                    found_parts.append(chome_addr)
        except Exception:
            pass

    if not found_parts:
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                resp = await client.get(
                    "https://nominatim.openstreetmap.org/reverse",
                    params={"lat": f"{lat:.6f}", "lon": f"{lng:.6f}", "format": "jsonv2", "accept-language": "ja"},
                    headers={"User-Agent": "AreaVoiceInterviewV2/2.0"},
                )
            if resp.status_code == 200:
                nd = resp.json() or {}
                addr = nd.get("address") or {}
                for k in ("amenity", "shop", "road", "neighbourhood", "quarter", "suburb"):
                    v = str(addr.get(k) or "").strip()
                    if v and v not in found_parts:
                        found_parts.append(v)
        except Exception:
            pass

    summary = "・".join(dict.fromkeys(p for p in found_parts if p))[:90]
    _EXTERNAL_LOOKUP_CACHE[r_key] = summary
    return summary


async def resolve_map_pins_context(
    pins: List[MapPinData],
    area_brief: AreaBrief,
    allow_live_http: bool = True,
) -> List[str]:
    """回答者が送信した1〜複数の📍地図ピン座標から交差点・通り・近隣施設名を特定し、AIが言葉で確認できるようにする."""
    if not pins:
        return []
    gmaps_key = (settings.GOOGLE_MAPS_API_KEY or "").strip() if allow_live_http else ""
    pin_lines: List[str] = []

    for idx, pin in enumerate(pins[:8], start=1):
        nearest_name = ""
        nearest_dist = 999999.0
        for pl in area_brief.known_places or []:
            if pl.lat is not None and pl.lng is not None:
                d = _haversine_meters(pin.lat, pin.lng, pl.lat, pl.lng)
                if d < nearest_dist:
                    nearest_dist = d
                    nearest_name = pl.name

        geo_desc = await _reverse_geocode_single_pin(pin.lat, pin.lng, gmaps_key) if allow_live_http else ""
        near_note = (
            f"（地域辞書『{nearest_name}』から約{int(round(nearest_dist))}m）"
            if nearest_name and nearest_dist <= 110
            else ""
        )
        user_lbl = (pin.label or "").strip()
        loc_text = geo_desc or (f"{nearest_name}のすぐ近く" if near_note else f"{area_brief.area_summary[:12]}内")
        pin_lines.append(
            f"・ピン#{idx}（ユーザー入力ラベル: 『{user_lbl or '未入力'}』）→ 地図座標の読み取り結果: 【{loc_text}】{near_note}"
        )

    return [
        "【📍今回回答者が地図上で指し示したピン地点の内部読み取りメモ】:\n"
        + "\n".join(pin_lines)
        + "\n※【厳守ルール】ピンを送っていただいた直後の返答は、必ず冒頭に『ピンの位置を確認しました。ありがとうございます。』と付けてください！"
        "近隣の別施設名（『〇〇や△△の近くですね』等）をAIが推測して出すと場所違いになる恐れがあるため出さず、同じ場所の再確認もせず次の1問へ自然に進めてください。"
    ]
