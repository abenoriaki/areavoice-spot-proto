/**
 * 音声入力用の録音ユーティリティ（メイン画面・地図画面で共通）。
 *
 * 方針（iPhone Safari での「2回目以降が無音／聞き取れない」対策）:
 * - Web Audio（AudioContext / ScriptProcessor）での加工はしない。端末標準の MediaRecorder でそのまま録音する。
 * - 録音のたびにマイクを新しく取得し、録音が終わったら必ずマイクを解放する（使い回さない）。
 * - iPhone では過去に実績のある audio/mp4 を優先し、それ以外は audio/webm(opus) を優先する。
 */

export interface RecordingResult {
  blob: Blob;
  seconds: number;
  mime: string;
  /** 録音の最大音量（0〜1）。解析できなかった場合は null */
  peak: number | null;
}

/**
 * Safari 16.4+ の Audio Session API。録音中は「再生＋録音」モードに固定し、
 * 読み上げ音声の再生後にマイクが無音になる iPhone の問題を避ける。
 */
export function setAudioSessionType(type: "play-and-record" | "playback" | "auto"): void {
  try {
    const nav = navigator as unknown as { audioSession?: { type: string } };
    if (nav.audioSession) nav.audioSession.type = type;
  } catch {
    // Ignore（未対応ブラウザ）
  }
}

/** 録音データをデコードして最大音量を測る（マイク経路には触れない OfflineAudioContext を使用）. */
async function measurePeak(blob: Blob): Promise<number | null> {
  try {
    const Ctor =
      window.OfflineAudioContext ||
      (window as unknown as { webkitOfflineAudioContext?: typeof OfflineAudioContext }).webkitOfflineAudioContext;
    if (!Ctor) return null;
    const ctx = new Ctor(1, 1, 44100);
    const buf = await blob.arrayBuffer();
    const audio = await new Promise<AudioBuffer>((resolve, reject) => {
      const p = ctx.decodeAudioData(buf, resolve, reject);
      if (p && typeof (p as Promise<AudioBuffer>).then === "function") {
        (p as Promise<AudioBuffer>).then(resolve, reject);
      }
    });
    let peak = 0;
    for (let ch = 0; ch < audio.numberOfChannels; ch += 1) {
      const data = audio.getChannelData(ch);
      for (let i = 0; i < data.length; i += 1) {
        const v = data[i] < 0 ? -data[i] : data[i];
        if (v > peak) peak = v;
      }
    }
    return peak;
  } catch {
    return null;
  }
}

export function isIOSLikeDevice(): boolean {
  if (typeof navigator === "undefined") return false;
  return (
    /iPad|iPhone|iPod/.test(navigator.userAgent) ||
    (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1)
  );
}

function pickRecorderMime(): string {
  if (typeof MediaRecorder === "undefined" || typeof MediaRecorder.isTypeSupported !== "function") return "";
  const candidates = isIOSLikeDevice()
    ? ["audio/mp4", "audio/aac", "audio/webm;codecs=opus", "audio/webm"]
    : ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"];
  for (const m of candidates) {
    try {
      if (MediaRecorder.isTypeSupported(m)) return m;
    } catch {
      // Ignore
    }
  }
  return "";
}

export class VoiceRecorder {
  private stream: MediaStream | null = null;
  private recorder: MediaRecorder | null = null;
  private chunks: Blob[] = [];
  private startedAt = 0;
  private mime = "";

  get isActive(): boolean {
    return this.recorder !== null && this.recorder.state !== "inactive";
  }

  async start(): Promise<void> {
    this.dispose();
    if (typeof MediaRecorder === "undefined") {
      throw new Error("MEDIA_RECORDER_UNSUPPORTED");
    }
    setAudioSessionType("play-and-record");
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    this.stream = stream;
    try {
      const mime = pickRecorderMime();
      // 話し声には 48kbps で十分。長い回答でもファイルが小さくなり、送信・文字起こしが速く安定する
      const opts: MediaRecorderOptions = { audioBitsPerSecond: 48000 };
      if (mime) opts.mimeType = mime;
      let rec: MediaRecorder;
      try {
        rec = new MediaRecorder(stream, opts);
      } catch {
        rec = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
      }
      this.mime = rec.mimeType || mime || "audio/webm";
      this.chunks = [];
      rec.ondataavailable = (e: BlobEvent) => {
        if (e.data && e.data.size > 0) this.chunks.push(e.data);
      };
      rec.start(250);
      this.recorder = rec;
      this.startedAt = Date.now();
    } catch (err) {
      this.dispose();
      throw err;
    }
  }

  /** 録音を止めて音声データを返す。マイクは必ず解放される。 */
  async stop(): Promise<RecordingResult | null> {
    const rec = this.recorder;
    if (!rec) {
      this.dispose();
      return null;
    }
    const seconds = (Date.now() - this.startedAt) / 1000;
    if (rec.state !== "inactive") {
      await new Promise<void>((resolve) => {
        const timer = window.setTimeout(resolve, 2500);
        rec.addEventListener(
          "stop",
          () => {
            window.clearTimeout(timer);
            resolve();
          },
          { once: true },
        );
        try {
          rec.stop();
        } catch {
          window.clearTimeout(timer);
          resolve();
        }
      });
    }
    const type = (this.mime || "audio/webm").split(";")[0];
    const blob = new Blob(this.chunks, { type });
    this.chunks = [];
    this.dispose();
    const peak = blob.size > 0 ? await measurePeak(blob) : 0;
    return { blob, seconds, mime: type, peak };
  }

  /** 録音・マイクをすべて破棄する。何度呼んでも安全。 */
  dispose(): void {
    const rec = this.recorder;
    this.recorder = null;
    if (rec) {
      if (rec.state !== "inactive") {
        try {
          rec.stop();
        } catch {
          // Ignore
        }
      }
      rec.ondataavailable = null;
    }
    const stream = this.stream;
    this.stream = null;
    if (stream) {
      stream.getTracks().forEach((t) => {
        try {
          t.stop();
        } catch {
          // Ignore
        }
      });
      // 録音後は「再生専用」に戻す。"auto" のままだと iPhone が受話口（通話用の小さいスピーカー）から鳴らし、読み上げがとても小さくなる
      setAudioSessionType("playback");
    }
  }
}

/** エラー表示用の短い診断情報（例: 「3.2秒・41KB・audio/mp4」）. */
export function describeRecording(r: RecordingResult): string {
  const vol = r.peak === null ? "音量不明" : `音量${r.peak.toFixed(3)}`;
  return `${r.seconds.toFixed(1)}秒・${Math.max(1, Math.round(r.blob.size / 1024))}KB・${r.mime}・${vol}`;
}

/** 最大音量がこれ未満なら「マイクが無音だった」と判断する. */
export const SILENT_PEAK = 0.01;

export function isSilentRecording(r: RecordingResult): boolean {
  return r.peak !== null && r.peak < SILENT_PEAK;
}
