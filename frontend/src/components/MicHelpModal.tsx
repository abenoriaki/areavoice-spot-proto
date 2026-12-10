import React from "react";

/** マイクが使えないときの理由 */
export type MicProblem = "DENIED" | "NOT_FOUND" | "IN_USE" | "UNSUPPORTED" | "UNKNOWN";

/** getUserMedia などのエラーから、マイクが使えない理由を判定する */
export function classifyMicError(err: unknown): MicProblem {
  const name = err && typeof err === "object" && "name" in err ? String((err as { name: unknown }).name) : "";
  const msg = err instanceof Error ? err.message : "";
  if (msg === "MEDIA_RECORDER_UNSUPPORTED") return "UNSUPPORTED";
  if (name === "NotAllowedError" || name === "PermissionDeniedError" || name === "SecurityError") return "DENIED";
  if (name === "NotFoundError" || name === "DevicesNotFoundError" || name === "OverconstrainedError") return "NOT_FOUND";
  if (name === "NotReadableError" || name === "TrackStartError" || name === "AbortError") return "IN_USE";
  return "UNKNOWN";
}

type DeviceKind =
  | "IOS_SAFARI"
  | "IOS_CHROME"
  | "IOS_OTHER_BROWSER"
  | "IN_APP"
  | "ANDROID_CHROME"
  | "ANDROID_OTHER"
  | "PC";

