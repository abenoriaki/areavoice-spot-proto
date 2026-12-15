import React from "react";
import type { CampaignRecord, RespondentProfileInput, SessionView } from "../types";
import { TopTownscapeHero } from "./BirdMascotAvatar";

// お問い合わせ先・プライバシーポリシー（同意画面・完了画面で共通表示）
export const CONTACT_COMPANY_NAME = "株式会社エレフロッグ";
export const CONTACT_COMPANY_URL = "https://www.elefrog.jp/index.html";
export const PRIVACY_POLICY_URL = "https://www.elefrog.jp/hp/privacy.html";
export const CONTACT_EMAIL = "info@elefrog.jp";

export const ContactFooter: React.FC<{ className?: string }> = ({ className }) => (
  <div className={`contact-footer ${className ?? ""}`}>
    <span>
      お問い合わせ：
      <a href={CONTACT_COMPANY_URL} target="_blank" rel="noopener noreferrer">
        {CONTACT_COMPANY_NAME}
      </a>
    </span>
    <span className="contact-footer-sep">｜</span>
    <a href={PRIVACY_POLICY_URL} target="_blank" rel="noopener noreferrer">
      プライバシーポリシー
    </a>
  </div>
);

export const AGE_OPTIONS = [
  { value: "20S", label: "20代" },
  { value: "30S", label: "30代" },
  { value: "40S", label: "40代" },
  { value: "50S", label: "50代" },
  { value: "60S", label: "60代" },
  { value: "70_PLUS", label: "70代以上" },
];

export const GENDER_OPTIONS = [
  { value: "MALE", label: "男" },
  { value: "FEMALE", label: "女" },
  { value: "OTHER", label: "その他" },
];

export const YEARS_OPTIONS = [
  { value: "LT_1", label: "1年未満" },
  { value: "Y1_3", label: "1〜3年" },
  { value: "Y3_10", label: "3〜10年" },
  { value: "GE_10", label: "10年以上" },
];

export const HOUSEHOLD_OPTIONS = [
  { value: "FAMILY_WITH_CHILDREN", label: "家族（子育て世帯）" },
  { value: "COUPLE", label: "夫婦・パートナー（二人暮らし）" },
  { value: "SINGLE", label: "単身（ひとり暮らし）" },
  { value: "MULTIGENERATIONAL", label: "二世帯・親族と同居" },
  { value: "OTHER", label: "その他" },
];

export const HOUSING_OPTIONS = [
  { value: "OWNED_MANSION", label: "持ち家（マンション）" },
  { value: "OWNED_DETACHED", label: "持ち家（戸建て）" },
  { value: "RENTAL_DETACHED", label: "賃貸（戸建て）" },
  { value: "RENTAL_MANSION", label: "賃貸（マンション・アパート）" },
  { value: "COMPANY_HOUSING", label: "社宅・寮" },
  { value: "SENIOR_FACILITY", label: "シニア向け住宅・老人ホーム等の施設" },
  { value: "OTHER", label: "その他" },
];

export const CHILD_STAGE_OPTIONS = [
  { value: "PRESCHOOL", label: "未就学児" },
  { value: "ELEMENTARY", label: "小学生" },
  { value: "JUNIOR_HIGH", label: "中学生" },
  { value: "HIGH_SCHOOL_PLUS", label: "高校生以上" },
];

export const CHILD_COUNT_OPTIONS = [
  { value: 1, label: "1人" },
  { value: 2, label: "2人" },
  { value: 3, label: "3人" },
  { value: 4, label: "4人以上" },
];

export const SUB_STAGE_COUNT_OPTIONS = [
  { value: 1, label: "1人" },
  { value: 2, label: "2人" },
  { value: 3, label: "3人" },
];

export const OCCUPATION_OPTIONS = [
  { value: "OFFICE_WORKER", label: "会社員" },
  { value: "PART_TIME", label: "パート・アルバイト" },
  { value: "STUDENT", label: "学生" },
  { value: "HOMEMAKER", label: "専業主婦" },
  { value: "OTHER", label: "その他" },
];

export const MOBILITY_OPTIONS = [
  { value: "WALK", label: "徒歩" },
  { value: "BICYCLE", label: "自転車" },
  { value: "STROLLER", label: "ベビーカー" },
  { value: "TRAIN", label: "電車" },
  { value: "BUS", label: "バス" },
  { value: "CAR", label: "車" },
];

export const FALLBACK_KAMATA_ELEM_SCHOOLS = [
  "蒲田小学校",
  "南蒲小学校",
  "新宿小学校",
  "相生小学校",
  "道塚小学校",
  "東蒲小学校",
  "出雲小学校",
  "志茂田小学校",
  "私立の小学校",
  "その他",
];

