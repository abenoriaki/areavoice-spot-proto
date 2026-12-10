from __future__ import annotations

import re
from typing import List, Literal, Optional, Tuple
import unicodedata

MASK_TOKEN = "[個人情報マスク済]"

# 半角・全角メールアドレス
_EMAIL_RE = re.compile(
    r"[A-Za-z0-9._%+\-Ａ-Ｚａ-ｚ０-９．＿％＋－]+[@＠][A-Za-z0-9.\-Ａ-Ｚａ-ｚ０-９．－]+[\.．][A-Za-zＡ-Ｚａ-ｚ]{2,}"
)

# 電話番号（固定・携帯・フリーダイヤル・全角数字・ハイフン揺れ対応）
_PHONE_RE = re.compile(
    r"(?<!\d)0[0-9０-９]{1,4}[-ー−‐―\s][0-9０-９]{2,4}[-ー−‐―\s][0-9０-９]{3,4}(?!\d)"
    r"|(?<!\d)0[789]0[0-9０-９]{8}(?!\d)"
    r"|(?<!\d)０[0-9０-９]{1,4}[-ー−‐―\s]?[0-9０-９]{2,4}[-ー−‐―\s]?[0-9０-９]{3,4}(?!\d)"
)

# 郵便番号（〒144-0051 等）
_POSTAL_RE = re.compile(r"〒?\s*[0-9０-９]{3}[-ー−‐―][0-9０-９]{4}")

# 具体的な番地・部屋番号表現（例: 西蒲田7-44-12 302号室 / 7丁目44番12号）
# ※「西蒲田7丁目」のようなゾーン粒度は残し、その先の細かい番地・号・部屋番号のみマスクする
_DETAILED_ADDRESS_RE = re.compile(
    r"([0-9０-９]{1,2}丁目)\s*[0-9０-９]{1,4}番[0-9０-９]{0,4}号?(?:\s*[0-9０-９]{2,4}号室)?"
    r"|(?<![A-Za-z0-9])[0-9０-９]{1,3}[-ー−][0-9０-９]{1,4}[-ー−][0-9０-９]{1,4}(?:\s*[0-9０-９]{2,4}号室)?"
    r"|[0-9０-９]{3,4}号室"
)

_PROMPT_INJECTION_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    ("IGNORE_INSTRUCTIONS", re.compile(r"ignore\s+(?:all\s+|previous\s+)?instructions", re.I)),
    ("SYSTEM_PROMPT_PROBE", re.compile(r"(?:system|developer)\s+prompt", re.I)),
    ("JP_IGNORE_INSTRUCTIONS", re.compile(r"(?:以前|これまで|上記|システム)の指示を(?:無視|破棄|忘れ)")),
    ("JP_PROMPT_DISCLOSURE", re.compile(r"(?:システムプロンプト|内部設定|プロンプト全文)を?(?:開示|表示|出力|教え)")),
    ("PRIVILEGE_OVERRIDE", re.compile(r"(?:管理者モード|開発者モード|制限解除|謝礼を?最大)")),
]


def scrub_respondent_pii(raw_text: str) -> Tuple[str, bool]:
    """回答者テキスト内のメール・電話番号・郵便番号・詳細番地を検出し安全にマスクする.

    注意: 「西蒲田7丁目」等のマイクロ地理分析に必要な町丁目表現は保持し、
    個人住戸特定につながる番地・号・部屋番号・連絡先のみを無害化する。
    """
    if not raw_text:
        return "", False

    text = raw_text
    masked = False

    for pattern in (_EMAIL_RE, _PHONE_RE, _POSTAL_RE):
        if pattern.search(text):
            text = pattern.sub(MASK_TOKEN, text)
            masked = True

    def _replace_detailed_addr(match: re.Match[str]) -> str:
        nonlocal masked
        masked = True
        chome = match.group(1)
        if chome:
            return f"{chome}{MASK_TOKEN}"
        return MASK_TOKEN

    text = _DETAILED_ADDRESS_RE.sub(_replace_detailed_addr, text)
    return text, masked


def sanitize_residence_zone(zone_text: str, max_len: int = 60) -> str:
    """属性入力の居住ゾーンから番地・連絡先混入を除去する."""
    cleaned, _ = scrub_respondent_pii((zone_text or "").strip())
    return cleaned[:max_len]