function detectDevice(): { kind: DeviceKind; browserName: string } {
  const ua = typeof navigator !== "undefined" ? navigator.userAgent : "";
  const isIOS =
    /iPhone|iPad|iPod/.test(ua) ||
    (/Macintosh/.test(ua) && typeof navigator !== "undefined" && navigator.maxTouchPoints > 1);
  const isAndroid = /Android/.test(ua);
  if (/Line\/|Instagram|FBAN|FBAV|Twitter|YJApp|KAKAOTALK|micromessenger/i.test(ua)) {
    return { kind: "IN_APP", browserName: "アプリ内のブラウザ" };
  }
  if (isIOS) {
    if (/CriOS/.test(ua)) return { kind: "IOS_CHROME", browserName: "Chrome" };
    if (/FxiOS/.test(ua)) return { kind: "IOS_OTHER_BROWSER", browserName: "Firefox" };
    if (/EdgiOS/.test(ua)) return { kind: "IOS_OTHER_BROWSER", browserName: "Edge" };
    if (/GSA\//.test(ua)) return { kind: "IOS_OTHER_BROWSER", browserName: "Google" };
    return { kind: "IOS_SAFARI", browserName: "Safari" };
  }
  if (isAndroid) {
    if (/SamsungBrowser/.test(ua)) return { kind: "ANDROID_OTHER", browserName: "Samsung Internet" };
    if (/EdgA/.test(ua)) return { kind: "ANDROID_OTHER", browserName: "Edge" };
    if (/Firefox/.test(ua)) return { kind: "ANDROID_OTHER", browserName: "Firefox" };
    if (/Chrome\//.test(ua)) return { kind: "ANDROID_CHROME", browserName: "Chrome" };
    return { kind: "ANDROID_OTHER", browserName: "お使いのブラウザ" };
  }
  return { kind: "PC", browserName: "お使いのブラウザ" };
}

function stepsForDenied(kind: DeviceKind, browserName: string): string[] {
  switch (kind) {
    case "IOS_SAFARI":
      return [
        "アドレス欄の左にある「ぁあ」（またはページ設定）のアイコンをタップします。",
        "「Webサイトの設定」→「マイク」→「許可」を選びます。",
        "それでも使えない場合は、iPhoneの「設定」→「アプリ」→「Safari」→「マイク」を「確認」または「許可」にします（iOS 17以前は「設定」→「Safari」→「マイク」）。",
        "このページに戻って再読み込みし、「音声で話す」を押して「許可」をタップします。",
      ];
    case "IOS_CHROME":
      return [
        "iPhoneの「設定」を開き、「アプリ」→「Chrome」を選びます（iOS 17以前は「設定」を下にスクロールして「Chrome」）。",
        "「マイク」をオンにします。",
        "Chromeに戻ってこのページを再読み込みし、「音声で話す」を押して「許可」をタップします。",
      ];
    case "IOS_OTHER_BROWSER":
      return [
        `iPhoneの「設定」を開き、「アプリ」→「${browserName}」を選びます（iOS 17以前は「設定」を下にスクロールして「${browserName}」）。`,
        "「マイク」をオンにします。",
        `${browserName}に戻ってこのページを再読み込みし、「音声で話す」を押して「許可」をタップします。`,
        "うまくいかない場合は、このページのアドレスをSafariで開いてください。",
      ];
    case "IN_APP":
      return [
        "LINEやInstagramなどのアプリの中で開いていると、マイクが使えないことがあります。",
        "画面の右上（または右下）のメニューから「ブラウザで開く」「Safariで開く」「Chromeで開く」を選びます。",
        "開いたブラウザで「音声で話す」を押し、「許可」をタップします。",
      ];
    case "ANDROID_CHROME":
      return [
        "アドレス欄の左にあるアイコン（調整マークまたは鍵マーク）をタップします。",
        "「権限」または「サイトの設定」→「マイク」→「許可」を選びます。",
        "それでも使えない場合は、スマホの「設定」→「アプリ」→「Chrome」→「権限」→「マイク」→「アプリの使用中のみ許可」にします。",
        "このページを再読み込みし、「音声で話す」を押して「許可」をタップします。",
      ];
    case "ANDROID_OTHER":
      return [
        "アドレス欄の左にあるアイコン（またはメニュー）から、このページの「サイトの設定」→「マイク」→「許可」を選びます。",
        `それでも使えない場合は、スマホの「設定」→「アプリ」→「${browserName}」→「権限」→「マイク」→「アプリの使用中のみ許可」にします。`,
        "このページを再読み込みし、「音声で話す」を押して「許可」をタップします。",
      ];
    default:
      return [
        "アドレスバーの左にあるアイコン（鍵マークなど）をクリックします。",
        "「マイク」を「許可」にします。",
        "パソコンのマイクがつながっているか確認し、このページを再読み込みします。",
      ];
  }
}

const TITLES: Record<MicProblem, string> = {
  DENIED: "マイクの使用が許可されていません",
  NOT_FOUND: "マイクが見つかりません",
  IN_USE: "マイクがほかで使われています",
  UNSUPPORTED: "このブラウザは録音に対応していません",
  UNKNOWN: "マイクが使えませんでした",
};

export const MicHelpModal: React.FC<{ problem: MicProblem; onClose: () => void }> = ({ problem, onClose }) => {
  const { kind, browserName } = detectDevice();
  let steps: string[];
  if (problem === "NOT_FOUND") {
    steps = [
      "イヤホンやマイクをつないでいる場合は、いったん外して付け直します。",
      "このページを再読み込みし、もう一度「音声で話す」を押します。",
    ];
  } else if (problem === "IN_USE") {
    steps = [
      "通話中のアプリや、録音・ビデオ通話をしているほかのアプリ・タブを閉じます。",
      "このページを再読み込みし、もう一度「音声で話す」を押します。",
    ];
  } else if (problem === "UNSUPPORTED") {
    steps =
      kind === "IN_APP"
        ? stepsForDenied("IN_APP", browserName)
        : ["iPhoneはSafari、AndroidはChromeでこのページを開くと、音声でお答えいただけます。"];
  } else {
    steps = stepsForDenied(kind, browserName);
  }
  return (
    <div className="mic-help-overlay" role="dialog" aria-modal="true" aria-labelledby="mic-help-title">
      <div className="mic-help-card">
        <h3 id="mic-help-title" className="mic-help-title">
          🎤 {TITLES[problem]}
        </h3>
        <p className="mic-help-lead">
          音声でお答えいただくには、次の手順でマイクをオンにしてください
          {kind !== "PC" && kind !== "IN_APP" ? `（${browserName}）` : ""}。
        </p>
        <ol className="mic-help-steps">
          {steps.map((s) => (
            <li key={s}>{s}</li>
          ))}
        </ol>
        <p className="mic-help-note">文字で入力してお答えいただくこともできます。</p>
        <div className="mic-help-actions">
          <button type="button" className="btn btn-outline" onClick={onClose}>
            文字で回答する
          </button>
          <button type="button" className="btn btn-primary" onClick={() => window.location.reload()}>
            設定したので再読み込み
          </button>
        </div>
      </div>
    </div>
  );
};

/** ブラウザが対応していれば、マイクが「拒否」に設定済みかを先に調べる（対応していなければ null） */
export async function checkMicPermissionDenied(): Promise<boolean | null> {
  try {
    const perms = (navigator as Navigator & { permissions?: Permissions }).permissions;
    if (!perms || typeof perms.query !== "function") return null;
    const st = await perms.query({ name: "microphone" as PermissionName });
    return st.state === "denied";
  } catch {
    return null;
  }
}
