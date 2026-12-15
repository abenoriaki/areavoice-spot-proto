import React, { useEffect, useRef, useState } from "react";
import { describeSttServerError, interviewApi, makeClientTurnId } from "../api/client";
import { VoiceRecorder, describeRecording, isSilentRecording, setAudioSessionType } from "../audio/voiceRecorder";
import type {
  CampaignRecord,
  DisambiguationCandidate,
  RespondentProfileInput,
  SessionView,
  SpotDraftCard,
  SpotThemeSpec,
  SpotWeatherRating,
} from "../types";
import { BirdMascotAvatar } from "./BirdMascotAvatar";
import {
  ContactFooter,
  FALLBACK_KAMATA_ELEM_SCHOOLS,
  FALLBACK_KAMATA_JH_SCHOOLS,
  IntroConsentScreen,
  MultiStepProfileScreen,
  TopLandingScreen,
} from "./OnboardingScreens";

declare global {
  interface Window {
    L?: any;
    google?: any;
    gm_authFailure?: () => void;
    __areavoiceGmapsInit?: () => void;
  }
}

interface RespondentAppProps {
  initialCampaignSlug: string;
  forceEmployeeSim: boolean;
  initialTesterName?: string;
  onToggleSimMode: (enabled: boolean) => void;
  onOpenQa?: () => void;
}

const RESUME_KEY_PREFIX = "areavoice_spot_resume_";
const COMPLETED_DEVICE_KEY_PREFIX = "areavoice_spot_done_";
const SILENT_UNLOCK_WAV =
  "data:audio/wav;base64,UklGRigAAABXQVZFZm10IBIAAAABAAEARKwAAIhYAQACABAAAABkYXRhAgAAAAEA";
const VOICE_OUT_STORAGE_KEY = "areavoice_v2_mascot_tts_enabled";
const VOICE_PITCH_STORAGE_KEY = "areavoice_v2_mascot_pitch_preset";
const VOICE_SPEED_STORAGE_KEY = "areavoice_v2_mascot_speed_preset";
type MascotPitchPreset = "kotori" | "piyoko" | "gentle";
type MascotSpeedPreset = "slow" | "slower" | "normal";

let stopAnyMascotSpeechGlobal: (() => void) | null = null;

function pickCuteJapaneseSpeechVoice(): SpeechSynthesisVoice | null {
  if (typeof window === "undefined" || !("speechSynthesis" in window)) return null;
  const voices = window.speechSynthesis.getVoices() || [];
  const jaVoices = voices.filter((v) => /^ja([-_]|$)/i.test(v.lang) || v.name.includes("日本語"));
  if (jaVoices.length === 0) return null;
  const preferredOrder = ["O-Ren", "Kyoko", "Nanami", "Google 日本語", "Haruka", "Sayaka"];
  for (const kw of preferredOrder) {
    const hit = jaVoices.find((v) => v.name.includes(kw));
    if (hit) return hit;
  }
  const nonMale = jaVoices.find((v) => !/otoya|hattori|ichiro|keita|male/i.test(v.name));
  return nonMale || jaVoices[0];
}

function storageKeyForSlug(slug: string): string {
  return `${RESUME_KEY_PREFIX}${slug}`;
}
function tutorialKeyForSlug(slug: string): string {
  // v2: ポイント・ボーナスのページを追加したので、以前見た人にももう一度出す
  return `areavoice_spot_tutorial_seen_v2_${slug}`;
}

function doneKeyForSlug(slug: string): string {
  return `${COMPLETED_DEVICE_KEY_PREFIX}${slug}`;
}

function ensureLeafletLoaded(): Promise<any> {
  if (typeof window !== "undefined" && window.L) {
    return Promise.resolve(window.L);
  }
  if (!document.getElementById("leaflet-css-cdn")) {
    const link = document.createElement("link");
    link.id = "leaflet-css-cdn";
    link.rel = "stylesheet";
    link.href = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css";
    document.head.appendChild(link);
  }
  return new Promise((resolve, reject) => {
    const existing = document.getElementById("leaflet-js-cdn") as HTMLScriptElement | null;
    if (existing) {
      if (window.L) {
        resolve(window.L);
        return;
      }
      existing.addEventListener("load", () => resolve(window.L), { once: true });
      existing.addEventListener("error", () => reject(new Error("地図ライブラリの読込に失敗しました")), {
        once: true,
      });
      return;
    }
    const script = document.createElement("script");
    script.id = "leaflet-js-cdn";
    script.src = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js";
    script.async = true;
    script.onload = () => resolve(window.L);
    script.onerror = () => reject(new Error("地図ライブラリの読込に失敗しました"));
    document.head.appendChild(script);
  });
}

// ---- Google 地図（キーがあれば Google、無い・読み込めない場合は OpenStreetMap） ----
let publicMapConfigPromise: Promise<{ engine: "google" | "osm"; key: string }> | null = null;
function loadPublicMapConfig(): Promise<{ engine: "google" | "osm"; key: string }> {
  if (!publicMapConfigPromise) {
    publicMapConfigPromise = interviewApi
      .getPublicConfig()
      .then((cfg) => {
        const key = (cfg?.google_maps_api_key || "").trim();
        return { engine: key && cfg?.map_engine === "google" ? ("google" as const) : ("osm" as const), key };
      })
      .catch(() => ({ engine: "osm" as const, key: "" }));
  }
  return publicMapConfigPromise;
}

let googleMapsAuthFailed = false;
let googleMapsLoadPromise: Promise<any> | null = null;
function ensureGoogleMapsLoaded(apiKey: string): Promise<any> {
  if (googleMapsAuthFailed) return Promise.reject(new Error("Google地図のキーが使えません"));
  if (window.google?.maps?.Map) return Promise.resolve(window.google);
  if (googleMapsLoadPromise) return googleMapsLoadPromise;
  googleMapsLoadPromise = new Promise((resolve, reject) => {
    window.__areavoiceGmapsInit = () => resolve(window.google);
    const script = document.createElement("script");
    script.id = "google-maps-js";
    script.src =
      "https://maps.googleapis.com/maps/api/js?key=" +
      encodeURIComponent(apiKey) +
      "&language=ja&region=JP&loading=async&callback=__areavoiceGmapsInit";
    script.async = true;
    script.onerror = () => {
      googleMapsLoadPromise = null;
      reject(new Error("Google地図の読み込みに失敗しました"));
    };
    document.head.appendChild(script);
  });
  return googleMapsLoadPromise;
}

function pinStyleForCard(c: SpotDraftCard): { emoji: string; bg: string } {
  if (c.rating === "SUNNY") return { emoji: "☀️", bg: "#16a34a" };
  if (c.rating === "CLOUDY") return { emoji: "☁️", bg: "#d97706" };
  if (c.rating === "RAINY") return { emoji: "☔", bg: "#2563eb" };
  return { emoji: "📍", bg: "#dc2626" };
}

/** 地図上のピン要素：今のテーマは名前付きチップ、ほかのテーマは小さな丸（タップで名前を表示） */
function buildSpotPinElement(c: SpotDraftCard, compact: boolean, pinNo?: number): HTMLDivElement {
  const { emoji, bg } = pinStyleForCard(c);
  const wrap = document.createElement("div");
  wrap.className = compact ? "spot-pin-dot-wrap" : "spot-pin-chip-wrap";
  if (compact) {
    const dot = document.createElement("button");
    dot.type = "button";
    dot.className = "spot-pin-dot";
    dot.style.background = bg;
    dot.setAttribute("aria-label", c.spot_name);
    const label = document.createElement("div");
    label.className = "spot-pin-dot-label";
    label.textContent = `${emoji} ${c.spot_name}`;
    dot.addEventListener("click", (ev) => {
      ev.stopPropagation();
      const open = wrap.classList.toggle("is-open");
      if (open) {
        // ほかに開いている名前は閉じる
        document.querySelectorAll(".spot-pin-dot-wrap.is-open").forEach((el) => {
          if (el !== wrap) el.classList.remove("is-open");
        });
      }
    });
    wrap.append(dot, label);
    return wrap;
  }
  const chip = document.createElement("div");
  chip.className = "spot-map-pin-chip";
  chip.style.background = bg;
  const e1 = document.createElement("span");
  e1.textContent = emoji;
  const e2 = document.createElement("span");
  e2.className = "spot-map-pin-label";
  e2.textContent = c.spot_name.slice(0, 18);
  if (pinNo) {
    // 一覧の「ピン1」「ピン2」と同じ番号を地図にも出す
    const no = document.createElement("span");
    no.className = "spot-map-pin-no";
    no.textContent = String(pinNo);
    chip.append(no, e1, e2);
  } else {
    chip.append(e1, e2);
  }
  wrap.appendChild(chip);
  return wrap;
}

let activeRecorderStopFn: (() => void) | null = null;

interface VoiceMicButtonProps {
  sessionId: string;
  labelIdle?: string;
  compact?: boolean;
  /** 大きな丸いマイク（改定版の回答画面用） */
  big?: boolean;
  disabled?: boolean;
  onTranscribed: (text: string) => void;
  onError?: (msg: string) => void;
}

const VoiceMicButton: React.FC<VoiceMicButtonProps> = ({
  sessionId,
  labelIdle = "音声で入力",
  compact = false,
  big = false,
  disabled = false,
  onTranscribed,
  onError,
}) => {
  const [recording, setRecording] = useState(false);
  const [transcribing, setTranscribing] = useState(false);
  const recorderRef = useRef<VoiceRecorder | null>(null);
  if (!recorderRef.current) recorderRef.current = new VoiceRecorder();

  const forceCancelRef = useRef<() => void>(() => {
    recorderRef.current?.dispose();
    setRecording(false);
  });

  useEffect(() => {
    const fn = forceCancelRef.current;
    return () => {
      if (activeRecorderStopFn === fn) activeRecorderStopFn = null;
      recorderRef.current?.dispose();
    };
  }, []);

  const handleToggle = async () => {
    if (disabled || transcribing) return;
    if (!recording) {
      if (stopAnyMascotSpeechGlobal) stopAnyMascotSpeechGlobal();
      if (activeRecorderStopFn && activeRecorderStopFn !== forceCancelRef.current) {
        activeRecorderStopFn();
        activeRecorderStopFn = null;
      }
      try {
        await recorderRef.current!.start();
        activeRecorderStopFn = forceCancelRef.current;
        setRecording(true);
      } catch {
        recorderRef.current!.dispose();
        onError?.("マイクが許可されていないか利用できません。文字入力をご利用ください。");
      }
      return;
    }

    if (activeRecorderStopFn === forceCancelRef.current) activeRecorderStopFn = null;
    setRecording(false);
    const rec = await recorderRef.current!.stop();
    if (!rec) return;
    const diag = describeRecording(rec);
    if (rec.seconds < 0.6 || rec.blob.size < 1400 || isSilentRecording(rec)) {
      onError?.(`録音が短すぎたか無音でした。もう一度お試しください。（${diag}）`);
      return;
    }
    setTranscribing(true);
    try {
      const res = await interviewApi.transcribeAudio(sessionId, rec.blob);
      if (res.text && res.text.trim()) {
        onTranscribed(res.text.trim());
      } else {
        onError?.("うまく聞き取れませんでした。もう一度お話しいただくか文字で入力してください。");
      }
    } catch (err: unknown) {
      const server = describeSttServerError(err);
      const base = err instanceof Error ? err.message : "文字起こしに失敗しました。";
      onError?.(server ? `${base}（${server}）` : base);
    } finally {
      setTranscribing(false);
    }
  };

  if (big) {
    return (
      <div className="mic-big-wrap">
        <button
          type="button"
          disabled={disabled || transcribing}
          onClick={() => void handleToggle()}
          className={`mic-big-btn ${recording ? "is-recording" : ""}`}
          aria-label={recording ? "話し終える" : labelIdle}
        >
          {recording ? (
            <span className="mic-big-stop" />
          ) : (
            <svg viewBox="0 0 24 24" width="34" height="34" aria-hidden="true">
              <rect x="8.5" y="2.5" width="7" height="12" rx="3.5" fill="#fff" />
              <path d="M5.5 11.5a6.5 6.5 0 0 0 13 0" stroke="#fff" strokeWidth="1.8" fill="none" strokeLinecap="round" />
              <path d="M12 18v3.5M8.5 21.5h7" stroke="#fff" strokeWidth="1.8" strokeLinecap="round" />
            </svg>
          )}
        </button>
        <div className="mic-big-label">
          {transcribing ? "文字にしています..." : recording ? "話し終えたらもう一度タップ" : labelIdle}
        </div>
      </div>
    );
  }

  return (
    <button
      type="button"
      disabled={disabled || transcribing}
      onClick={() => void handleToggle()}
      className={`spot-mic-btn ${recording ? "is-recording" : ""} ${compact ? "is-compact" : ""}`}
    >
      {transcribing
        ? "⏳ 文字起こし中..."
        : recording
          ? "⏹ 話し終える（録音中）"
          : `🎤 ${labelIdle}`}
    </button>
  );
};