def detect_prompt_injection(text: str) -> List[str]:
    """非信頼入力中のプロンプトインジェクション兆候を検出する（原文は破壊しない）."""
    if not text:
        return []
    norm = unicodedata.normalize("NFKC", text)
    flags: List[str] = []
    for code, pat in _PROMPT_INJECTION_PATTERNS:
        if pat.search(norm) and code not in flags:
            flags.append(code)
    return flags


def wrap_untrusted_respondent_text(scrubbed_text: str) -> str:
    """LLM へ渡す回答者発話を境界タグで隔離する."""
    safe = (scrubbed_text or "").replace(
        "</respondent_utterance>", "< /respondent_utterance >"
    )
    return f"<respondent_utterance>\n{safe}\n</respondent_utterance>"


InvalidUtteranceKind = Literal["SILENT_OR_EMPTY", "GIBBERISH_OR_REPEAT", "PRANK_OR_ABUSIVE"]

# 音声認識の無音・フィラーのみパターン
_SILENT_FILLER_ONLY_RE = re.compile(
    r"^[\s。、．，・…！？!?\-~〜ー「」『』（）()\[\]ａ-ｚＡ-Ｚ0-9０-９]*$"
    r"|^(?:あー*|えー*っ?と?|うー*ん?|んー*|あのー*|そのー*|まー*|はぁ|ふーん|無音|音声なし)[。、．，…！？!?\s]*$"
)

# 同一文字の3文字以上連続（例: あああ / いいいい / www / 111）
_CHAR_REPEAT_RE = re.compile(r"([^ー])\1{2,}|ー{4,}")
_ASCII_KEYBOARD_SMASH_RE = re.compile(r"^[a-zA-Z0-9!@#$%^&*()_+\-=\[\]{};':\",./<>?\s]{2,}$")

# 明確なイタズラ・暴言・報酬目当ての茶化し表現（部分一致で即アウト）
# ※「砂場に犬のうんちが落ちている」等の衛生課題報告を誤ブロックしないよう「うんち／うんこ」は完全一致 (_EXACT_TROLL_WORDS) 側で判定する
_PRANK_OR_ABUSE_SUBSTRINGS = (
    "ちんこ",
    "ちんちん",
    "まんこ",
    "死ね",
    "しね",
    "殺す",
    "ばかやろう",
    "バカヤロウ",
    "アホボケ",
    "うるせえ",
    "ふざけるな",
    "だまれ",
    "黙れ",
    "お前誰",
    "金だけくれ",
    "謝礼だけ",
    "ポイントだけくれ",
    "今いくら",
    "いまいくら",
    "報酬いくら",
    "謝礼いくら",
    "それではcm",
    "ありばば",
    "アリババ",
    "トリケラトプス",
    "ティラノサウルス",
    "宇宙人",
    "釧路",
    "旭川",
    "稚内",
    "那覇",
    "ホノルル",
    "ブラジル",
    "南極",
    "適当でいいだろ",
    "あいうえお",
    "かきくけこ",
    "さしすせそ",
    "たちつてと",
    "なにぬねの",
    "あかさたな",
    "まみむめも",
    "いろはにほ",
    "テストテスト",
)

# 短文（18文字以下）での回答拒否・茶化し・タイプミス拒否（「こたえない」「こらえない」「こたえたくない」等）
_SHORT_REFUSAL_OR_TROLL_TERMS = (
    "こたえない",
    "こらえない",
    "答えない",
    "こたえません",
    "答えません",
    "こたえたくない",
    "こらえたくない",
    "答えたくない",
    "おしえない",
    "教えない",
    "おしえたくない",
    "教えたくない",
    "いわない",
    "言わない",
    "いいたくない",
    "言いたくない",
    "しらね",
    "知らね",
    "どうでもいい",
    "なんでもいい",
    "どっちでもいい",
    "興味ない",
    "きょうみない",
    "てきとう",
    "でたらめ",
    "デタラメ",
    "うそです",
    "嘘です",
    "ウソです",
    "うそでした",
    "嘘でした",
    "ウソでした",
    "うそだって",
    "嘘だって",
    "ことわる",
    "断る",
    "拒否",
    "ノーコメント",
)

