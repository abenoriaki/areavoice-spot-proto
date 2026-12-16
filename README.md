# Area Voice スポット評価アンケート（地図特定 × ☀️☁️☔評価 × 1pt AI追い質問）

現行の会話型（`areavoice-interview-v2`）と完全分離して稼働する、**地図スポット評価＋AI深掘り＋Googleスプレッドシート自動保存**の本実装アプリケーションです。

## 主な特徴
- **共通UI・トンマナ**: トップ・同意・属性選択（初期状態すべて未選択＋高校生以上の地元通学経験ゲート）・謝礼申請画面は `areavoice-interview-v2` と統一。
- **1ポイント換算ゴール設計（目安15〜20評価／15pt以上で達成）**:
  - スポット評価カード（☀️晴れ / ☁️曇り / ☔雨 ＋ 理由コメント）＝ **+1pt**
  - 通学校・街の雰囲気等の項目評価カード ＝ **+1pt**
  - 保存直後にAI（Gemini 3.5 Flash）が生成する **ピンポイント追い質問への回答** ＝ **+1pt**
- **地域辞書61件＋寄り地図（Zoom 16）**:
  - 複数店舗まとめて音声／テキスト入力対応。辞書一致は自動赤ピン、チェーン店は候補選択、辞書外は `🚩場所未指定` フラグ＋地図タップ指定。
- **スプレッドシート＆謝礼保管庫連携**:
  - Calibration Studio 標準28列＋`スポット評価`・`ポイント種別`（計30列）を完了時＆10分Cronで自動送信（`SHEETS_TARGET_TAB` で別タブ出力も可）。

## 地域辞書：環境調査の施設表（蒲田1丁目）

`backend/app/data/kamata1_facility_survey.json` に、環境調査の施設表『AREAVOICE（エレフロッグ）蒲田1丁目』の
99施設（官公署・医療・買い物・グルメ・公園・教育・文化・金融など）を、住所から国土地理院の住所検索で求めた緯度経度つきで収録。
内蔵の61件と自動で合わせて使う（同じ施設は施設表を優先）。電話番号は収録しない。

## さくら環境調査システム（CHOSA-APP）との連携（地域辞書）

Ver.1（Areavoice-anti）と同じ「さくらブリッジ」（`sakura_bridge/areavoice_bridge.php`）から、
環境調査で採用した周辺施設を読み取り、アプリ内蔵の地域辞書（61件）に足して使います。
データベースには書き込まず、メモリ上に30分キャッシュします（さくらに繋がらないときは内蔵辞書だけで動きます）。

Vercel の環境変数（値はコードに書かないこと）:

| 変数 | 内容 |
|---|---|
| `SAKURA_BRIDGE_SOURCE_URL` | `https://<さくらのドメイン>/…/areavoice_bridge.php?action=export&project_id=<調査案件ID>` |
| `SAKURA_BRIDGE_TOKEN` | ブリッジの `BRIDGE_SECRET_TOKEN` と同じ値（`X-Bridge-Token` ヘッダーで送信） |
| `SAKURA_BRIDGE_BASIC_USER` / `SAKURA_BRIDGE_BASIC_PASS` | ベーシック認証がある場合のみ |
| `SAKURA_DICTIONARY_TTL_SEC` | 取り直す間隔（秒、任意。既定1800） |

確認: `GET /api/v2/qa/dictionary/{campaign_id}/sakura`（`X-QA-Admin-Token` 必須、`?refresh=true` で即時取得）

辞書にない支店（例：チェーン名は辞書にあるが「マルエツ梅屋敷店」は無い）は、
`GOOGLE_MAPS_API_KEY` が設定されていれば Google Places でも探し、辞書の候補と合わせて表示します。