export const FALLBACK_KAMATA_JH_SCHOOLS = [
  "蒲田中学校",
  "御園中学校",
  "私立の中学校",
  "その他",
];

function resizeSchoolSlots(existing: string[] | undefined, count: number): string[] {
  const safeCount = Math.max(0, Math.min(6, count));
  const src = existing || [];
  const out: string[] = [];
  for (let i = 0; i < safeCount; i += 1) {
    out.push(src[i] || "");
  }
  return out;
}

interface TopLandingProps {
  currentCampaign?: CampaignRecord;
  campaigns: CampaignRecord[];
  selectedSlug: string;
  onSelectSlug: (slug: string) => void;
  savedResumeToken: string | null;
  hasSession: boolean;
  busy: boolean;
  errorMsg: string | null;
  forceEmployeeSim: boolean;
  onStartIntro: () => void;
  onResume: () => void;
  /** この端末ですでに回答を完了している（12/8：同じ端末での2回目以降は回答不可） */
  alreadyAnswered?: boolean;
  onToggleSimMode: (enabled: boolean) => void;
  onOpenQa?: () => void;
}

/** 本番ビルド（VITE_HIDE_TEST_TOOLS=1）では「テスト切替」「管理」を出さない */
const HIDE_TEST_TOOLS = import.meta.env.VITE_HIDE_TEST_TOOLS === "1";

export const TopLandingScreen: React.FC<TopLandingProps> = ({
  currentCampaign,

  savedResumeToken,
  hasSession,
  busy,
  errorMsg,
  forceEmployeeSim,
  onStartIntro,
  onResume,
  alreadyAnswered = false,
  onToggleSimMode,
  onOpenQa,
}) => {
  const baseYen = currentCampaign?.interview_policy?.base_reward_yen ?? 500;
  // 受付人数の上限に達したら新しい受付を止める（途中の方の再開と社員テストは除く）
  const campaignClosed = currentCampaign?.accepting_responses === false && !forceEmployeeSim;
  const rawArea = currentCampaign?.area_name || "蒲田・梅屋敷エリア";
  const cleanAreaTitle = rawArea.replace(/エリア$/, "").trim() || rawArea;

  return (
    <div className="viewport-screen">
      <div className="screen-topbar">
        <div className="screen-brand">
          <span>Area Voice</span>
          {forceEmployeeSim && <span className="mono-tag">テスト</span>}
        </div>
        <div className="screen-topbar-right">
          {!HIDE_TEST_TOOLS && !forceEmployeeSim && (
            <button type="button" className="subtle-link-btn" onClick={() => onToggleSimMode(true)}>
              テスト切替
            </button>
          )}
          {!HIDE_TEST_TOOLS && onOpenQa && (
            <button type="button" className="subtle-link-btn" onClick={onOpenQa}>
              管理
            </button>
          )}
        </div>
      </div>

      {errorMsg && <div className="error-banner compact-err">{errorMsg}</div>}

      <div className="top-screen-main">
        <div className="top-title-block">
          <h1 className="top-area-heading">
            <span className="hero-area-main">{cleanAreaTitle}</span>
            <span className="hero-area-sub">スポット評価アンケート</span>
          </h1>
        </div>

        <TopTownscapeHero />

        <p className="top-lead-copy">
          ご近所の場所を地図で選んで
          <br />
          ☀️晴れ・☁️曇り・☔雨で評価すると
          <br />
          <strong>{baseYen.toLocaleString()} 円分のアマゾンギフト券</strong>を
          <br />
          進呈します（たくさん評価すると最大+500円のボーナス）
        </p>
      </div>

      <div className="screen-bottom-cta">
        {savedResumeToken && !hasSession ? (
          <>
            <p className="resume-hint">途中のインタビューがあります</p>
            <button type="button" className="btn btn-primary btn-wide-cta btn-one-line" disabled={busy} onClick={onResume}>
              前回の続きから再開する
            </button>
            {!campaignClosed && (
              <button type="button" className="subtle-link-btn" disabled={busy} onClick={onStartIntro}>
                最初から始める
              </button>
            )}
          </>
        ) : campaignClosed ? (
          <p className="already-answered-note">
            たくさんのご応募ありがとうございます。
            <br />
            予定の人数に達したため、受付を終了しました。
            <br />
            申し訳ございません。
          </p>
        ) : alreadyAnswered && !forceEmployeeSim ? (
          <p className="already-answered-note">
            この端末からは、すでにご回答いただいています。
            <br />
            ご協力ありがとうございました（回答はお一人様1回までです）。
          </p>
        ) : (
          <button type="button" className="btn btn-primary btn-wide-cta" disabled={busy} onClick={onStartIntro}>
            はじめる
          </button>
        )}
      </div>
    </div>
  );
};