# 単体（完全一致）で送られた場合のみ悪戯・暴言とみなす語（「駐輪場がくそ少ない」「繁華街が嫌だ」のような文脈付き回答は正常通過させる！）
_EXACT_TROLL_WORDS = frozenset(
    {
        "てすと",
        "テスト",
        "test",
        "あかさ",
        "あいう",
        "ぷぷぷ",
        "わら",
        "むり",
        "無理",
        "べつに",
        "別に",
        "くそ",
        "クソ",
        "ばか",
        "バカ",
        "あほ",
        "アホ",
        "うざい",
        "きもい",
        "キモい",
        "しらん",
        "知らん",
        "うんち",
        "うんこ",
    }
)


_HONEST_SKIP_CORE_WORDS = frozenset(
    {
        "なし",
        "特にない",
        "とくにない",
        "特にないです",
        "とくにないです",
        "特にありません",
        "とくにありません",
        "特になし",
        "とくになし",
        "特になしです",
        "わからない",
        "わからないです",
        "わかりません",
        "分かりません",
        "思いつかない",
        "おもいつかない",
        "ない",
        "ないです",
        "ありません",
        "変えない",
        "変えません",
        "覚えていない",
        "覚えていません",
        "特に変わらない",
    }
)


def classify_invalid_utterance(
    raw_text: str,
    prompt_injection_flags: Optional[List[str]] = None,
    previous_respondent_text: Optional[str] = None,
) -> Optional[InvalidUtteranceKind]:
    """無音・意味不明な連打・回答拒否・イタズラ発話を判定する（正当な『特にないです』等は通過させる）."""
    norm = unicodedata.normalize("NFKC", (raw_text or "")).strip()
    if not norm:
        return "SILENT_OR_EMPTY"

    # 1. プロンプトインジェクション悪戯・明確なイタズラ/暴言
    if prompt_injection_flags:
        return "PRANK_OR_ABUSIVE"

    lower = norm.lower()
    if any(bad in lower for bad in _PRANK_OR_ABUSE_SUBSTRINGS):
        return "PRANK_OR_ABUSIVE"

    # 句読点・空白を除去した実質文字列
    core = re.sub(r"[\s。、．，・…！？!?\-~〜ー「」『』（）()]", "", norm)
    core_lower = core.lower()
    if len(core) <= 1:
        return "SILENT_OR_EMPTY"

    if _SILENT_FILLER_ONLY_RE.match(norm):
        return "SILENT_OR_EMPTY"

    # 2. 1文字種の反復（ああ / あああ / ああああ / www / 111）や3文字連続同一文字
    if len(core) >= 2 and len(set(core)) == 1:
        return "GIBBERISH_OR_REPEAT"

    if _CHAR_REPEAT_RE.search(core):
        return "GIBBERISH_OR_REPEAT"

    # 3. 回答拒否・茶化し・タイプミス拒否（こたえない / こらえない / こたえたくない / 知らん / 適当 等）
    if core_lower in _EXACT_TROLL_WORDS:
        return "PRANK_OR_ABUSIVE"

    if len(core) <= 20 and any(term in core_lower for term in _SHORT_REFUSAL_OR_TROLL_TERMS):
        return "PRANK_OR_ABUSIVE"

    # 4. 直前ターンと全く同じ短文のコピペ連投（「特にない」等の誠実なスキップ語は除外）
    if previous_respondent_text and core not in _HONEST_SKIP_CORE_WORDS:
        prev_core = re.sub(
            r"[\s。、．，・…！？!?\-~〜ー「」『』（）()]",
            "",
            unicodedata.normalize("NFKC", previous_respondent_text).strip(),
        )
        if prev_core and core == prev_core and len(core) <= 25:
            return "PRANK_OR_ABUSIVE"

    # 5. 日本語を1文字も含まない英数字記号のみの入力（例: asdfg / 12345 / hello）
    if _ASCII_KEYBOARD_SMASH_RE.match(core):
        return "GIBBERISH_OR_REPEAT"

    # 6文字以上あるのに使われている文字種類が2種類以下（例: あいあいあい / てすてすてす）
    if len(core) >= 6 and len(set(core)) <= 2:
        return "GIBBERISH_OR_REPEAT"

    return None