interface SpotZoomMapProps {
  centerLat: number;
  centerLng: number;
  defaultZoom: number;
  cards: SpotDraftCard[];
  /** 今のテーマ。これ以外のテーマのピンは小さな丸で表示し、タップで名前を出す */
  activeTopicCode?: string;
  /** カードID → ピン番号（一覧と地図で同じ番号を出す） */
  pinNumbers?: Record<string, number>;
  pinTargetCard: SpotDraftCard | null;
  directAddMode: boolean;
  expanded: boolean;
  onToggleExpand: () => void;
  onStartDirectAdd: () => void;
  onCancelMapMode: () => void;
  onMapTap: (lat: number, lng: number) => void;
  /** 改定版：上部のボタン類を出さず、地図の上に案内ラベルだけを重ねる */
  hideHeader?: boolean;
  heightPx?: number;
  overlayLabel?: string;
}

const OsmSpotMap: React.FC<SpotZoomMapProps> = ({
  centerLat,
  centerLng,
  defaultZoom,
  cards,
  activeTopicCode,
  pinNumbers,
  pinTargetCard,
  directAddMode,
  expanded,
  onToggleExpand,
  onStartDirectAdd,
  onCancelMapMode,
  onMapTap,
  hideHeader = false,
  heightPx,
  overlayLabel,
}) => {
  const mapDivRef = useRef<HTMLDivElement | null>(null);
  const mapInstanceRef = useRef<any>(null);
  const markersLayerRef = useRef<any>(null);
  const tapCallbackRef = useRef(onMapTap);
  tapCallbackRef.current = onMapTap;

  const isTapActive = Boolean(pinTargetCard) || directAddMode;
  const tapActiveRef = useRef(isTapActive);
  tapActiveRef.current = isTapActive;

  useEffect(() => {
    let cancelled = false;
    void ensureLeafletLoaded()
      .then((L) => {
        if (cancelled || !mapDivRef.current || mapInstanceRef.current) return;
        const map = L.map(mapDivRef.current, {
          zoomControl: true,
          attributionControl: true,
        }).setView([centerLat, centerLng], Math.max(16, defaultZoom));

        L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
          maxZoom: 19,
          attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
        }).addTo(map);

        const layer = L.layerGroup().addTo(map);
        markersLayerRef.current = layer;
        mapInstanceRef.current = map;

        map.on("click", (ev: any) => {
          const lat = Number(ev?.latlng?.lat);
          const lng = Number(ev?.latlng?.lng);
          if (!Number.isFinite(lat) || !Number.isFinite(lng)) return;
          // ピン未指定カードがある時、または直接追加モード時はタップで即座にピン設置
          if (tapActiveRef.current) {
            tapCallbackRef.current(lat, lng);
          }
        });
      })
      .catch(() => {
        // Ignore load failure
      });

    return () => {
      cancelled = true;
      if (mapInstanceRef.current) {
        try {
          mapInstanceRef.current.remove();
        } catch {
          // Ignore
        }
        mapInstanceRef.current = null;
        markersLayerRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    if (mapInstanceRef.current) {
      window.setTimeout(() => {
        try {
          mapInstanceRef.current.invalidateSize();
        } catch {
          // Ignore
        }
      }, 120);
    }
  }, [expanded]);

  useEffect(() => {
    const L = window.L;
    const map = mapInstanceRef.current;
    const layer = markersLayerRef.current;
    if (!L || !map || !layer) return;

    layer.clearLayers();
    const pinned = cards.filter(
      (c) => typeof c.lat === "number" && typeof c.lng === "number" && c.entry_kind === "SPOT_EVAL",
    );

    pinned.forEach((c) => {
      const compact = Boolean(activeTopicCode) && c.topic_code !== activeTopicCode;
      const el = buildSpotPinElement(c, compact, pinNumbers?.[c.card_id]);
      const icon = L.divIcon({
        className: "spot-custom-div-icon",
        html: el,
        iconSize: compact ? [14, 14] : [120, 30],
        iconAnchor: compact ? [7, 7] : [16, 28],
      });
      const marker = L.marker([c.lat, c.lng], { icon, zIndexOffset: compact ? 0 : 1000 });
      marker.addTo(layer);
    });

    const currentPins = activeTopicCode ? pinned.filter((c) => c.topic_code === activeTopicCode) : pinned;
    if (currentPins.length > 0 && !isTapActive) {
      const latest = currentPins[0];
      if (latest.lat && latest.lng) {
        map.panTo([latest.lat, latest.lng], { animate: true });
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cards, isTapActive, activeTopicCode, JSON.stringify(pinNumbers || {})]);

  return (
    <div className={`spot-map-card ${isTapActive ? "is-tap-mode" : ""} ${hideHeader ? "is-bare" : ""}`}>
      {hideHeader ? null : pinTargetCard ? (
        <div className="spot-map-tap-banner">
          <span>
            👆 地図上の<strong>「{pinTargetCard.spot_name}」</strong>のあたりをタップしてピンを立ててください
          </span>
          <button type="button" className="subtle-link-btn" onClick={onCancelMapMode}>
            キャンセル
          </button>
        </div>
      ) : directAddMode ? (
        <div className="spot-map-tap-banner">
          <span>👆 評価したいお店・公園・道の場所を地図上でタップしてください</span>
          <button type="button" className="subtle-link-btn" onClick={onCancelMapMode}>
            キャンセル
          </button>
        </div>
      ) : (
        <div className="spot-map-toolbar">
          <span className="spot-map-caption">🗺️ ご近所マップ（辞書一致で自動赤ピン／未登録はタップ指定）</span>
          <div style={{ display: "flex", gap: 6 }}>
            <button type="button" className="spot-mini-btn" onClick={onStartDirectAdd}>
              ＋ 地図タップで追加
            </button>
            <button type="button" className="spot-mini-btn" onClick={onToggleExpand}>
              {expanded ? "地図を標準に▴" : "地図を大きく▾"}
            </button>
          </div>
        </div>
      )}
      {overlayLabel && <div className="spot-map-overlay-label">{overlayLabel}</div>}
      <div
        ref={mapDivRef}
        className="spot-leaflet-box"
        style={{ height: heightPx ?? (expanded ? 350 : 235) }}
      />
    </div>
  );
};

const SpotMapHeader: React.FC<{
  pinTargetCard: SpotDraftCard | null;
  directAddMode: boolean;
  expanded: boolean;
  caption: string;
  onToggleExpand: () => void;
  onStartDirectAdd: () => void;
  onCancelMapMode: () => void;
}> = ({ pinTargetCard, directAddMode, expanded, caption, onToggleExpand, onStartDirectAdd, onCancelMapMode }) => {
  if (pinTargetCard) {
    return (
      <div className="spot-map-tap-banner">
        <span>
          👆 地図上の<strong>「{pinTargetCard.spot_name}」</strong>のあたりをタップしてピンを立ててください
        </span>
        <button type="button" className="subtle-link-btn" onClick={onCancelMapMode}>
          キャンセル
        </button>
      </div>
    );
  }
  if (directAddMode) {
    return (
      <div className="spot-map-tap-banner">
        <span>👆 評価したいお店・公園・道の場所を地図上でタップしてください</span>
        <button type="button" className="subtle-link-btn" onClick={onCancelMapMode}>
          キャンセル
        </button>
      </div>
    );
  }
  return (
    <div className="spot-map-toolbar">
      <span className="spot-map-caption">{caption}</span>
      <div style={{ display: "flex", gap: 6 }}>
        <button type="button" className="spot-mini-btn" onClick={onStartDirectAdd}>
          ＋ 地図タップで追加
        </button>
        <button type="button" className="spot-mini-btn" onClick={onToggleExpand}>
          {expanded ? "地図を標準に▴" : "地図を大きく▾"}
        </button>
      </div>
    </div>
  );
};

const GoogleSpotMap: React.FC<SpotZoomMapProps & { apiKey: string; onUnavailable: () => void }> = ({
  apiKey,
  onUnavailable,
  centerLat,
  centerLng,
  defaultZoom,
  cards,
  activeTopicCode,
  pinNumbers,
  pinTargetCard,
  directAddMode,
  expanded,
  onToggleExpand,
  onStartDirectAdd,
  onCancelMapMode,
  onMapTap,
  hideHeader = false,
  heightPx,
  overlayLabel,
}) => {
  const mapDivRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<any>(null);
  const overlaysRef = useRef<any[]>([]);
  const [ready, setReady] = useState(false);
  const tapCallbackRef = useRef(onMapTap);
  tapCallbackRef.current = onMapTap;
  const unavailableRef = useRef(onUnavailable);
  unavailableRef.current = onUnavailable;
  const isTapActive = Boolean(pinTargetCard) || directAddMode;
  const tapActiveRef = useRef(isTapActive);
  tapActiveRef.current = isTapActive;

  useEffect(() => {
    let cancelled = false;
    // キーの制限（許可していないURL）などで認証に失敗したら OpenStreetMap に切り替える
    window.gm_authFailure = () => {
      googleMapsAuthFailed = true;
      unavailableRef.current();
    };
    void ensureGoogleMapsLoaded(apiKey)
      .then((google) => {
        if (cancelled || !mapDivRef.current || mapRef.current) return;
        const map = new google.maps.Map(mapDivRef.current, {
          center: { lat: centerLat, lng: centerLng },
          zoom: Math.max(16, defaultZoom),
          clickableIcons: false,
          gestureHandling: "greedy",
          mapTypeControl: false,
          streetViewControl: false,
          fullscreenControl: false,
        });
        map.addListener("click", (ev: any) => {
          const lat = Number(ev?.latLng?.lat?.());
          const lng = Number(ev?.latLng?.lng?.());
          if (!Number.isFinite(lat) || !Number.isFinite(lng)) return;
          if (tapActiveRef.current) tapCallbackRef.current(lat, lng);
        });
        mapRef.current = map;
        setReady(true);
      })
      .catch(() => {
        if (!cancelled) unavailableRef.current();
      });
    return () => {
      cancelled = true;
      overlaysRef.current.forEach((o) => o.setMap(null));
      overlaysRef.current = [];
      mapRef.current = null;
    };
  }, []);

  // ピン（評価に応じた色と名前のチップ）を描画する
  useEffect(() => {
    const google = window.google;
    const map = mapRef.current;
    if (!ready || !google || !map) return;
    overlaysRef.current.forEach((o) => o.setMap(null));
    overlaysRef.current = [];
    const pinned = cards.filter(
      (c) => typeof c.lat === "number" && typeof c.lng === "number" && c.entry_kind === "SPOT_EVAL",
    );
    class ChipOverlay extends google.maps.OverlayView {
      private el: HTMLDivElement;
      private pos: any;
      private compact: boolean;
      constructor(pos: any, el: HTMLDivElement, compact: boolean) {
        super();
        this.pos = pos;
        this.el = el;
        this.compact = compact;
      }
      onAdd() {
        this.getPanes()?.overlayMouseTarget.appendChild(this.el);
      }
      draw() {
        const pt = this.getProjection()?.fromLatLngToDivPixel(this.pos);
        if (!pt) return;
        this.el.style.left = `${pt.x - (this.compact ? 7 : 16)}px`;
        this.el.style.top = `${pt.y - (this.compact ? 7 : 28)}px`;
        this.el.style.zIndex = this.compact ? "1" : "10";
      }
      onRemove() {
        this.el.remove();
      }
    }
    pinned.forEach((c) => {
      const compact = Boolean(activeTopicCode) && c.topic_code !== activeTopicCode;
      const wrap = document.createElement("div");
      wrap.className = compact ? "spot-gmap-dot-anchor" : "spot-gmap-chip-wrap";
      wrap.appendChild(buildSpotPinElement(c, compact, pinNumbers?.[c.card_id]));
      // 丸のタップで地図のクリック（ピン追加）が起きないようにする
      if (compact) google.maps.OverlayView.preventMapHitsAndGesturesFrom(wrap);
      const ov = new ChipOverlay(new google.maps.LatLng(c.lat, c.lng), wrap, compact);
      ov.setMap(map);
      overlaysRef.current.push(ov);
    });
    const currentPins = activeTopicCode ? pinned.filter((c) => c.topic_code === activeTopicCode) : pinned;
    if (currentPins.length > 0 && !isTapActive && currentPins[0].lat && currentPins[0].lng) {
      map.panTo({ lat: currentPins[0].lat, lng: currentPins[0].lng });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cards, isTapActive, ready, activeTopicCode, JSON.stringify(pinNumbers || {})]);

  useEffect(() => {
    const google = window.google;
    if (mapRef.current && google) {
      window.setTimeout(() => google.maps.event.trigger(mapRef.current, "resize"), 120);
    }
  }, [expanded]);

  return (
    <div className={`spot-map-card ${isTapActive ? "is-tap-mode" : ""} ${hideHeader ? "is-bare" : ""}`}>
      {!hideHeader && (
        <SpotMapHeader
          pinTargetCard={pinTargetCard}
          directAddMode={directAddMode}
          expanded={expanded}
          caption="🗺️ ご近所マップ（見つかった場所は自動でピン／見つからない場所はタップで指定）"
          onToggleExpand={onToggleExpand}
          onStartDirectAdd={onStartDirectAdd}
          onCancelMapMode={onCancelMapMode}
        />
      )}
      {overlayLabel && <div className="spot-map-overlay-label">{overlayLabel}</div>}
      <div ref={mapDivRef} className="spot-leaflet-box" style={{ height: heightPx ?? (expanded ? 350 : 235) }} />
    </div>
  );
};

/** 地図エンジンの切り替え：Google 用キーがあれば Google 地図、無ければ・失敗したら OpenStreetMap */
const SpotZoomMap: React.FC<SpotZoomMapProps> = (props) => {
  const [engine, setEngine] = useState<"loading" | "google" | "osm">("loading");
  const [key, setKey] = useState("");
  useEffect(() => {
    let alive = true;
    void loadPublicMapConfig().then((cfg) => {
      if (!alive) return;
      setKey(cfg.key);
      setEngine(cfg.engine === "google" && !googleMapsAuthFailed ? "google" : "osm");
    });
    return () => {
      alive = false;
    };
  }, []);
  if (engine === "loading") {
    return (
      <div className="spot-map-card">
        <div className="spot-leaflet-box" style={{ height: props.heightPx ?? (props.expanded ? 350 : 235) }} />
      </div>
    );
  }
  if (engine === "google") {
    return <GoogleSpotMap {...props} apiKey={key} onUnavailable={() => setEngine("osm")} />;
  }
  return <OsmSpotMap {...props} />;
};

const PLACEHOLDER_MAP_NAME = "地図で指定したスポット（名前を入力してください）";
/** 「地図から探す」を最初に表示するテーマ（場所の名前が分からないことが多いもの） */
const MAP_FIRST_TOPICS = new Set(["SEASON_NATURE", "SAFETY_DISASTER"]);

/** テーマ名から先頭の絵文字アイコンを外す（改定版はタブにアイコンを出さない） */
function stripLeadingEmoji(label: string): string {
  return (label || "").replace(/^[\p{Extended_Pictographic}\uFE0F\u200D\s]+/u, "").trim() || label;
}

interface SpotRatingCardProps {
  sessionId: string;
  card: SpotDraftCard;
  requiresMapPin: boolean;
  busy: boolean;
  nameOverride?: string;
  /** このカードを決定すると入るポイント（テーマで最初の決定のときだけ。0なら表示しない） */
  pointsOnDecide: number;
  /** 2か所目以降で入るボーナス（円）。0なら表示しない */
  bonusYenOnDecide: number;
  /** 理由の最低文字数（2か所目以降は短めでOK） */
  minChars: number;
  onStartPinTarget: (cardId: string) => void;
  onSelectCandidate: (card: SpotDraftCard, cand: DisambiguationCandidate) => void;
  /** 保存できたら null、できなければエラー文を返す */
  onSaveCard: (
    card: SpotDraftCard,
    spotName: string,
    rating: SpotWeatherRating | null,
    comment: string,
    modality: "TEXT" | "VOICE_TRANSCRIBED",
  ) => Promise<string | null>;
  onDeleteCard: (cardId: string) => void;
  onError: (msg: string) => void;
}

const MIN_COMMENT_CHARS = 30;
const MIN_COMMENT_CHARS_EXTRA = 15;
function countChars(text: string): number {
  return (text || "").replace(/[\s\u3000]/g, "").length;
}

/**
 * 改定版の評価カード。カード内の欄（スポット名／評価の理由）をタップすると、その欄に地色が入り、
 * 下の大きなマイクの録音先になる。
 */
const SpotRatingCard: React.FC<SpotRatingCardProps> = ({
  sessionId,
  card,
  requiresMapPin,
  busy,
  nameOverride,
  pointsOnDecide,
  bonusYenOnDecide,
  minChars,
  onStartPinTarget,
  onSelectCandidate,
  onSaveCard,
  onDeleteCard,
  onError,
}) => {
  const initialName = nameOverride ?? (card.spot_name === PLACEHOLDER_MAP_NAME ? "" : card.spot_name);
  const [spotName, setSpotName] = useState(initialName);
  const [rating, setRating] = useState<SpotWeatherRating | null>(card.rating || null);
  const [comment, setComment] = useState(card.comment || "");
  const [modality, setModality] = useState<"TEXT" | "VOICE_TRANSCRIBED">("TEXT");
  const [isEditingSaved, setIsEditingSaved] = useState(!card.saved_entry_id);
  const [micTarget, setMicTarget] = useState<"name" | "comment">("comment");
  const [ratingAlert, setRatingAlert] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const ratingRowRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    setSpotName(nameOverride ?? (card.spot_name === PLACEHOLDER_MAP_NAME ? "" : card.spot_name));
    setRating(card.rating || null);
    setComment(card.comment || "");
    setIsEditingSaved(!card.saved_entry_id);
  }, [card.card_id, card.saved_entry_id, card.spot_name, card.rating, card.comment, nameOverride]);

  const isItemCard = card.entry_kind === "ITEM_EVAL";
  const requiresWeather = card.requires_weather_rating !== false;
  // 地図の質問では、場所（ピン）が決まるまで決定できない
  const needsPin =
    !isItemCard && requiresMapPin && (typeof card.lat !== "number" || typeof card.lng !== "number");
  const commentChars = countChars(comment);
  const charsLeft = Math.max(0, minChars - commentChars);
  const ratingOptions: { key: SpotWeatherRating; icon: string; label: string }[] = [
    { key: "SUNNY", icon: "☀️", label: "よい・好き" },
    { key: "CLOUDY", icon: "☁️", label: "ふつう・まあまあ" },
    { key: "RAINY", icon: "☔", label: "だめ・ビミョー" },
  ];

  if (card.saved_entry_id && !isEditingSaved) {
    const chosen = ratingOptions.find((o) => o.key === rating);
    return (
      <div className="rq-card is-saved">
        <div className="rq-saved-badge">✓ 決定済み</div>
        <div className="rq-saved-name">{card.spot_name}</div>
        {chosen && (
          <div className={`rq-saved-rating ${chosen.key.toLowerCase()}`}>
            {chosen.icon} {chosen.label}
          </div>
        )}
        <p className="rq-saved-comment">{card.comment}</p>
        <button type="button" className="rq-edit-btn" onClick={() => setIsEditingSaved(true)}>
          修正する
        </button>
      </div>
    );
  }

  const micValue = micTarget === "name" && !isItemCard ? spotName : comment;

  return (
    <div className={`rq-card ${needsPin ? "is-unpinned" : ""}`}>
      <div className="rq-card-top">
        <span className="rq-field-label">{isItemCard ? "質問" : "スポット名"}</span>
        {!isItemCard && !card.saved_entry_id && (
          <button type="button" className="rq-delete-btn" onClick={() => onDeleteCard(card.card_id)}>
            × 削除
          </button>
        )}
      </div>

      {isItemCard ? (
        <div className="rq-item-title">{card.spot_name}</div>
      ) : (
        <input
          type="text"
          className={`rq-name-input ${micTarget === "name" ? "is-mic-target" : ""}`}
          value={spotName}
          placeholder="お店・場所の名前"
          onFocus={() => setMicTarget("name")}
          onChange={(e) => setSpotName(e.target.value)}
        />
      )}

      {/* 同じ名前の店舗が複数ある／場所が分からない場合 */}
      {needsPin && card.candidates && card.candidates.length > 0 && (
        <div className="rq-candidates">
          <div className="rq-candidates-caption">どちらの場所ですか？</div>
          {card.candidates.map((cand) => (
            <button
              key={cand.place_id}
              type="button"
              className="rq-candidate-btn"
              onClick={() => onSelectCandidate(card, cand)}
            >
              <strong>{cand.name}</strong>
              {cand.location_hint ? <span>{cand.location_hint}</span> : null}
            </button>
          ))}
          <button type="button" className="rq-candidate-btn is-map" onClick={() => onStartPinTarget(card.card_id)}>
            リストにない（地図で指定する）
          </button>
        </div>
      )}
      {needsPin && (!card.candidates || card.candidates.length === 0) && (
        <div className="rq-unpinned-alert">
          <span>場所が見つかりませんでした。地図で場所を教えてください。</span>
          <button type="button" className="btn btn-outline btn-sm" onClick={() => onStartPinTarget(card.card_id)}>
            地図で指定する
          </button>
        </div>
      )}

      {requiresWeather && (
        <>
          <div className="rq-rating-caption">評価を選んでください</div>
          <div
            ref={ratingRowRef}
            className={`rq-rating-row ${ratingAlert && !rating ? "is-missing" : ""}`}
            role="radiogroup"
            aria-label="評価"
          >
            {ratingOptions.map((o) => (
              <button
                key={o.key}
                type="button"
                role="radio"
                aria-checked={rating === o.key}
                className={`rq-rating-btn ${o.key.toLowerCase()} ${rating === o.key ? "selected" : ""}`}
                onClick={() => {
                  setRating(o.key);
                  setRatingAlert(false);
                }}
              >
                <span className="rq-rating-icon">{o.icon}</span>
                <span className="rq-rating-label">{o.label}</span>
              </button>
            ))}
          </div>
        </>
      )}

      <div className="rq-field-label rq-reason-label">{requiresWeather ? "評価の理由" : "ご回答"}</div>
      <textarea
        className={`rq-reason-input ${micTarget === "comment" || isItemCard ? "is-mic-target" : ""}`}
        rows={requiresWeather ? 4 : 6}
        placeholder={card.placeholder || "良いところ・気になるところを、思いつくまま教えてください"}
        value={comment}
        onFocus={() => setMicTarget("comment")}
        onChange={(e) => {
          setComment(e.target.value);
          setSaveError(null);
        }}
      />
      <div className={`rq-char-count ${charsLeft > 0 ? "is-short" : "is-ok"}`}>
        {charsLeft > 0
          ? `あと ${charsLeft} 文字（${minChars}文字以上で決定できます）`
          : `✓ ${commentChars}文字`}
      </div>

      <VoiceMicButton
        sessionId={sessionId}
        big
        labelIdle={micValue.trim() ? "録音をやり直す / 文字修正" : micTarget === "name" && !isItemCard ? "タップして名前を話す" : "タップして話す"}
        disabled={busy}
        onError={onError}
        onTranscribed={(txt) => {
          setModality("VOICE_TRANSCRIBED");
          if (micTarget === "name" && !isItemCard) setSpotName(txt);
          else setComment(txt);
        }}
      />

      <button
        type="button"
        className="rq-decide-btn"
        disabled={busy || needsPin || charsLeft > 0}
        onClick={async () => {
          // 晴れ・曇り・雨を選ばずに決定しようとしたら、選ぶよう促す
          if (requiresWeather && !rating) {
            setRatingAlert(true);
            ratingRowRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
            return;
          }
          setSaveError(null);
          const err = await onSaveCard(card, spotName || card.spot_name, rating, comment, modality);
          if (err) setSaveError(err);
          else setIsEditingSaved(false);
        }}
      >
        <span>
          {busy
            ? "保存しています..."
            : card.saved_entry_id
              ? "修正を保存する"
              : needsPin
                ? "場所を指定すると決定できます"
                : requiresWeather
                  ? "この評価で決定"
                  : "この回答で決定"}
        </span>
        {!card.saved_entry_id && pointsOnDecide > 0 && <small>+{pointsOnDecide}pt</small>}
        {!card.saved_entry_id && pointsOnDecide === 0 && bonusYenOnDecide > 0 && (
          <small className="rq-bonus-chip">ボーナス +{bonusYenOnDecide}円</small>
        )}
      </button>
      {saveError && <div className="rq-save-error" role="alert">{saveError}</div>}
      {card.saved_entry_id && (
        <button type="button" className="subtle-link-btn" onClick={() => setIsEditingSaved(false)}>
          修正をやめる
        </button>
      )}

      {ratingAlert && !rating && (
        <div className="modal-backdrop" onClick={() => setRatingAlert(false)}>
          <div className="modal-panel rq-dialog" role="alertdialog" aria-modal="true" onClick={(e) => e.stopPropagation()}>
            <div className="rq-alert-icons" aria-hidden="true">☀️ ☁️ ☔</div>
            <h3>評価を選んでください</h3>
            <p>
              「{spotName || card.spot_name}」の印象を、<strong>よい・ふつう・だめ</strong>の3つから1つ選んでから決定してください。
            </p>
            <button type="button" className="rq-primary-btn" onClick={() => setRatingAlert(false)}>
              評価を選ぶ
            </button>
          </div>
        </div>
      )}
    </div>
  );
};

const GiftDeliveryNotes: React.FC = () => (
  <ul className="intro-bullet-list" style={{ fontSize: "0.8rem", marginTop: 8 }}>
    <li>デジタルギフト（Amazonギフト券）は内容確認後、1週間ほどでメールにてお送りします。</li>
    <li>メールアドレスは暗号化して回答データとは別の保管庫に隔離保存され、ギフト送付以外には一切使用しません。</li>
  </ul>
);

interface TutorialSlide {
  key: string;
  icon: string;
  title: string;
  body: React.ReactNode;
}

/** 上部のポイント表示：上段＝謝礼ライン（30pt）、下段＝ボーナス（1マス＝50円） */
const SpotPointsPanel: React.FC<{
  earnedPts: number;
  minPts: number;
  barMax: number;
  baseYen: number;
  bonusPts: number;
  bonusMax: number;
  bonusYenPerPt: number;
}> = ({ earnedPts, minPts, barMax, baseYen, bonusPts, bonusMax, bonusYenPerPt }) => {
  const pct = Math.min(100, Math.round((earnedPts / barMax) * 100));
  const reached = earnedPts >= minPts;
  const bonusYen = bonusPts * bonusYenPerPt;
  // ボーナスが増えた瞬間だけ、増えたマスを光らせる
  const prevBonus = useRef(bonusPts);
  const [flashFrom, setFlashFrom] = useState<number | null>(null);
  useEffect(() => {
    if (bonusPts > prevBonus.current) {
      setFlashFrom(prevBonus.current);
      const t = window.setTimeout(() => setFlashFrom(null), 1400);
      prevBonus.current = bonusPts;
      return () => window.clearTimeout(t);
    }
    prevBonus.current = bonusPts;
    return undefined;
  }, [bonusPts]);

  return (
    <div className="rq-points">
      <div className="rq-points-caption">
        <span>
          <strong>{earnedPts}</strong>pt 獲得
        </span>
        <span className="rq-points-left">
          {reached
            ? `謝礼 ${baseYen.toLocaleString()}円の対象になりました 🎉`
            : `あと ${minPts - earnedPts}pt で謝礼 ${baseYen.toLocaleString()}円`}
        </span>
      </div>
      <div
        className="rq-points-bar"
        role="progressbar"
        aria-label="ポイント獲得数"
        aria-valuemin={0}
        aria-valuemax={barMax}
        aria-valuenow={earnedPts}
      >
        <div className="rq-points-fill" style={{ width: `${pct}%` }} />
        <span className="rq-points-tick" style={{ left: "33.33%" }} />
        <span className="rq-points-tick" style={{ left: "66.66%" }} />
        <span className="rq-points-goal" aria-hidden="true">🎁</span>
      </div>
      <div className="rq-points-scale" aria-hidden="true">
        <span>0</span>
        <span>{Math.round(barMax / 3)}</span>
        <span>{Math.round((barMax * 2) / 3)}</span>
        <span>{barMax}pt</span>
      </div>

      <div className={`rq-bonus-row ${reached ? "is-confirmed" : "is-pending"}`}>
        <span className="rq-bonus-label">⭐ ボーナス</span>
        <span
          className="rq-bonus-cells"
          role="progressbar"
          aria-label={`ボーナス ${bonusPts} / ${bonusMax}（1マス ${bonusYenPerPt}円）`}
          aria-valuemin={0}
          aria-valuemax={bonusMax}
          aria-valuenow={bonusPts}
        >
          {Array.from({ length: bonusMax }).map((_, i) => (
            <span
              key={i}
              className={`rq-bonus-cell ${i < bonusPts ? "on" : ""} ${
                flashFrom !== null && i >= flashFrom && i < bonusPts ? "flash" : ""
              }`}
            />
          ))}
        </span>
        <span className="rq-bonus-amount">
          <strong>+{bonusYen.toLocaleString()}円</strong>
          <small>{reached ? (bonusPts > 0 ? "確定" : "") : "全問回答で受取"}</small>
        </span>
      </div>
    </div>
  );
};

const TutorialSlides: React.FC<{ onFinish: () => void; minPoints: number; finishLabel?: string }> = ({
  onFinish,
  minPoints,
  finishLabel = "回答をはじめる",
}) => {
  const [step, setStep] = React.useState(0);
  const touchStartX = React.useRef<number | null>(null);

  const slides: TutorialSlide[] = [
    {
      key: "map",
      icon: "🗺️",
      title: "場所は地図で教えてください",
      body: (
        <>
          <p>お店や公園の名前を入れると、地図に自動でピンが立ちます。</p>
          <p>
            名前が分からない場所や見つからない場所は、<strong>「地図から探す」</strong>
            を選んで、地図を直接タップしてください。何か所でも追加できます。
          </p>
        </>
      ),
    },
    {
      key: "weather",
      icon: "🌤️",
      title: "印象を天気で選んで、理由を書く",
      body: (
        <>
          <div className="tutorial-weather-demo" aria-hidden="true">
            <span className="tutorial-weather-chip sunny">☀️ 良い・好き</span>
            <span className="tutorial-weather-chip cloudy">☁️ まあまあ</span>
            <span className="tutorial-weather-chip rainy">☔ いまいち</span>
          </div>
          <p>
            いちばん知りたいのは<strong>「なぜそう感じるか」</strong>です。良いところも、困っているところも、そのまま書いてください（30文字以上）。
          </p>
          <p className="tutorial-note">
            「住んだ理由」「街への要望」などの質問は、天気を選ばずに文章で答えるだけです。
          </p>
        </>
      ),
    },
    {
      key: "voice",
      icon: "🎙️",
      title: "話すだけでも答えられます",
      body: (
        <>
          <p>
            文字を打つのが大変なときは、<strong>マイクのボタン</strong>を押して話してください。自動で文字になります。
          </p>
          <p className="tutorial-note">録音した音声は文字にしたあとすぐ削除し、保存しません。</p>
        </>
      ),
    },
    {
      key: "points",
      icon: "🎁",
      title: "たくさん教えるほど、ボーナス",
      body: (
        <>
          <div className="tutorial-reward-demo" aria-hidden="true">
            <div className="tutorial-reward-row">
              <span>全部の質問に答える（{minPoints}pt）</span>
              <strong>500円</strong>
            </div>
            <div className="tutorial-reward-row is-bonus">
              <span>2か所目以降の場所 1か所ごと</span>
              <strong>+50円</strong>
            </div>
            <div className="tutorial-reward-row is-total">
              <span>最大</span>
              <strong>1,000円分</strong>
            </div>
          </div>
          <p>
            質問に1つ答えるごとにポイントがたまり、<strong>全部答えると{minPoints}ポイント</strong>で謝礼の対象です。
          </p>
          <p>
            同じ質問で<strong>2か所目、3か所目…と場所を増やす</strong>と、1か所につき50円のボーナス。2か所目からは理由も15文字でOKです。
          </p>
          <p className="tutorial-note">
            ボーナスは1つの質問で3か所まで、合計で最大500円です。全部の質問に答えた方が対象になります。
          </p>
        </>
      ),
    },
  ];

  const isLast = step === slides.length - 1;
  const goNext = () => (isLast ? onFinish() : setStep((v) => Math.min(v + 1, slides.length - 1)));
  const goPrev = () => setStep((v) => Math.max(v - 1, 0));
  const slide = slides[step];

  return (
    <div className="viewport-screen">
      <div className="screen-topbar">
        <span className="screen-brand">Area Voice</span>
        {!isLast && (
          <button type="button" className="subtle-link-btn tutorial-skip" onClick={onFinish}>
            スキップ
          </button>
        )}
      </div>
      <div
        className="tutorial-container"
        onTouchStart={(e) => {
          touchStartX.current = e.touches[0]?.clientX ?? null;
        }}
        onTouchEnd={(e) => {
          const start = touchStartX.current;
          touchStartX.current = null;
          const end = e.changedTouches[0]?.clientX;
          if (start == null || end == null) return;
          const dx = end - start;
          if (dx < -50 && !isLast) goNext();
          else if (dx > 50) goPrev();
        }}
      >
        <div className="tutorial-step-label">
          使い方 {step + 1} / {slides.length}
        </div>
        <div className="tutorial-slide" key={slide.key}>
          <div className="tutorial-icon" aria-hidden="true">
            {slide.icon}
          </div>
          <h2 className="tutorial-title">{slide.title}</h2>
          <div className="tutorial-body">{slide.body}</div>
        </div>

        <div className="tutorial-dots" role="tablist" aria-label="使い方のページ">
          {slides.map((sl, i) => (
            <button
              key={sl.key}
              type="button"
              role="tab"
              aria-selected={i === step}
              aria-label={`${i + 1}枚目`}
              className={`tutorial-dot ${i === step ? "active" : ""}`}
              onClick={() => setStep(i)}
            />
          ))}
        </div>

        <div className="tutorial-actions">
          {step > 0 && (
            <button type="button" className="btn btn-outline tutorial-back" onClick={goPrev}>
              戻る
            </button>
          )}
          <button type="button" className="btn btn-primary tutorial-next" onClick={goNext}>
            {isLast ? finishLabel : "次へ"}
          </button>
        </div>
      </div>
    </div>
  );
};

export const RespondentApp: React.FC<RespondentAppProps> = ({
  initialCampaignSlug,
  forceEmployeeSim,
  initialTesterName = "",
  onToggleSimMode,
  onOpenQa,
}) => {
  const [selectedSlug] = useState<string>(initialCampaignSlug || "kamata-spot-v1");
  const [campaigns, setCampaigns] = useState<CampaignRecord[]>([]);
  const [preScreen, setPreScreen] = useState<"TOP" | "CONSENT">("TOP");
  const [helpOpen, setHelpOpen] = useState(false);
  const [tutorialDone, setTutorialDone] = useState<boolean>(() => {
    try {
      return (
        window.localStorage.getItem(tutorialKeyForSlug(initialCampaignSlug || "kamata-spot-v1")) === "1"
      );
    } catch {
      return false;
    }
  });
  const [session, setSession] = useState<SessionView | null>(null);
  const [savedResumeToken, setSavedResumeToken] = useState<string | null>(() => {
    try {
      return window.localStorage.getItem(storageKeyForSlug(initialCampaignSlug || "kamata-spot-v1"));
    } catch {
      return null;
    }
  });
  const [alreadyAnswered, setAlreadyAnswered] = useState<boolean>(() => {
    try {
      return window.localStorage.getItem(doneKeyForSlug(initialCampaignSlug || "kamata-spot-v1")) === "1";
    } catch {
      return false;
    }
  });

  const [testerName, setTesterName] = useState<string>(initialTesterName);
  const [voiceOutputEnabled, setVoiceOutputEnabled] = useState<boolean>(() => {
    try {
      const saved = window.localStorage.getItem(VOICE_OUT_STORAGE_KEY);
      return saved === null ? true : saved === "1";
    } catch {
      return true;
    }
  });
  const [voicePitchPreset] = useState<MascotPitchPreset>(() => {
    try {
      const saved = window.localStorage.getItem(VOICE_PITCH_STORAGE_KEY);
      if (saved === "kotori" || saved === "piyoko" || saved === "gentle") return saved;
      return "kotori";
    } catch {
      return "kotori";
    }
  });
  const [voiceSpeedPreset] = useState<MascotSpeedPreset>(() => {
    try {
      const saved = window.localStorage.getItem(VOICE_SPEED_STORAGE_KEY);
      if (saved === "slow" || saved === "slower" || saved === "normal") return saved;
      return "slow";
    } catch {
      return "slow";
    }
  });
  const [isMascotSpeaking, setIsMascotSpeaking] = useState<boolean>(false);
  const [speakingTextKey, setSpeakingTextKey] = useState<string | null>(null);
  const audioPlayerRef = useRef<HTMLAudioElement | null>(null);
  const audioObjectUrlRef = useRef<string | null>(null);
  const ttsAbortRef = useRef<AbortController | null>(null);
  const lastAutoSpokenMsgRef = useRef<string>("");
  const [busy, setBusy] = useState<boolean>(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  // 初期状態はすべて未選択（社員フィードバック反映）
  const [profileForm, setProfileForm] = useState<RespondentProfileInput>({
    age_band: "",
    gender: "",
    residence_zone: "",
    residence_years_band: "",
    relation_to_area: "CURRENT_RESIDENT",
    housing_type: "",
    household_type: "",
    children_count: null,
    child_school_stages: [],
    elementary_children_count: 0,
    elementary_schools: [],
    junior_high_children_count: 0,
    junior_high_schools: [],
    attended_local_school_in_past: null,
    past_local_schools: [],
    school_district: "",
    work_style: "",
    mobility_modes: [],
    active_time_bands: [],
  });
  const [otherZoneNote, setOtherZoneNote] = useState<string>("");
  const [hasKidsInExtendedHousehold, setHasKidsInExtendedHousehold] = useState<boolean | null>(null);

  // スポットまとめて入力・地図状態・AI追い質問入力
  const [batchInput, setBatchInput] = useState<string>("");
  const [batchModality, setBatchModality] = useState<"TEXT" | "VOICE_TRANSCRIBED">("TEXT");
  const [pinTargetCardId, setPinTargetCardId] = useState<string | null>(null);
  const [followupDraft, setFollowupDraft] = useState<string>("");
  const [followupModality, setFollowupModality] = useState<"TEXT" | "VOICE_TRANSCRIBED">("TEXT");
  // 改定版の画面状態：入力（名称で探す／地図から探す）→ 評価カード
  const [questionStage, setQuestionStage] = useState<"input" | "cards">("input");
  const [inputTab, setInputTab] = useState<"name" | "map">("name");
  const [pinNames, setPinNames] = useState<Record<string, string>>({});
  const [exitDialog, setExitDialog] = useState<"pause" | "quit" | null>(null);
  const stageRef = useRef<HTMLDivElement | null>(null);
  const carouselRef = useRef<HTMLDivElement | null>(null);
  // 社内テスト用メモ：社員テストセッション、または URL に ?tester=1 を付けて開いた端末で表示する
  const [isTesterDevice] = useState<boolean>(() => {
    try {
      const q = new URLSearchParams(window.location.search).get("tester");
      if (q === "1") window.localStorage.setItem("areavoice_spot_tester", "1");
      if (q === "0") window.localStorage.removeItem("areavoice_spot_tester");
      return window.localStorage.getItem("areavoice_spot_tester") === "1";
    } catch {
      return false;
    }
  });
  const [memoOpen, setMemoOpen] = useState(false);
  const [memoText, setMemoText] = useState("");
  const [memoNotice, setMemoNotice] = useState<string | null>(null);

  // 完了・謝礼申請フォーム
  const [rewardEmail, setRewardEmail] = useState<string>("");
  const [rewardNote, setRewardNote] = useState<string>("");
  const [optInFollowup, setOptInFollowup] = useState<boolean>(false);
  const [preferredFormat, setPreferredFormat] = useState<string>("");
  const [scheduleNote, setScheduleNote] = useState<string>("");
  const [simGiftDone, setSimGiftDone] = useState<boolean>(false);

  const followupCardRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    void interviewApi
      .listCampaigns()
      .then((list) => setCampaigns(list))
      .catch(() => {
        // Ignore initial list error
      });
  }, []);

  // テーマが変わったら、未決定のカードがあれば評価カード画面、無ければ入力画面から始める
  useEffect(() => {
    const sp = session?.spot_survey;
    if (!sp) return;
    // そのテーマに回答カード（決定済みを含む）があればカード画面から。前に答えたテーマへ戻ったときも回答が見える
    const hasCards = sp.draft_cards.some(
      (c) => c.topic_code === sp.active_topic_code && c.entry_kind === "SPOT_EVAL",
    );
    setQuestionStage(hasCards ? "cards" : "input");
    setInputTab(MAP_FIRST_TOPICS.has(sp.active_topic_code) ? "map" : "name");
    setPinTargetCardId(null);
  }, [session?.session_id, session?.spot_survey?.active_topic_code]);

  // AI追い質問が発生したら追い質問カードへスムーズにスクロール
  useEffect(() => {
    if (session?.spot_survey?.pending_followup && followupCardRef.current) {
      followupCardRef.current.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }, [session?.spot_survey?.pending_followup?.followup_id]);

  // 読み上げ制御（元バージョンと完全同一の Gemini + フォルマント調整 kotori/piyoko/gentle WAV ボイス）
  const computePlaybackRate = (pitch: MascotPitchPreset, speed: MascotSpeedPreset): number => {
    const serverPitchFactor = pitch === "piyoko" ? 1.3 : pitch === "gentle" ? 1.14 : 1.22;
    const netTargetSpeed = speed === "slower" ? 0.74 : speed === "normal" ? 0.94 : 0.83;
    return Number((netTargetSpeed / serverPitchFactor).toFixed(3));
  };

  const stopMascotSpeech = () => {
    if (ttsAbortRef.current) {
      ttsAbortRef.current.abort();
      ttsAbortRef.current = null;
    }
    if (audioPlayerRef.current) {
      try {
        audioPlayerRef.current.pause();
        audioPlayerRef.current.currentTime = 0;
      } catch {
        // Ignore
      }
    }
    if (audioObjectUrlRef.current) {
      URL.revokeObjectURL(audioObjectUrlRef.current);
      audioObjectUrlRef.current = null;
    }
    if (typeof window !== "undefined" && "speechSynthesis" in window) {
      try {
        window.speechSynthesis.cancel();
      } catch {
        // Ignore
      }
    }
    setIsMascotSpeaking(false);
    setSpeakingTextKey(null);
  };

  useEffect(() => {
    stopAnyMascotSpeechGlobal = stopMascotSpeech;
    return () => {
      if (stopAnyMascotSpeechGlobal === stopMascotSpeech) stopAnyMascotSpeechGlobal = null;
      stopMascotSpeech();
    };
  }, []);

  const unlockAudioForMobile = () => {
    setAudioSessionType("playback");
    try {
      if (!audioPlayerRef.current) {
        audioPlayerRef.current = new Audio();
      }
      const player = audioPlayerRef.current;
      player.src = SILENT_UNLOCK_WAV;
      player.volume = 0.01;
      const p = player.play();
      if (p && typeof p.catch === "function") p.catch(() => {});
    } catch {
      // Ignore
    }
    try {
      if (typeof window !== "undefined" && "speechSynthesis" in window && !window.speechSynthesis.speaking) {
        const u = new SpeechSynthesisUtterance(" ");
        u.lang = "ja-JP";
        u.volume = 0.01;
        u.rate = 2.0;
        window.speechSynthesis.speak(u);
      }
    } catch {
      // Ignore
    }
  };

  const speakMascotMessage = async (
    sessionId: string,
    rawText: string,
    overridePreset?: MascotPitchPreset,
    overrideSpeed?: MascotSpeedPreset,
  ) => {
    const activePreset = overridePreset || voicePitchPreset;
    const activeSpeed = overrideSpeed || voiceSpeedPreset;
    const cleanText = (rawText || "")
      .replace(/[📍🎤🗺️✨🎁💡⚠️🚩☀️☁️☔🎯💬🛒🏫✏️🌳🍽️🍵🏥🛡️🚃🏘️🌸⛩️🏠]+/gu, "")
      .replace(/※[^\n)]*\)/g, "")
      .replace(/※[^\n]*/g, "")
      .trim();
    if (!cleanText) return;

    stopMascotSpeech();
    const abortCtrl = new AbortController();
    ttsAbortRef.current = abortCtrl;
    setSpeakingTextKey(rawText);

    const blob = await interviewApi.synthesizeMascotTts(
      sessionId,
      cleanText,
      abortCtrl.signal,
      activePreset,
    );
    if (abortCtrl.signal.aborted) return;

    if (blob) {
      try {
        if (!audioPlayerRef.current) audioPlayerRef.current = new Audio();
        if (audioObjectUrlRef.current) URL.revokeObjectURL(audioObjectUrlRef.current);
        const url = URL.createObjectURL(blob);
        audioObjectUrlRef.current = url;
        const player = audioPlayerRef.current as HTMLAudioElement & {
          preservesPitch?: boolean;
          webkitPreservesPitch?: boolean;
          mozPreservesPitch?: boolean;
        };
        const targetRate = computePlaybackRate(activePreset, activeSpeed);
        const applyPitchLock = () => {
          player.preservesPitch = true;
          player.webkitPreservesPitch = true;
          player.mozPreservesPitch = true;
          player.defaultPlaybackRate = targetRate;
          player.playbackRate = targetRate;
        };
        setAudioSessionType("playback");
        player.src = url;
        player.volume = 1.0;
        player.onloadedmetadata = applyPitchLock;
        player.onplay = applyPitchLock;
        applyPitchLock();
        setIsMascotSpeaking(true);
        const played = await new Promise<boolean>((resolve) => {
          player.onended = () => resolve(true);
          player.onerror = () => resolve(false);
          player.play().catch(() => resolve(false));
        });
        if (played && !abortCtrl.signal.aborted) {
          setIsMascotSpeaking(false);
          setSpeakingTextKey(null);
          return;
        }
        if (abortCtrl.signal.aborted) return;
      } catch {
        // Fallback below
      }
    }

    // フォールバック（元バージョンと同じ可愛い声質ピッチ・速度設定）
    if (typeof window !== "undefined" && "speechSynthesis" in window) {
      try {
        window.speechSynthesis.cancel();
        const u = new SpeechSynthesisUtterance(cleanText);
        u.lang = "ja-JP";
        const v = pickCuteJapaneseSpeechVoice();
        if (v) u.voice = v;
        u.pitch = activePreset === "piyoko" ? 1.45 : activePreset === "gentle" ? 1.18 : 1.32;
        u.rate = activeSpeed === "slower" ? 0.72 : activeSpeed === "normal" ? 0.94 : 0.82;
        setIsMascotSpeaking(true);
        u.onend = () => {
          setIsMascotSpeaking(false);
          setSpeakingTextKey(null);
        };
        u.onerror = () => {
          setIsMascotSpeaking(false);
          setSpeakingTextKey(null);
        };
        window.speechSynthesis.speak(u);
      } catch {
        setIsMascotSpeaking(false);
        setSpeakingTextKey(null);
      }
    }
  };

  const toggleVoiceOutput = (nextVal?: boolean) => {
    const resolved = nextVal !== undefined ? nextVal : !voiceOutputEnabled;
    setVoiceOutputEnabled(resolved);
    try {
      window.localStorage.setItem(VOICE_OUT_STORAGE_KEY, resolved ? "1" : "0");
    } catch {
      // Ignore
    }
    if (!resolved) {
      stopMascotSpeech();
    } else {
      unlockAudioForMobile();
      // ONにしたときは、今表示している質問を読み上げる
      const sp0 = session?.spot_survey;
      const th = sp0?.themes.find((t) => t.topic_code === sp0.active_topic_code);
      if (session && th?.prompt_ja) {
        void speakMascotMessage(session.session_id, th.prompt_ja);
      }
    }
  };

  useEffect(() => {
    if (!session || !voiceOutputEnabled) return;
    if (["COMPLETED", "REWARD_CLAIMED", "INTAKE_SYNCED"].includes(session.state)) {
      stopMascotSpeech();
      return;
    }
    // 自動の読み上げは「最初の質問」の1回だけ（2026-12-15方針）。以降は吹き出しをタップしたときだけ読む
    const sp0 = session.spot_survey;
    const firstTheme = sp0?.themes?.[0];
    if (!sp0 || !firstTheme || sp0.active_topic_code !== firstTheme.topic_code) return;
    const key = `${session.session_id}:first-question`;
    if (lastAutoSpokenMsgRef.current === key) return;
    lastAutoSpokenMsgRef.current = key;
    void speakMascotMessage(session.session_id, firstTheme.prompt_ja);
  }, [session?.session_id, session?.spot_survey?.active_topic_code, session?.state, voiceOutputEnabled]);

  const currentCampaign =
    campaigns.find((c) => c.public_slug === selectedSlug || c.campaign_id === selectedSlug) ||
    campaigns[0];

  const handleConsentAndProceed = async () => {
    if (voiceOutputEnabled) unlockAudioForMobile();
    setBusy(true);
    setErrorMsg(null);
    try {
      let targetSessionId = session?.session_id;
      if (!targetSessionId) {
        const started = await interviewApi.startSession({
          public_slug: selectedSlug,
          recruitment_channel: forceEmployeeSim ? "EMPLOYEE_SHARE_TEST" : "WEB_DIRECT",
          is_employee_simulation: forceEmployeeSim,
          persona_code: forceEmployeeSim && testerName.trim() ? `TESTER:${testerName.trim()}` : undefined,
        });
        targetSessionId = started.session_id;
        try {
          window.localStorage.setItem(storageKeyForSlug(selectedSlug), started.resume_token);
          setSavedResumeToken(started.resume_token);
        } catch {
          // Ignore
        }
      }
      const consentedView = await interviewApi.submitConsent(targetSessionId);
      setSession(consentedView);
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : "アンケートの開始に失敗しました。");
    } finally {
      setBusy(false);
    }
  };

  const handleResume = async () => {
    if (!savedResumeToken) return;
    if (voiceOutputEnabled) unlockAudioForMobile();
    setBusy(true);
    setErrorMsg(null);
    try {
      const view = await interviewApi.resumeSession(savedResumeToken);
      setSession(view);
    } catch (err: unknown) {
      try {
        window.localStorage.removeItem(storageKeyForSlug(selectedSlug));
      } catch {
        // Ignore
      }
      setSavedResumeToken(null);
      setErrorMsg(err instanceof Error ? err.message : "前回のデータを再開できませんでした。新しく開始してください。");
    } finally {
      setBusy(false);
    }
  };

  const handleProfileSubmit = async () => {
    if (!session) return;
    if (voiceOutputEnabled) unlockAudioForMobile();
    setBusy(true);
    setErrorMsg(null);
    try {
      const isKids =
        profileForm.household_type === "FAMILY_WITH_CHILDREN" ||
        ((profileForm.household_type === "MULTIGENERATIONAL" || profileForm.household_type === "OTHER") &&
          hasKidsInExtendedHousehold === true);
      const stages = isKids ? profileForm.child_school_stages : [];
      const hasElem = stages.includes("ELEMENTARY");
      const hasJh = stages.includes("JUNIOR_HIGH");
      const elemSchools = hasElem ? (profileForm.elementary_schools || []).filter(Boolean) : [];
      const jhSchools = hasJh ? (profileForm.junior_high_schools || []).filter(Boolean) : [];
      const pastSchools =
        isKids && profileForm.attended_local_school_in_past
          ? (profileForm.past_local_schools || []).filter(Boolean)
          : [];
      const combinedSchools = Array.from(new Set([...elemSchools, ...jhSchools, ...pastSchools])).join("・");
      const resolvedZone =
        profileForm.residence_zone === "その他" && otherZoneNote.trim()
          ? `その他（${otherZoneNote.trim()}）`
          : profileForm.residence_zone;

      const payload: RespondentProfileInput = {
        ...profileForm,
        residence_zone: resolvedZone,
        children_count: isKids ? Math.max(profileForm.children_count || 1, 1) : 0,
        child_school_stages: stages,
        elementary_children_count: hasElem ? Math.max(1, elemSchools.length) : 0,
        elementary_schools: elemSchools,
        junior_high_children_count: hasJh ? Math.max(1, jhSchools.length) : 0,
        junior_high_schools: jhSchools,
        attended_local_school_in_past: isKids ? profileForm.attended_local_school_in_past : null,
        past_local_schools: pastSchools,
        school_district: isKids ? combinedSchools : "",
      };
      const view = await interviewApi.submitProfile(session.session_id, payload);
      setSession(view);
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : "事前設定の保存に失敗しました。");
    } finally {
      setBusy(false);
    }
  };

  const handleBatchAddSpots = async (
    overrideText?: string,
    overrideModality?: "TEXT" | "VOICE_TRANSCRIBED",
  ): Promise<boolean> => {
    if (!session || !session.spot_survey) return false;
    const raw = (overrideText ?? batchInput).trim();
    if (!raw) return false;
    setBusy(true);
    setErrorMsg(null);
    try {
      const view = await interviewApi.spotParse(session.session_id, {
        topic_code: session.spot_survey.active_topic_code,
        raw_input: raw,
        input_modality: overrideModality ?? batchModality,
      });
      setSession(view);
      setBatchInput("");
      setBatchModality("TEXT");
      return true;
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : "スポットの追加に失敗しました。");
      return false;
    } finally {
      setBusy(false);
    }
  };

  const handleMapTap = async (lat: number, lng: number) => {
    if (!session || !session.spot_survey) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      if (pinTargetCardId) {
        // 評価カードから「地図で指定する」を選んだ場合：場所を決めたらカード画面に戻る
        const view = await interviewApi.spotAssignPin(session.session_id, {
          card_id: pinTargetCardId,
          lat,
          lng,
        });
        setSession(view);
        setPinTargetCardId(null);
        setQuestionStage("cards");
      } else {
        const view = await interviewApi.spotMapTapAdd(session.session_id, {
          topic_code: session.spot_survey.active_topic_code,
          lat,
          lng,
        });
        setSession(view);
      }
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : "地図ピンの設定に失敗しました。");
    } finally {
      setBusy(false);
    }
  };

  const handleSelectCandidate = async (card: SpotDraftCard, cand: DisambiguationCandidate) => {
    if (!session || cand.lat == null || cand.lng == null) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const view = await interviewApi.spotAssignPin(session.session_id, {
        card_id: card.card_id,
        spot_name: cand.name,
        place_id: cand.place_id,
        lat: cand.lat,
        lng: cand.lng,
      });
      setSession(view);
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : "店舗候補の確定に失敗しました。");
    } finally {
      setBusy(false);
    }
  };

  const handleSaveCard = async (
    card: SpotDraftCard,
    spotName: string,
    rating: SpotWeatherRating | null,
    comment: string,
    modality: "TEXT" | "VOICE_TRANSCRIBED",
  ): Promise<string | null> => {
    if (!session) return "セッションが見つかりません。";
    setBusy(true);
    setErrorMsg(null);
    try {
      const view = await interviewApi.spotEvaluateCard(session.session_id, {
        client_turn_id: makeClientTurnId(),
        card_id: card.card_id,
        topic_code: card.topic_code,
        spot_name: spotName,
        rating,
        comment,
        input_modality: modality,
        place_id: card.place_id,
        lat: card.lat,
        lng: card.lng,
      });
      setSession(view);
      setFollowupDraft("");
      setFollowupModality("TEXT");
      return null;
    } catch (err: unknown) {
      // エラーは画面上部ではなく、そのカードのボタンの下に出す
      return err instanceof Error ? err.message : "保存できませんでした。もう一度お試しください。";
    } finally {
      setBusy(false);
    }
  };

  const handleDeleteCard = async (cardId: string) => {
    if (!session) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const view = await interviewApi.spotDeleteCard(session.session_id, cardId);
      setSession(view);
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : "カードの削除に失敗しました。");
    } finally {
      setBusy(false);
    }
  };

  const handleAnswerFollowup = async (skip: boolean) => {
    if (!session || !session.spot_survey?.pending_followup) return;
    const fup = session.spot_survey.pending_followup;
    setBusy(true);
    setErrorMsg(null);
    try {
      const view = await interviewApi.spotAnswerFollowup(session.session_id, {
        client_turn_id: makeClientTurnId(),
        followup_id: fup.followup_id,
        answer_text: skip ? "" : followupDraft,
        skip,
        input_modality: followupModality,
      });
      setFollowupDraft("");
      setFollowupModality("TEXT");
      // 追い質問が終わったら、自動で次の質問へ進む
      const ths = view.spot_survey?.themes || [];
      const idx = ths.findIndex((t) => t.topic_code === fup.topic_code);
      const nextTh = idx >= 0 ? ths[idx + 1] : undefined;
      if (nextTh) {
        const moved = await interviewApi.spotSelectTheme(session.session_id, nextTh.topic_code);
        setSession(moved);
        setPinTargetCardId(null);
        stageRef.current?.scrollTo({ top: 0, behavior: "smooth" });
      } else {
        setSession(view);
      }
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : "追い質問の送信に失敗しました。");
    } finally {
      setBusy(false);
    }
  };

  const handleSelectTheme = async (topicCode: string) => {
    if (!session) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const view = await interviewApi.spotSelectTheme(session.session_id, topicCode);
      setSession(view);
      setPinTargetCardId(null);
      stageRef.current?.scrollTo({ top: 0, behavior: "smooth" });
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : "テーマの切り替えに失敗しました。");
    } finally {
      setBusy(false);
    }
  };

  const handleCompleteSurvey = async () => {
    if (!session) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const view = await interviewApi.spotCompleteSession(session.session_id, "");
      setSession(view);
      if (!view.is_employee_simulation) {
        try {
          window.localStorage.setItem(doneKeyForSlug(selectedSlug), "1");
          window.localStorage.removeItem(storageKeyForSlug(selectedSlug));
          setAlreadyAnswered(true);
        } catch {
          // Ignore
        }
      }
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : "アンケートの完了処理に失敗しました。");
    } finally {
      setBusy(false);
    }
  };

  const handleClaimReward = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!session) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const view = await interviewApi.claimReward(session.session_id, {
        contact_email: rewardEmail.trim(),
        delivery_note: rewardNote.trim(),
        opt_in_followup_interview: optInFollowup,
        followup_preferred_format: preferredFormat,
        followup_schedule_note: scheduleNote.trim(),
      });
      setSession(view);
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : "謝礼のお手続きに失敗しました。");
    } finally {
      setBusy(false);
    }
  };

  // =========================================================================
  // Screen 1 & 2: トップ画面 ／ 同意画面（元バージョンと共通トンマナ）
  // =========================================================================
  if (!session) {
    if (preScreen === "TOP") {
      return (
        <TopLandingScreen
          currentCampaign={currentCampaign}
          campaigns={campaigns}
          selectedSlug={selectedSlug}
          onSelectSlug={() => {}}
          savedResumeToken={savedResumeToken}
          hasSession={false}
          busy={busy}
          errorMsg={errorMsg}
          forceEmployeeSim={forceEmployeeSim}
          onStartIntro={() => {
            setErrorMsg(null);
            setPreScreen("CONSENT");
          }}
          onResume={() => void handleResume()}
          alreadyAnswered={alreadyAnswered}
          onToggleSimMode={onToggleSimMode}
          onOpenQa={onOpenQa}
        />
      );
    }

    return (
      <IntroConsentScreen
        currentCampaign={currentCampaign}
        busy={busy}
        errorMsg={errorMsg}
        forceEmployeeSim={forceEmployeeSim}
        testerName={testerName}
        onChangeTesterName={setTesterName}
        voiceOutputEnabled={voiceOutputEnabled}
        onToggleVoiceOutput={toggleVoiceOutput}
        onBack={() => {
          setErrorMsg(null);
          setPreScreen("TOP");
        }}
        onAgree={() => void handleConsentAndProceed()}
      />
    );
  }

  // =========================================================================
  // Screen 3: 事前属性選択画面（元バージョンと同一 ＋ 高校生以上の過去地元校確認）
  // =========================================================================
  if (session.state === "CREATED" || session.state === "CONSENTED" || session.state === "PROFILING") {
    const patchedSession: SessionView = {
      ...session,
      elementary_school_options:
        session.elementary_school_options && session.elementary_school_options.length > 0
          ? session.elementary_school_options
          : FALLBACK_KAMATA_ELEM_SCHOOLS,
      junior_high_school_options:
        session.junior_high_school_options && session.junior_high_school_options.length > 0
          ? session.junior_high_school_options
          : FALLBACK_KAMATA_JH_SCHOOLS,
    };
    return (
      <MultiStepProfileScreen
        session={patchedSession}
        profileForm={profileForm}
        setProfileForm={setProfileForm}
        otherZoneNote={otherZoneNote}
        setOtherZoneNote={setOtherZoneNote}
        hasKidsInExtendedHousehold={hasKidsInExtendedHousehold}
        setHasKidsInExtendedHousehold={setHasKidsInExtendedHousehold}
        busy={busy}
        errorMsg={errorMsg}
        setErrorMsg={setErrorMsg}
        onSubmitProfile={() => void handleProfileSubmit()}
        onOpenQa={onOpenQa}
      />
    );
  }

  // =========================================================================
  // Screen 5: 完了・謝礼申請画面（元バージョンと完全共通）
  // =========================================================================
  if (["COMPLETED", "REWARD_CLAIMED", "INTAKE_SYNCED"].includes(session.state)) {
    const rw = session.reward_summary;
    return (
      <div className="viewport-screen completion-screen">
        <div className="screen-topbar">
          <span className="screen-brand">Area Voice</span>
          {onOpenQa && (
            <button type="button" className="subtle-link-btn" onClick={onOpenQa}>
              管理
            </button>
          )}
        </div>

        <div className="completion-scroll-body">
          {errorMsg && <div className="error-banner compact-err">{errorMsg}</div>}

          <div className="completion-hero-row">
            <BirdMascotAvatar mood="happy" size={64} />
            <div>
              <span className="mono-tag">アンケート完了</span>
              <h2 className="completion-title">たくさんのご評価をありがとうございました！</h2>
            </div>
          </div>

          <p className="completion-desc">{rw.transparent_reason_ja}</p>

          <div className="reward-summary-box">
            <div className="reward-summary-label">確定した謝礼ギフト</div>
            <div className="reward-summary-amount">{rw.earned_amount_yen.toLocaleString()} 円分</div>
            {rw.bonus_amount_yen > 0 && (
              <div className="reward-summary-breakdown">
                （謝礼 {rw.base_amount_yen.toLocaleString()}円 ＋ ボーナス {rw.bonus_amount_yen.toLocaleString()}円）
              </div>
            )}
          </div>

          {rw.followup_interview_eligible && (
            <div className="followup-offer-box">
              <div className="mono-tag" style={{ marginBottom: 6 }}>
                対象学区・子育て世帯限定
              </div>
              <h3 className="followup-offer-title">
                個別インタビューのご案内（別途 {rw.followup_interview_incentive_yen.toLocaleString()}円分／
                {rw.followup_interview_duration_ja}）
              </h3>
              <p className="followup-offer-desc">{rw.followup_interview_description_ja}</p>

              {!rw.vault_claim_submitted && (
                <div>
                  <label className="clean-checkbox-row">
                    <input
                      type="checkbox"
                      checked={optInFollowup}
                      onChange={(e) => setOptInFollowup(e.target.checked)}
                    />
                    <span>
                      個別インタビュー（{rw.followup_interview_incentive_yen.toLocaleString()}円分）の案内も希望する
                    </span>
                  </label>

                  {optInFollowup && (
                    <div style={{ marginTop: 10 }}>
                      <div className="chip-group" style={{ marginBottom: 8 }}>
                        {rw.followup_interview_formats.map((fmt) => (
                          <button
                            key={fmt}
                            type="button"
                            className={`chip chip-sm ${preferredFormat === fmt ? "selected" : ""}`}
                            onClick={() => setPreferredFormat(fmt)}
                          >
                            {fmt}
                          </button>
                        ))}
                      </div>
                      <input
                        type="text"
                        className="text-input compact-input"
                        placeholder="ご希望の曜日・時間帯（例：平日午前、土日午後など）"
                        value={scheduleNote}
                        onChange={(e) => setScheduleNote(e.target.value)}
                      />
                    </div>
                  )}
                </div>
              )}

              {rw.vault_claim_submitted && rw.followup_interview_opt_in && (
                <div style={{ fontSize: "0.84rem", fontWeight: 600 }}>
                  ✓ 個別インタビュー希望（{rw.followup_preferred_format}）として受け付けました。
                </div>
              )}
            </div>
          )}

          {rw.eligible && !rw.vault_claim_submitted && !simGiftDone && (
            <form
              onSubmit={(e) => {
                if (session.is_employee_simulation) {
                  e.preventDefault();
                  setSimGiftDone(true);
                  return;
                }
                void handleClaimReward(e);
              }}
              className="claim-form-box"
            >
              <label className="field-label">
                デジタルギフトの送付先メールアドレス（回答の内容とは分けて保管し、ギフトの送付以外には使いません）
              </label>
              <input
                type="email"
                required
                className="text-input compact-input"
                style={{ marginBottom: 8 }}
                placeholder="name@example.com"
                value={rewardEmail}
                onChange={(e) => setRewardEmail(e.target.value)}
              />
              <input
                type="text"
                className="text-input compact-input"
                style={{ marginBottom: 12 }}
                placeholder="備考（任意）"
                value={rewardNote}
                onChange={(e) => setRewardNote(e.target.value)}
              />
              <GiftDeliveryNotes />
              <button
                type="submit"
                className="btn btn-primary btn-wide-cta btn-one-line"
                style={{ marginTop: 12 }}
                disabled={busy}
              >
                {busy ? "送信中..." : "ギフトの受け取り手続きをする"}
              </button>
              {session.is_employee_simulation && (
                <p className="intro-footnote" style={{ marginTop: 6 }}>
                  ※社員テストのため、ボタンを押しても送信されません（スプレッドシートへもテスト回答は書き出されません）。
                </p>
              )}
            </form>
          )}

          {(rw.vault_claim_submitted || simGiftDone) && (
            <div className="vault-done-box">
              <strong>お手続きが完了しました</strong>
              {rw.vault_receipt_id ? (
                <>
                  （控え番号: <code>{rw.vault_receipt_id}</code>）
                </>
              ) : null}
              <GiftDeliveryNotes />
            </div>
          )}

          <ContactFooter />
        </div>

        <div className="screen-bottom-cta">
          <button
            type="button"
            className="btn btn-outline btn-wide-cta"
            onClick={() => {
              try {
                window.localStorage.removeItem(storageKeyForSlug(selectedSlug));
              } catch {
                // Ignore
              }
              setSavedResumeToken(null);
              setSession(null);
              setPreScreen("TOP");
            }}
          >
            トップ画面へ戻る
          </button>
        </div>
      </div>
    );
  }



  // =========================================================================
  // Screen 3.5: 初回チュートリアル（スライド3枚）
  // =========================================================================
  // 初めての人には自動で出す。回答の途中でも「使い方」ボタンからいつでも見返せる
  const shouldShowTutorial =
    session.state === "INTERVIEWING" &&
    (helpOpen || (!tutorialDone && (!session.spot_survey || session.spot_survey.entries.length === 0)));
  if (shouldShowTutorial) {
    return (
      <TutorialSlides
        minPoints={session.spot_survey?.min_complete_points ?? 30}
        finishLabel={helpOpen ? "回答にもどる" : "回答をはじめる"}
        onFinish={() => {
          setHelpOpen(false);
          setTutorialDone(true);
          try {
            window.localStorage.setItem(tutorialKeyForSlug(selectedSlug), "1");
          } catch {
            // ストレージが使えない環境では、この画面を閉じるだけにする
          }
        }}
      />
    );
  }

  // =========================================================================
  // Screen 4: 質問画面（改定版 UI 2026-12-14）
  //   入力（名称で探す／地図から探す）→ 評価カード（横スワイプ）→ スポットを追加する
  // =========================================================================
  const sp = session.spot_survey;
  const themes: SpotThemeSpec[] = sp?.themes || [];
  const activeTheme =
    themes.find((t) => t.topic_code === sp?.active_topic_code) ||
    themes[0] || {
      topic_code: "SHOPPING_EVERYDAY",
      short_label: "お買い物",
      title: "お買い物",
      mode: "MAP_SPOTS",
      prompt_ja: "ご近所のお店を教えてください",
      recommended_points: 3,
      requires_map_pin: true,
    };
  const activeThemeIdx = Math.max(
    0,
    themes.findIndex((t) => t.topic_code === activeTheme.topic_code),
  );
  const nextTheme = themes[activeThemeIdx + 1] || null;

  const earnedPts = sp?.earned_points ?? 0;
  const minPts = sp?.min_complete_points ?? 30;
  const barMax = Math.max(minPts, 30);
  const canComplete = earnedPts >= minPts || (session.is_employee_simulation && earnedPts >= 1);
  const isMapTheme = activeTheme.mode !== "ITEM_CARDS";

  const activeDraftCards = (sp?.draft_cards || []).filter((c) => c.topic_code === activeTheme.topic_code);
  // 評価カードは入力した順のまま並べる（決定しても位置は動かさない）
  const openCards = activeDraftCards.filter((c) => !c.saved_entry_id);
  const carouselCards = activeDraftCards;
  const themeAnswered = (sp?.entries || []).some(
    (e) => e.topic_code === activeTheme.topic_code && (e.entry_kind === "SPOT_EVAL" || e.entry_kind === "ITEM_EVAL"),
  );
  const themePoints = activeTheme.theme_points ?? 0;
  // ボーナス：同じ質問の2か所目以降、1か所 +1pt（質問ごと・全体に上限あり）。30pt達成で謝礼に加算
  const bonusPts = sp?.bonus_points ?? 0;
  const bonusMax = sp?.bonus_max_points ?? 10;
  const bonusPerTheme = sp?.bonus_max_per_theme ?? 3;
  const bonusYenPerPt = sp?.bonus_yen_per_point ?? 50;
  const savedSpotsInTheme = (sp?.entries || []).filter(
    (e) => e.topic_code === activeTheme.topic_code && e.entry_kind === "SPOT_EVAL",
  ).length;
  const themeBonusUsed = Math.min(bonusPerTheme, Math.max(0, savedSpotsInTheme - 1));
  const themeBonusLeft = isMapTheme ? Math.max(0, Math.min(bonusPerTheme - themeBonusUsed, bonusMax - bonusPts)) : 0;
  const pinRows = openCards.filter(
    (c) => c.entry_kind === "SPOT_EVAL" && typeof c.lat === "number" && typeof c.lng === "number",
  );
  // 地図と一覧で同じ「ピン番号」を使う
  const pinNumbers: Record<string, number> = {};
  pinRows.forEach((c, i) => {
    pinNumbers[c.card_id] = i + 1;
  });
  const pinTargetCard = (sp?.draft_cards || []).find((c) => c.card_id === pinTargetCardId) || null;
  const pendingFollowup = sp?.pending_followup || null;
  const themeAllDone = carouselCards.length > 0 && carouselCards.every((c) => c.saved_entry_id);

  const replayQuestion = () => {
    if (isMascotSpeaking && speakingTextKey === activeTheme.prompt_ja) {
      stopMascotSpeech();
    } else {
      unlockAudioForMobile();
      void speakMascotMessage(session.session_id, activeTheme.prompt_ja);
    }
  };

  const showMemo = Boolean(session.is_employee_simulation) || isTesterDevice;
  const submitMemo = async () => {
    const text = memoText.trim();
    if (!text) return;
    try {
      await interviewApi.submitTestMemo(session.session_id, {
        comment_text: text,
        topic_code: activeTheme.topic_code,
        topic_label: stripLeadingEmoji(activeTheme.short_label),
      });
      setMemoText("");
      setMemoOpen(false);
      setMemoNotice("メモを保存しました");
      window.setTimeout(() => setMemoNotice(null), 2500);
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : "メモを保存できませんでした。");
    }
  };

  const leaveToTop = (forgetResume: boolean) => {
    stopMascotSpeech();
    if (forgetResume) {
      try {
        window.localStorage.removeItem(storageKeyForSlug(selectedSlug));
      } catch {
        // Ignore
      }
      setSavedResumeToken(null);
    }
    setExitDialog(null);
    setSession(null);
    setPreScreen("TOP");
  };

  const renderCards = () => (
    <div ref={carouselRef} className="rq-carousel" aria-label="評価カード（横にスワイプできます）">
      {carouselCards.map((card, idx) => (
        <div key={card.card_id} className="rq-carousel-item">
          <div className="rq-carousel-count">
            {idx + 1} / {carouselCards.length}
          </div>
          <SpotRatingCard
            sessionId={session.session_id}
            card={card}
            requiresMapPin={isMapTheme}
            busy={busy}
            nameOverride={pinNames[card.card_id]}
            pointsOnDecide={themeAnswered ? 0 : themePoints}
            bonusYenOnDecide={themeAnswered && themeBonusLeft > 0 ? bonusYenPerPt : 0}
            minChars={
              isMapTheme &&
              (sp?.entries || []).some(
                (e) =>
                  e.topic_code === activeTheme.topic_code &&
                  e.entry_kind === "SPOT_EVAL" &&
                  e.entry_id !== card.saved_entry_id,
              )
                ? MIN_COMMENT_CHARS_EXTRA
                : MIN_COMMENT_CHARS
            }
            onStartPinTarget={(cid) => {
              setPinTargetCardId(cid);
              setInputTab("map");
              setQuestionStage("input");
            }}
            onSelectCandidate={(c, cand) => void handleSelectCandidate(c, cand)}
            onSaveCard={async (c, sName, r, cm, mod) => {
              const err = await handleSaveCard(c, sName, r, cm, mod);
              if (!err) {
                // 決定したら、次の未決定カードへ自動でスクロール
                window.setTimeout(() => {
                  const el = carouselRef.current?.querySelector<HTMLElement>(".rq-card:not(.is-saved)");
                  el?.parentElement?.scrollIntoView({ behavior: "smooth", inline: "center", block: "nearest" });
                }, 250);
              }
              return err;
            }}
            onDeleteCard={(cid) => void handleDeleteCard(cid)}
            onError={setErrorMsg}
          />
        </div>
      ))}
    </div>
  );

  return (
    <div className="viewport-screen rq-screen">
      {/* 上部：質問テーマのタブ（アイコンなし）＋ ポイント獲得インジケーター */}
      <div className="rq-header">
        <div className="rq-theme-strip" role="tablist" aria-label="質問一覧">
          {themes.map((th, idx) => {
            const isActive = th.topic_code === activeTheme.topic_code;
            const answered = (sp?.entries || []).some(
              (e) =>
                e.topic_code === th.topic_code && (e.entry_kind === "SPOT_EVAL" || e.entry_kind === "ITEM_EVAL"),
            );
            return (
              <button
                key={th.topic_code}
                type="button"
                role="tab"
                aria-selected={isActive}
                className={`rq-theme-tab ${isActive ? "active" : ""} ${answered ? "answered" : ""}`}
                onClick={() => void handleSelectTheme(th.topic_code)}
              >
                {idx + 1}. {stripLeadingEmoji(th.short_label)}
                {answered ? (
                  <span className="rq-tab-pt done">✓</span>
                ) : (th.theme_points ?? 0) > 0 ? (
                  <span className="rq-tab-pt">{th.theme_points}pt</span>
                ) : null}
              </button>
            );
          })}
        </div>
        <SpotPointsPanel
          earnedPts={earnedPts}
          minPts={minPts}
          barMax={barMax}
          baseYen={session?.reward_summary?.base_amount_yen || 500}
          bonusPts={bonusPts}
          bonusMax={bonusMax}
          bonusYenPerPt={bonusYenPerPt}
        />
      </div>

      <div ref={stageRef} className="rq-stage">
        {errorMsg && <div className="error-banner compact-err">{errorMsg}</div>}

        <div className="rq-tools-row">
          <button
            type="button"
            className={`rq-help-btn ${showMemo ? "" : "push"}`}
            onClick={() => setHelpOpen(true)}
          >
            ？ 使い方
          </button>
          {showMemo && (
            <button type="button" className="rq-memo-btn" onClick={() => setMemoOpen(true)}>
              📝 メモ
            </button>
          )}
          {memoNotice && <span className="rq-memo-notice">{memoNotice}</span>}
          {onOpenQa && (
            <button type="button" className="subtle-link-btn" onClick={onOpenQa}>
              管理
            </button>
          )}
          <button
            type="button"
            className={`rq-readaloud-btn ${voiceOutputEnabled ? "on" : "off"}`}
            onClick={() => toggleVoiceOutput(!voiceOutputEnabled)}
          >
            読み上げ：{voiceOutputEnabled ? "ON" : "OFF"}
          </button>
        </div>

        {/* 質問の吹き出し（タップでもう一度読み上げ） */}
        <div className="rq-question">
          <div className="rq-question-avatar">
            <BirdMascotAvatar
              mood={busy ? "thinking" : isMascotSpeaking ? "speaking" : pendingFollowup ? "nodding" : "idle"}
              size={58}
            />
          </div>
          <button type="button" className="rq-question-bubble" onClick={replayQuestion}>
            {activeTheme.prompt_ja}
          </button>
        </div>

        {/* AIの追い質問（ポイントは付かない。答えるか飛ばすと次の質問へ自動で進む） */}
        {pendingFollowup && !(isMapTheme && questionStage === "input") && (
          <div ref={followupCardRef} className="rq-followup">
            <div className="rq-followup-badge">もう少し教えてください</div>
            <div className="rq-followup-target">{pendingFollowup.spot_name}</div>
            {pendingFollowup.empathy_text && <p className="rq-followup-empathy">{pendingFollowup.empathy_text}</p>}
            <p className="rq-followup-question">{pendingFollowup.question_text}</p>
            <textarea
              className="rq-reason-input is-mic-target"
              rows={3}
              placeholder="そのときの場面や理由を、具体的に聞かせてください"
              value={followupDraft}
              onChange={(e) => setFollowupDraft(e.target.value)}
            />
            <VoiceMicButton
              sessionId={session.session_id}
              big
              labelIdle={followupDraft.trim() ? "録音をやり直す / 文字修正" : "タップして話す"}
              disabled={busy}
              onError={setErrorMsg}
              onTranscribed={(txt) => {
                setFollowupModality("VOICE_TRANSCRIBED");
                setFollowupDraft(txt);
              }}
            />
            <div className="rq-followup-actions">
              <button
                type="button"
                className="rq-decide-btn"
                disabled={busy || !followupDraft.trim()}
                onClick={() => void handleAnswerFollowup(false)}
              >
                <span>{busy ? "送信中..." : "答えて次の質問へ"}</span>
              </button>
              <button
                type="button"
                className="subtle-link-btn"
                disabled={busy}
                onClick={() => void handleAnswerFollowup(true)}
              >
                答えずに次の質問へ
              </button>
            </div>
          </div>
        )}

        {!isMapTheme ? (
          /* 自由回答の質問：回答カードだけを表示 */
          <>
            {renderCards()}
            {themeAllDone && nextTheme && !pendingFollowup && (
              <button
                type="button"
                className="rq-primary-btn"
                disabled={busy}
                onClick={() => void handleSelectTheme(nextTheme.topic_code)}
              >
                次の質問へ →
              </button>
            )}
          </>
        ) : questionStage === "input" ? (
          /* 入力画面：名称で探す ／ 地図から探す */
          <div className="rq-input-panel">
            {activeDraftCards.some((c) => c.entry_kind === "SPOT_EVAL") && (
              <button
                type="button"
                className="rq-back-link"
                onClick={() => {
                  setPinTargetCardId(null);
                  setQuestionStage("cards");
                }}
              >
                ← 追加をやめてカードに戻る
              </button>
            )}
            <div className="rq-tabs" role="tablist">
              <button
                type="button"
                role="tab"
                aria-selected={inputTab === "name"}
                className={`rq-tab ${inputTab === "name" ? "active" : ""}`}
                onClick={() => {
                  setInputTab("name");
                  setPinTargetCardId(null);
                }}
              >
                名称で探す
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={inputTab === "map"}
                className={`rq-tab ${inputTab === "map" ? "active" : ""}`}
                onClick={() => setInputTab("map")}
              >
                地図から探す
              </button>
            </div>

            {inputTab === "name" ? (
              <div className="rq-tab-body">
                <div className="rq-input-caption">
                  スポットを録音登録（複数まとめてOK！）
                  <small>文字入力でも登録できます</small>
                </div>
                <textarea
                  className="rq-batch-input is-mic-target"
                  rows={5}
                  placeholder={activeTheme.input_placeholder || "例：マルエツ蒲田店、ベニースーパー、いなげや"}
                  value={batchInput}
                  onChange={(e) => {
                    setBatchInput(e.target.value);
                    setBatchModality("TEXT");
                  }}
                />
                <button type="button" className="rq-outline-btn" onClick={() => setInputTab("map")}>
                  地図から探す
                </button>
                <VoiceMicButton
                  sessionId={session.session_id}
                  big
                  labelIdle={batchInput.trim() ? "録音をやり直す / 文字修正" : "タップして話す"}
                  disabled={busy}
                  onError={setErrorMsg}
                  onTranscribed={(txt) => {
                    setBatchModality("VOICE_TRANSCRIBED");
                    setBatchInput(txt);
                  }}
                />
                <button
                  type="button"
                  className="rq-primary-btn"
                  disabled={busy || !batchInput.trim()}
                  onClick={async () => {
                    const ok = await handleBatchAddSpots();
                    if (ok) setQuestionStage("cards");
                  }}
                >
                  {busy ? "登録しています..." : "登録する"}
                </button>
              </div>
            ) : (
              <div className="rq-tab-body is-map">
                <SpotZoomMap
                  centerLat={session.map_center_lat ?? 35.5625}
                  centerLng={session.map_center_lng ?? 139.716}
                  defaultZoom={session.map_default_zoom ?? 16}
                  cards={sp?.draft_cards || []}
                  activeTopicCode={activeTheme.topic_code}
                  pinNumbers={pinNumbers}
                  pinTargetCard={pinTargetCard}
                  directAddMode={!pinTargetCard}
                  expanded
                  hideHeader
                  heightPx={360}
                  overlayLabel={
                    pinTargetCard
                      ? `「${pinNames[pinTargetCard.card_id] || pinTargetCard.spot_name}」の場所をタップ`
                      : "地図をタップして場所を追加"
                  }
                  onToggleExpand={() => {}}
                  onStartDirectAdd={() => setPinTargetCardId(null)}
                  onCancelMapMode={() => setPinTargetCardId(null)}
                  onMapTap={(lat, lng) => void handleMapTap(lat, lng)}
                />
                {pinTargetCard ? (
                  <button type="button" className="rq-outline-btn" onClick={() => {
                    setPinTargetCardId(null);
                    setQuestionStage("cards");
                  }}>
                    場所の指定をやめてカードに戻る
                  </button>
                ) : (
                  <>
                    <div className="rq-input-caption">
                      スポットを録音登録 <small>※文字入力でも登録できます</small>
                    </div>
                    {pinRows.length === 0 ? (
                      <div className="rq-empty-hint">地図をタップすると、ここにピンが追加されます。</div>
                    ) : (
                      <div className="rq-pin-list">
                        {pinRows.map((card, idx) => {
                          const value =
                            pinNames[card.card_id] ??
                            (card.spot_name === PLACEHOLDER_MAP_NAME ? "" : card.spot_name);
                          return (
                            <div key={card.card_id} className="rq-pin-row">
                              <span className="rq-pin-label">ピン{idx + 1}</span>
                              <div className={`rq-pin-field ${value ? "filled" : ""}`}>
                                <input
                                  type="text"
                                  value={value}
                                  placeholder="場所の名前（話すか入力）"
                                  onChange={(e) =>
                                    setPinNames((prev) => ({ ...prev, [card.card_id]: e.target.value }))
                                  }
                                />
                                <VoiceMicButton
                                  sessionId={session.session_id}
                                  compact
                                  labelIdle="話す"
                                  disabled={busy}
                                  onError={setErrorMsg}
                                  onTranscribed={(txt) =>
                                    setPinNames((prev) => ({ ...prev, [card.card_id]: txt }))
                                  }
                                />
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    )}
                    <button
                      type="button"
                      className="rq-primary-btn"
                      disabled={busy || pinRows.length === 0}
                      onClick={() => setQuestionStage("cards")}
                    >
                      登録する
                    </button>
                  </>
                )}
              </div>
            )}
          </div>
        ) : (
          /* 評価カード画面 */
          <>
            {carouselCards.length > 1 && <div className="rq-swipe-hint">← 横にスワイプして次のスポットへ →</div>}
            {renderCards()}
            <button
              type="button"
              className="rq-add-spot-btn"
              disabled={busy}
              onClick={() => {
                setInputTab("name");
                setQuestionStage("input");
              }}
            >
              ＋ スポットを追加する
            </button>
            {isMapTheme && savedSpotsInTheme > 0 && (
              <p className="rq-bonus-hint">
                {themeBonusLeft > 0
                  ? `ほかにも教えてください！この質問では、あと${themeBonusLeft}か所まで1か所 +${bonusYenPerPt}円のボーナス（理由は${MIN_COMMENT_CHARS_EXTRA}文字からOK）`
                  : bonusPts >= bonusMax
                    ? "ボーナスは上限に達しました。ありがとうございます！"
                    : "この質問のボーナスは上限です。ほかの質問でも2か所目以降はボーナスがもらえます"}
              </p>
            )}
            {themeAllDone && nextTheme && !pendingFollowup && (
              <button
                type="button"
                className="rq-primary-btn"
                disabled={busy}
                onClick={() => void handleSelectTheme(nextTheme.topic_code)}
              >
                次の質問へ →
              </button>
            )}
          </>
        )}

        {canComplete && (
          <div className="rq-complete-box">
            <div>
              {earnedPts >= minPts
                ? `🎉 ${minPts}pt 達成！続けて答えることも、ここで終えることもできます。`
                : `【社員テスト】完了画面を確認できます（現在 ${earnedPts}pt）`}
            </div>
            <button
              type="button"
              className="rq-primary-btn"
              disabled={busy}
              onClick={() => void handleCompleteSurvey()}
            >
              回答を終えて謝礼の手続きへ
            </button>
          </div>
        )}
      </div>

      {/* 下部：質問をスキップ／一時中止／インタビューをやめる */}
      <div className="rq-footer">
        <button
          type="button"
          disabled={busy || !nextTheme}
          onClick={() => nextTheme && void handleSelectTheme(nextTheme.topic_code)}
        >
          質問をスキップ
        </button>
        <button type="button" disabled={busy} onClick={() => setExitDialog("pause")}>
          一時中止
        </button>
        <button type="button" disabled={busy} onClick={() => setExitDialog("quit")}>
          インタビューをやめる
        </button>
      </div>

      {memoOpen && (
        <div className="modal-backdrop" onClick={() => setMemoOpen(false)}>
          <div className="modal-panel rq-dialog" onClick={(e) => e.stopPropagation()}>
            <h3>テストメモ</h3>
            <p className="rq-memo-context">
              「{stripLeadingEmoji(activeTheme.short_label)}」の画面についてのメモとして保存します。回答データには入りません。
            </p>
            <textarea
              className="rq-reason-input"
              rows={5}
              autoFocus
              placeholder="気づいたこと・直してほしいことを書いてください"
              value={memoText}
              onChange={(e) => setMemoText(e.target.value)}
            />
            <VoiceMicButton
              sessionId={session.session_id}
              compact
              labelIdle="声で入力"
              onError={setErrorMsg}
              onTranscribed={(txt) => setMemoText((prev) => (prev ? `${prev}\n${txt}` : txt))}
            />
            <button type="button" className="rq-primary-btn" disabled={!memoText.trim()} onClick={() => void submitMemo()}>
              メモを保存する
            </button>
            <button type="button" className="rq-outline-btn" onClick={() => setMemoOpen(false)}>
              閉じる
            </button>
          </div>
        </div>
      )}

      {exitDialog && (
        <div className="modal-backdrop" onClick={() => setExitDialog(null)}>
          <div className="modal-panel rq-dialog" onClick={(e) => e.stopPropagation()}>
            {exitDialog === "pause" ? (
              <>
                <h3>回答を一時中止します</h3>
                <p>
                  ここまでの回答は保存されています。あとで、このスマホでトップ画面を開き「続きから再開」を押すと、
                  続きから答えられます。
                </p>
                <button type="button" className="rq-primary-btn" onClick={() => setExitDialog(null)}>
                  回答に戻る
                </button>
                <button type="button" className="rq-outline-btn" onClick={() => leaveToTop(false)}>
                  一時中止してトップへ
                </button>
              </>
            ) : canComplete ? (
              <>
                <h3>インタビューを終えますか？</h3>
                <p>現在 {earnedPts}pt です。謝礼のお手続きに進みます。</p>
                <button
                  type="button"
                  className="rq-primary-btn"
                  disabled={busy}
                  onClick={() => {
                    setExitDialog(null);
                    void handleCompleteSurvey();
                  }}
                >
                  終えて謝礼の手続きへ
                </button>
                <button type="button" className="rq-outline-btn" onClick={() => setExitDialog(null)}>
                  回答を続ける
                </button>
              </>
            ) : (
              <>
                <h3>インタビューをやめますか？</h3>
                <p>
                  あと <strong>{Math.max(0, minPts - earnedPts)}pt</strong> で謝礼の対象になります。
                  ここでやめると、謝礼はお受け取りいただけません。
                </p>
                <button type="button" className="rq-primary-btn" onClick={() => setExitDialog(null)}>
                  回答を続ける
                </button>
                <button type="button" className="rq-outline-btn" onClick={() => leaveToTop(true)}>
                  やめる
                </button>
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
};