interface IntroConsentProps {
  currentCampaign?: CampaignRecord;
  busy: boolean;
  errorMsg: string | null;
  forceEmployeeSim: boolean;
  testerName: string;
  onChangeTesterName: (val: string) => void;
  voiceOutputEnabled: boolean;
  onToggleVoiceOutput: (enabled: boolean) => void;
  onBack: () => void;
  onAgree: () => void;
}

export const IntroConsentScreen: React.FC<IntroConsentProps> = ({
  currentCampaign,
  busy,
  errorMsg,
  forceEmployeeSim,
  testerName,
  onChangeTesterName,
  voiceOutputEnabled,
  onToggleVoiceOutput,
  onBack,
  onAgree,
}) => {
  const pol = currentCampaign?.interview_policy;
  const [termsReadToEnd, setTermsReadToEnd] = React.useState<boolean>(false);
  const [checkedAdult, setCheckedAdult] = React.useState<boolean>(false);
  const [checkedAgree, setCheckedAgree] = React.useState<boolean>(false);
  const canAgree = termsReadToEnd && checkedAdult && checkedAgree;
  const onTermsScroll = (e: React.UIEvent<HTMLDivElement>) => {
    const el = e.currentTarget;
    if (el.scrollTop + el.clientHeight >= el.scrollHeight - 12) setTermsReadToEnd(true);
  };
  const baseYen = pol?.base_reward_yen ?? 500;
  const minTurns = pol?.min_substantive_turns_for_base ?? 15;

  return (
    <div className="viewport-screen">
      <div className="screen-topbar">
        <button type="button" className="subtle-link-btn" onClick={onBack}>
          ← 戻る
        </button>
        <span className="screen-step-title">Area Voice</span>
        <button
          type="button"
          className="subtle-link-btn"
          onClick={() => onToggleVoiceOutput(!voiceOutputEnabled)}
        >
          {voiceOutputEnabled ? "読み上げ:ON" : "読み上げ:OFF"}
        </button>
      </div>

      {errorMsg && <div className="error-banner compact-err">{errorMsg}</div>}

      <div className="intro-scroll-area intro-scroll-left">
        <section className="intro-section">
          <h2 className="intro-heading">はじめに（スポット評価ルール）</h2>
          <p className="intro-paragraph">
            ご近所のお店・公園・通学校・道などを地図やカードで選び、<strong>☀️晴れ（良い・好き）／☁️曇り（まあまあ・微妙・改善点あり）／☔雨（だめ・要改善）</strong>の評価と理由コメントをいただくアンケートです（音声入力・まとめて複数入力もOK！）。
          </p>
        </section>

        <section className="intro-section">
          <h2 className="intro-heading">注意事項・ゴール条件</h2>
          <ul className="intro-bullet-list">
            <li><strong>質問（テーマ）に1つ答えるごとにポイントがたまります。</strong>同じ質問で場所をいくつ挙げても、もらえるポイントは同じです。</li>
            <li><strong>全部の質問に答えると {minTurns} ポイント</strong>になり、謝礼（{baseYen.toLocaleString()}円分）の対象となります。</li>
            <li>さらに、同じ質問で<strong>2か所目以降の場所を評価すると、1か所につき+50円のボーナス</strong>（1つの質問で3か所まで、合計で最大+500円）。ボーナスは全部の質問に答えた方が対象です。</li>
            <li>お名前やご住所の番地は不要です。音声は文字にした後すぐ破棄し、保存しません。</li>
            <li>回答はお一人様1回まで、謝礼もメールアドレス1つにつき1回までです。</li>
          </ul>
          <p className="intro-footnote">
            ※「特に好きなお店」だけでなく、「あまり行かないお店」「便利だけど微妙な場所（☁️曇り）」などの率直な声も大歓迎です！
          </p>
        </section>

        <section className="intro-section">
          <h2 className="intro-heading">ご利用にあたっての同意事項</h2>
          <p className="consent-scroll-hint">
            {termsReadToEnd ? "✓ 最後までお読みいただきありがとうございます" : "↓ 枠の中を最後までスクロールしてお読みください"}
          </p>
          <div className="consent-terms-box" onScroll={onTermsScroll} tabIndex={0} aria-label="ご利用にあたっての同意事項">
            <h3>1. 対象となる方</h3>
            <p>18歳以上の方を対象としています。18歳未満の方はご参加いただけません。</p>
            <h3>2. 音声の取り扱い</h3>
            <p>
              「音声で話す」を押してお話しいただいた音声は、文字に変換するためだけに外部のAIサービス（Google Gemini）へ送信します。当アプリは、文字に変換した後すぐに録音を破棄し、音声を保存しません。保存するのは文字にした回答のみです。
            </p>
            <h3>3. AIによる処理</h3>
            <p>
              インタビューの質問は、AI（Google Gemini）がそれまでの回答をもとに作成します。そのため、回答の文字は次の質問を作るために、質問の文章は読み上げ音声を作るために、それぞれGoogle Geminiへ送信します。
            </p>
            <h3>4. Googleでの取り扱い</h3>
            <p>
              当アプリは有料版のサービスを利用しており、Googleは送られた内容を通常のAIモデルの学習や製品の改善には使用しません。ただし、不正利用の防止や安全確認のため、送受信された内容を一定期間保持し、必要に応じてGoogleの権限のある担当者が確認することがあります。処理や保存は、日本国外で行われる場合があります。
            </p>
            <h3>5. 個人情報について</h3>
            <p>
              お名前、ご住所の番地、電話番号・メールアドレスなどの連絡先、ほかの方が特定できるお話は、回答に含めないようお願いします。謝礼のためにご入力いただく連絡先は、回答とは分けて管理し、謝礼のお渡し以外には使用しません。
            </p>
            <h3>6. 回答の利用</h3>
            <p>
              いただいた回答は、地域の暮らしやすさに関する調査・分析に利用します。また、個人が特定されない形で、地域の魅力や課題を紹介する資料などに引用させていただく場合があります。
            </p>
            <h3>7. お問い合わせ</h3>
            <p>
              回答の取り扱いや削除のご相談は、{CONTACT_COMPANY_NAME}（{CONTACT_EMAIL}）までお問い合わせください。個人情報の取り扱いについては、
              <a href={PRIVACY_POLICY_URL} target="_blank" rel="noopener noreferrer">
                プライバシーポリシー
              </a>
              をご覧ください。
            </p>
            <p className="consent-terms-end">― 以上 ―</p>
          </div>

          <label className={`consent-check-row ${termsReadToEnd ? "" : "is-disabled"}`}>
            <input
              type="checkbox"
              checked={checkedAdult}
              disabled={!termsReadToEnd}
              onChange={(e) => setCheckedAdult(e.target.checked)}
            />
            <span>私は18歳以上です</span>
          </label>
          <label className={`consent-check-row ${termsReadToEnd ? "" : "is-disabled"}`}>
            <input
              type="checkbox"
              checked={checkedAgree}
              disabled={!termsReadToEnd}
              onChange={(e) => setCheckedAgree(e.target.checked)}
            />
            <span>上記の同意事項を読み、内容に同意します</span>
          </label>
        </section>

        {forceEmployeeSim && (
          <div className="sim-inline-box">
            <label htmlFor="sim-tester-input">社員テスター名（任意）</label>
            <input
              id="sim-tester-input"
              className="text-input compact-input"
              placeholder="例：山田・清水 など"
              value={testerName}
              onChange={(e) => onChangeTesterName(e.target.value)}
            />
          </div>
        )}
      </div>

      <ContactFooter />

      <div className="screen-bottom-cta cta-band">
        <button type="button" className="btn btn-primary btn-wide-cta btn-one-line" disabled={busy || !canAgree} onClick={onAgree}>
          {busy ? "準備中..." : canAgree ? "同意して始める" : "同意事項を確認してください"}
        </button>
      </div>
    </div>
  );
};

interface SinglePageProfileProps {
  session: SessionView;
  profileForm: RespondentProfileInput;
  setProfileForm: React.Dispatch<React.SetStateAction<RespondentProfileInput>>;
  otherZoneNote: string;
  setOtherZoneNote: (val: string) => void;
  hasKidsInExtendedHousehold: boolean | null;
  setHasKidsInExtendedHousehold: (val: boolean | null) => void;
  busy: boolean;
  errorMsg: string | null;
  setErrorMsg: (msg: string | null) => void;
  onSubmitProfile: () => void;
  onOpenQa?: () => void;
}

/**
 * 事前設定（1ページ集約・コンパクト構成・初期状態すべて未選択）
 */
export const MultiStepProfileScreen: React.FC<SinglePageProfileProps> = ({
  session,
  profileForm,
  setProfileForm,
  otherZoneNote,
  setOtherZoneNote,
  hasKidsInExtendedHousehold,
  setHasKidsInExtendedHousehold,
  busy,
  errorMsg,
  setErrorMsg,
  onSubmitProfile,
  onOpenQa,
}) => {
  const showKidsSection =
    profileForm.household_type === "FAMILY_WITH_CHILDREN" ||
    ((profileForm.household_type === "MULTIGENERATIONAL" || profileForm.household_type === "OTHER") &&
      hasKidsInExtendedHousehold === true);

  const elemOptions =
    session.elementary_school_options && session.elementary_school_options.length > 0
      ? session.elementary_school_options
      : FALLBACK_KAMATA_ELEM_SCHOOLS;
  const jhOptions =
    session.junior_high_school_options && session.junior_high_school_options.length > 0
      ? session.junior_high_school_options
      : FALLBACK_KAMATA_JH_SCHOOLS;

  const toggleArrayItem = (arr: string[], item: string): string[] =>
    arr.includes(item) ? arr.filter((x) => x !== item) : [...arr, item];

  const syncSchoolCountsForTotalAndStages = (
    totalKids: number,
    stages: string[],
    prevElemCount: number,
    prevJhCount: number,
  ) => {
    const hasElem = stages.includes("ELEMENTARY");
    const hasJh = stages.includes("JUNIOR_HIGH");
    let nextElemCount = hasElem ? Math.max(1, prevElemCount || 1) : 0;
    let nextJhCount = hasJh ? Math.max(1, prevJhCount || 1) : 0;

    if (totalKids === 1) {
      if (hasElem) nextElemCount = 1;
      if (hasJh) nextJhCount = 1;
    } else if (stages.length === 1 && hasElem) {
      nextElemCount = Math.min(4, totalKids);
    } else if (stages.length === 1 && hasJh) {
      nextJhCount = Math.min(4, totalKids);
    } else {
      if (hasElem && nextElemCount > totalKids) nextElemCount = totalKids;
      if (hasJh && nextJhCount > totalKids) nextJhCount = totalKids;
    }
    return { nextElemCount, nextJhCount };
  };

  const totalKidsVal = profileForm.children_count || 1;
  const hasElemSelected = profileForm.child_school_stages.includes("ELEMENTARY");
  const hasJhSelected = profileForm.child_school_stages.includes("JUNIOR_HIGH");
  const hasHsSelected = profileForm.child_school_stages.includes("HIGH_SCHOOL_PLUS");
  const showHsPastLocalGate = hasHsSelected && !hasElemSelected && !hasJhSelected;
  const activeElemCount = hasElemSelected ? Math.max(1, profileForm.elementary_children_count || 1) : 0;
  const activeJhCount = hasJhSelected ? Math.max(1, profileForm.junior_high_children_count || 1) : 0;
  const elemSlots = resizeSchoolSlots(profileForm.elementary_schools, activeElemCount);
  const jhSlots = resizeSchoolSlots(profileForm.junior_high_schools, activeJhCount);

  const handleStartClick = () => {
    setErrorMsg(null);
    const missing: string[] = [];
    if (!profileForm.age_band) missing.push("年代");
    if (!profileForm.gender) missing.push("性別");
    if (!profileForm.household_type) missing.push("世帯構成");
    if (profileForm.has_pets === null) missing.push("ペットの有無");
    if (
      (profileForm.household_type === "MULTIGENERATIONAL" || profileForm.household_type === "OTHER") &&
      hasKidsInExtendedHousehold === null
    ) {
      missing.push("同居のお子さまの有無");
    }
    if (showKidsSection) {
      if (!profileForm.children_count) missing.push("お子さまの人数");
      if (profileForm.child_school_stages.length === 0) missing.push("お子さまの年齢帯");
      if (hasElemSelected && elemSlots.some((s) => !s)) missing.push("通われている小学校");
      if (hasJhSelected && jhSlots.some((s) => !s)) missing.push("通われている中学校");
      if (showHsPastLocalGate && profileForm.attended_local_school_in_past == null) {
        missing.push("周辺の小・中学校への過去の通学経験");
      }
    }
    if (!profileForm.residence_zone) missing.push("お住まいのエリア");
    if (!profileForm.housing_type) missing.push("居住形態");
    if (!profileForm.residence_years_band) missing.push("居住年数");
    if (!profileForm.work_style) missing.push("職業");
    if (profileForm.mobility_modes.length === 0) missing.push("主な移動手段");

    if (missing.length > 0) {
      setErrorMsg(`未選択の項目があります：${missing.join("・")} を選択してください。`);
      window.scrollTo({ top: 0, behavior: "smooth" });
      return;
    }
    onSubmitProfile();
  };

  return (
    <div className="profile-onepage-wrap">
      <div className="screen-topbar" style={{ marginBottom: 8 }}>
        <span className="screen-brand">Area Voice</span>
        <span className="screen-step-title">事前設定</span>
        {onOpenQa ? (
          <button type="button" className="subtle-link-btn" onClick={onOpenQa}>
            管理
          </button>
        ) : (
          <span style={{ width: 32 }} />
        )}
      </div>

      {errorMsg && <div className="error-banner compact-err">{errorMsg}</div>}

      <div className="profile-onepage-fields">
        {/* 年代 ＆ 性別 */}
        <div className="field-block-compact">
          <label className="field-label-compact">年代</label>
          <div className="chip-group-compact">
            {AGE_OPTIONS.map((o) => (
              <button
                key={o.value}
                type="button"
                className={`chip chip-compact ${profileForm.age_band === o.value ? "selected" : ""}`}
                onClick={() => {
                  const isSenior = o.value === "60S" || o.value === "70_PLUS";
                  setProfileForm((prev) => ({
                    ...prev,
                    age_band: o.value,
                    household_type:
                      isSenior && prev.household_type === "FAMILY_WITH_CHILDREN"
                        ? "COUPLE"
                        : prev.household_type,
                    mobility_modes: isSenior
                      ? prev.mobility_modes.filter((m) => m !== "STROLLER")
                      : prev.mobility_modes,
                  }));
                }}
              >
                {o.label}
              </button>
            ))}
          </div>
        </div>

        <div className="field-block-compact">
          <label className="field-label-compact">性別</label>
          <div className="chip-group-compact">
            {GENDER_OPTIONS.map((o) => (
              <button
                key={o.value}
                type="button"
                className={`chip chip-compact ${profileForm.gender === o.value ? "selected" : ""}`}
                onClick={() => setProfileForm((prev) => ({ ...prev, gender: o.value }))}
              >
                {o.label}
              </button>
            ))}
          </div>
        </div>

        {/* 世帯構成 */}
        <div className="field-block-compact">
          <label className="field-label-compact">世帯構成</label>
          <div className="chip-group-compact">
            {HOUSEHOLD_OPTIONS.map((o) => (
              <button
                key={o.value}
                type="button"
                className={`chip chip-compact ${profileForm.household_type === o.value ? "selected" : ""}`}
                onClick={() => {
                  if (o.value !== "MULTIGENERATIONAL" && o.value !== "OTHER") {
                    setHasKidsInExtendedHousehold(null);
                  }
                  setProfileForm((prev) => ({
                    ...prev,
                    household_type: o.value,
                  }));
                }}
              >
                {o.label}
              </button>
            ))}
          </div>

          {(profileForm.household_type === "MULTIGENERATIONAL" ||
            profileForm.household_type === "OTHER") && (
            <div className="inline-sub-question-compact">
              <span>同居のお子さま：</span>
              <button
                type="button"
                className={`chip chip-compact ${hasKidsInExtendedHousehold === false ? "selected" : ""}`}
                onClick={() => setHasKidsInExtendedHousehold(false)}
              >
                なし
              </button>
              <button
                type="button"
                className={`chip chip-compact ${hasKidsInExtendedHousehold === true ? "selected" : ""}`}
                onClick={() => setHasKidsInExtendedHousehold(true)}
              >
                あり
              </button>
            </div>
          )}
        </div>



        {/* ペットの有無 */}
        <div className="field-block-compact">
          <label className="field-label-compact">ペットの有無</label>
          <div className="chip-group-compact">
            <button
              type="button"
              className={`chip chip-compact ${profileForm.has_pets === true ? "selected" : ""}`}
              onClick={() => setProfileForm((prev) => ({ ...prev, has_pets: true }))}
            >
              あり
            </button>
            <button
              type="button"
              className={`chip chip-compact ${profileForm.has_pets === false ? "selected" : ""}`}
              onClick={() => setProfileForm((prev) => ({ ...prev, has_pets: false }))}
            >
              なし
            </button>
          </div>
        </div>

        {/* お子さまの人数・年齢帯・小中学校プルダウン */}
        {showKidsSection && (
          <div className="kids-section-compact">
            <div className="field-block-compact">
              <label className="field-label-compact">お子さまの人数</label>
              <div className="chip-group-compact">
                {CHILD_COUNT_OPTIONS.map((c) => (
                  <button
                    key={c.value}
                    type="button"
                    className={`chip chip-compact ${profileForm.children_count === c.value ? "selected" : ""}`}
                    onClick={() => {
                      const synced = syncSchoolCountsForTotalAndStages(
                        c.value,
                        profileForm.child_school_stages,
                        profileForm.elementary_children_count || 1,
                        profileForm.junior_high_children_count || 0,
                      );
                      setProfileForm((prev) => ({
                        ...prev,
                        children_count: c.value,
                        elementary_children_count: synced.nextElemCount,
                        elementary_schools: resizeSchoolSlots(prev.elementary_schools, synced.nextElemCount),
                        junior_high_children_count: synced.nextJhCount,
                        junior_high_schools: resizeSchoolSlots(prev.junior_high_schools, synced.nextJhCount),
                      }));
                    }}
                  >
                    {c.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="field-block-compact">
              <label className="field-label-compact">お子さまの年齢帯（複数選択可）</label>
              <div className="chip-group-compact">
                {CHILD_STAGE_OPTIONS.map((o) => (
                  <button
                    key={o.value}
                    type="button"
                    className={`chip chip-compact ${profileForm.child_school_stages.includes(o.value) ? "selected" : ""}`}
                    onClick={() => {
                      const nextStages = toggleArrayItem(profileForm.child_school_stages, o.value);
                      const synced = syncSchoolCountsForTotalAndStages(
                        totalKidsVal,
                        nextStages,
                        profileForm.elementary_children_count || 1,
                        profileForm.junior_high_children_count || 0,
                      );
                      setProfileForm((prev) => ({
                        ...prev,
                        child_school_stages: nextStages,
                        elementary_children_count: synced.nextElemCount,
                        elementary_schools: resizeSchoolSlots(prev.elementary_schools, synced.nextElemCount),
                        junior_high_children_count: synced.nextJhCount,
                        junior_high_schools: resizeSchoolSlots(prev.junior_high_schools, synced.nextJhCount),
                      }));
                    }}
                  >
                    {o.label}
                  </button>
                ))}
              </div>
            </div>

            {hasElemSelected && (
              <div className="field-block-compact">
                <div className="school-header-row">
                  <label className="field-label-compact">通われている小学校</label>
                  {totalKidsVal >= 2 && (
                    <div className="mini-count-pills">
                      <span className="mini-count-caption">小学生の人数：</span>
                      {SUB_STAGE_COUNT_OPTIONS.filter((opt) => opt.value <= totalKidsVal).map((opt) => (
                        <button
                          key={opt.value}
                          type="button"
                          className={`mini-count-btn ${activeElemCount === opt.value ? "selected" : ""}`}
                          onClick={() =>
                            setProfileForm((prev) => ({
                              ...prev,
                              elementary_children_count: opt.value,
                              elementary_schools: resizeSchoolSlots(prev.elementary_schools, opt.value),
                            }))
                          }
                        >
                          {opt.label}
                        </button>
                      ))}
                    </div>
                  )}
                </div>
                <div className="school-select-stack">
                  {elemSlots.map((selectedVal, idx) => (
                    <div key={`elem-${idx}`} className="school-select-row">
                      {activeElemCount >= 2 && (
                        <span className="child-index-label">{idx + 1}人目</span>
                      )}
                      <select
                        className="clean-select clean-select-compact"
                        value={selectedVal}
                        onChange={(e) => {
                          const nextArr = [...elemSlots];
                          nextArr[idx] = e.target.value;
                          setProfileForm((prev) => ({
                            ...prev,
                            elementary_children_count: activeElemCount,
                            elementary_schools: nextArr,
                          }));
                        }}
                      >
                        <option value="">小学校を選択してください</option>
                        {elemOptions.map((sch) => (
                          <option key={sch} value={sch}>
                            {sch}
                          </option>
                        ))}
                      </select>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {hasJhSelected && (
              <div className="field-block-compact">
                <div className="school-header-row">
                  <label className="field-label-compact">通われている中学校</label>
                  {totalKidsVal >= 2 && (
                    <div className="mini-count-pills">
                      <span className="mini-count-caption">中学生の人数：</span>
                      {SUB_STAGE_COUNT_OPTIONS.filter((opt) => opt.value <= totalKidsVal).map((opt) => (
                        <button
                          key={opt.value}
                          type="button"
                          className={`mini-count-btn ${activeJhCount === opt.value ? "selected" : ""}`}
                          onClick={() =>
                            setProfileForm((prev) => ({
                              ...prev,
                              junior_high_children_count: opt.value,
                              junior_high_schools: resizeSchoolSlots(prev.junior_high_schools, opt.value),
                            }))
                          }
                        >
                          {opt.label}
                        </button>
                      ))}
                    </div>
                  )}
                </div>
                <div className="school-select-stack">
                  {jhSlots.map((selectedVal, idx) => (
                    <div key={`jh-${idx}`} className="school-select-row">
                      {activeJhCount >= 2 && (
                        <span className="child-index-label">{idx + 1}人目</span>
                      )}
                      <select
                        className="clean-select clean-select-compact"
                        value={selectedVal}
                        onChange={(e) => {
                          const nextArr = [...jhSlots];
                          nextArr[idx] = e.target.value;
                          setProfileForm((prev) => ({
                            ...prev,
                            junior_high_children_count: activeJhCount,
                            junior_high_schools: nextArr,
                          }));
                        }}
                      >
                        <option value="">中学校を選択してください</option>
                        {jhOptions.map((sch) => (
                          <option key={sch} value={sch}>
                            {sch}
                          </option>
                        ))}
                      </select>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {showHsPastLocalGate && (
              <div className="field-block-compact">
                <label className="field-label-compact">
                  お子さまは以前、蒲田周辺の小・中学校に通われていましたか？
                </label>
                <div className="chip-group-compact">
                  <button
                    type="button"
                    className={`chip chip-compact ${profileForm.attended_local_school_in_past === true ? "selected" : ""}`}
                    onClick={() =>
                      setProfileForm((prev) => ({
                        ...prev,
                        attended_local_school_in_past: true,
                      }))
                    }
                  >
                    はい（周辺の学校に通っていた）
                  </button>
                  <button
                    type="button"
                    className={`chip chip-compact ${profileForm.attended_local_school_in_past === false ? "selected" : ""}`}
                    onClick={() =>
                      setProfileForm((prev) => ({
                        ...prev,
                        attended_local_school_in_past: false,
                        past_local_schools: [],
                      }))
                    }
                  >
                    いいえ
                  </button>
                </div>

                {profileForm.attended_local_school_in_past === true && (
                  <div style={{ marginTop: 6 }}>
                    <select
                      className="clean-select clean-select-compact"
                      value={(profileForm.past_local_schools && profileForm.past_local_schools[0]) || ""}
                      onChange={(e) => {
                        const val = e.target.value;
                        setProfileForm((prev) => ({
                          ...prev,
                          past_local_schools: val ? [val] : [],
                        }));
                      }}
                    >
                      <option value="">差し支えなければ卒業校を選択（任意）</option>
                      {[...elemOptions.filter((s) => s !== "その他"), ...jhOptions].map((sch) => (
                        <option key={`past-${sch}`} value={sch}>
                          {sch}
                        </option>
                      ))}
                    </select>
                  </div>
                )}
              </div>
            )}
          </div>
        )}

        {/* お住まいのエリア */}
        <div className="field-block-compact">
          <label className="field-label-compact">お住まいのエリア</label>
          <div className="chip-group-compact">
            {session.area_zones.map((z) => (
              <button
                key={z}
                type="button"
                className={`chip chip-compact ${profileForm.residence_zone === z ? "selected" : ""}`}
                onClick={() => setProfileForm((prev) => ({ ...prev, residence_zone: z }))}
              >
                {z}
              </button>
            ))}
          </div>
          {profileForm.residence_zone === "その他" && (
            <input
              className="text-input compact-input"
              style={{ marginTop: 4 }}
              placeholder="最寄り駅やエリア名（任意）"
              value={otherZoneNote}
              onChange={(e) => setOtherZoneNote(e.target.value)}
            />
          )}
        </div>

        {/* 居住形態 */}
        <div className="field-block-compact">
          <label className="field-label-compact">居住形態</label>
          <div className="chip-group-compact">
            {HOUSING_OPTIONS.map((o) => (
              <button
                key={o.value}
                type="button"
                className={`chip chip-compact ${profileForm.housing_type === o.value ? "selected" : ""}`}
                onClick={() => setProfileForm((prev) => ({ ...prev, housing_type: o.value }))}
              >
                {o.label}
              </button>
            ))}
          </div>
        </div>

        {/* 居住年数 */}
        <div className="field-block-compact">
          <label className="field-label-compact">居住年数</label>
          <div className="chip-group-compact">
            {YEARS_OPTIONS.map((o) => (
              <button
                key={o.value}
                type="button"
                className={`chip chip-compact ${profileForm.residence_years_band === o.value ? "selected" : ""}`}
                onClick={() => setProfileForm((prev) => ({ ...prev, residence_years_band: o.value }))}
              >
                {o.label}
              </button>
            ))}
          </div>
        </div>

        {/* 職業 */}
        <div className="field-block-compact">
          <label className="field-label-compact">職業</label>
          <div className="chip-group-compact">
            {OCCUPATION_OPTIONS.map((o) => (
              <button
                key={o.value}
                type="button"
                className={`chip chip-compact ${profileForm.work_style === o.value ? "selected" : ""}`}
                onClick={() => setProfileForm((prev) => ({ ...prev, work_style: o.value }))}
              >
                {o.label}
              </button>
            ))}
          </div>
        </div>

        {/* 主な移動手段（複数可） */}
        <div className="field-block-compact">
          <label className="field-label-compact">主な移動手段（複数可）</label>
          <div className="chip-group-compact">
            {MOBILITY_OPTIONS.map((o) => (
              <button
                key={o.value}
                type="button"
                className={`chip chip-compact ${profileForm.mobility_modes.includes(o.value) ? "selected" : ""}`}
                onClick={() =>
                  setProfileForm((prev) => ({
                    ...prev,
                    mobility_modes: toggleArrayItem(prev.mobility_modes, o.value),
                  }))
                }
              >
                {o.label}
              </button>
            ))}
          </div>
        </div>
      </div>

      <div className="profile-onepage-cta">
        <button
          type="button"
          className="btn btn-primary btn-wide-cta"
          disabled={busy}
          onClick={handleStartClick}
        >
          {busy ? "開始しています..." : "スポット評価を始める"}
        </button>
      </div>
    </div>
  );
};
