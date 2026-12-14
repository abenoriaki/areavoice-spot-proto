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
  return `areavoice_spot_tutorial_seen_${slug}`;
}

function doneKeyForSlug(slug: string): string {
  return `${COMPLETED_DEVICE_KEY_PREFIX}${slug}`;
}

function escapeHtml(raw: string): string {
  return (raw || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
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

let activeRecorderStopFn: (() => void) | null = null;

interface VoiceMicButtonProps {
  sessionId: string;
  labelIdle?: string;
  compact?: boolean;
  disabled?: boolean;
  onTranscribed: (text: string) => void;
  onError?: (msg: string) => void;
}

const VoiceMicButton: React.FC<VoiceMicButtonProps> = ({
  sessionId,
  labelIdle = "音声で入力",
  compact = false,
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
  pinTargetCard: SpotDraftCard | null;
  directAddMode: boolean;
  expanded: boolean;
  onToggleExpand: () => void;
  onStartDirectAdd: () => void;
  onCancelMapMode: () => void;
  onMapTap: (lat: number, lng: number) => void;
}

const OsmSpotMap: React.FC<SpotZoomMapProps> = ({
  centerLat,
  centerLng,
  defaultZoom,
  cards,
  pinTargetCard,
  directAddMode,
  expanded,
  onToggleExpand,
  onStartDirectAdd,
  onCancelMapMode,
  onMapTap,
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
      const emoji =
        c.rating === "SUNNY"
          ? "☀️"
          : c.rating === "CLOUDY"
            ? "☁️"
            : c.rating === "RAINY"
              ? "☔"
              : "📍";
      const bg =
        c.rating === "SUNNY"
          ? "#16a34a"
          : c.rating === "CLOUDY"
            ? "#d97706"
            : c.rating === "RAINY"
              ? "#2563eb"
              : "#dc2626";
      const safeName = escapeHtml(c.spot_name.slice(0, 18));
      const icon = L.divIcon({
        className: "spot-custom-div-icon",
        html: `<div class="spot-map-pin-chip" style="background:${bg}"><span>${emoji}</span><span class="spot-map-pin-label">${safeName}</span></div>`,
        iconSize: [120, 30],
        iconAnchor: [16, 28],
      });
      const marker = L.marker([c.lat, c.lng], { icon });
      const popupEl = document.createElement("div");
      popupEl.style.fontSize = "13px";
      popupEl.style.fontWeight = "600";
      popupEl.textContent = `${emoji} ${c.spot_name}`;
      marker.bindPopup(popupEl);
      marker.addTo(layer);
    });

    if (pinned.length > 0 && !isTapActive) {
      const latest = pinned[0];
      if (latest.lat && latest.lng) {
        map.panTo([latest.lat, latest.lng], { animate: true });
      }
    }
  }, [cards, isTapActive]);

  return (
    <div className={`spot-map-card ${isTapActive ? "is-tap-mode" : ""}`}>
      {pinTargetCard ? (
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
      <div
        ref={mapDivRef}
        className="spot-leaflet-box"
        style={{ height: expanded ? 350 : 235 }}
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
  pinTargetCard,
  directAddMode,
  expanded,
  onToggleExpand,
  onStartDirectAdd,
  onCancelMapMode,
  onMapTap,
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
      constructor(pos: any, el: HTMLDivElement) {
        super();
        this.pos = pos;
        this.el = el;
      }
      onAdd() {
        this.getPanes()?.overlayMouseTarget.appendChild(this.el);
      }
      draw() {
        const pt = this.getProjection()?.fromLatLngToDivPixel(this.pos);
        if (!pt) return;
        this.el.style.left = `${pt.x - 16}px`;
        this.el.style.top = `${pt.y - 28}px`;
      }
      onRemove() {
        this.el.remove();
      }
    }
    pinned.forEach((c) => {
      const { emoji, bg } = pinStyleForCard(c);
      const wrap = document.createElement("div");
      wrap.className = "spot-gmap-chip-wrap";
      const chip = document.createElement("div");
      chip.className = "spot-map-pin-chip";
      chip.style.background = bg;
      const e1 = document.createElement("span");
      e1.textContent = emoji;
      const e2 = document.createElement("span");
      e2.className = "spot-map-pin-label";
      e2.textContent = c.spot_name.slice(0, 18);
      chip.append(e1, e2);
      wrap.appendChild(chip);
      const ov = new ChipOverlay(new google.maps.LatLng(c.lat, c.lng), wrap);
      ov.setMap(map);
      overlaysRef.current.push(ov);
    });
    if (pinned.length > 0 && !isTapActive && pinned[0].lat && pinned[0].lng) {
      map.panTo({ lat: pinned[0].lat, lng: pinned[0].lng });
    }
  }, [cards, isTapActive, ready]);

  useEffect(() => {
    const google = window.google;
    if (mapRef.current && google) {
      window.setTimeout(() => google.maps.event.trigger(mapRef.current, "resize"), 120);
    }
  }, [expanded]);

  return (
    <div className={`spot-map-card ${isTapActive ? "is-tap-mode" : ""}`}>
      <SpotMapHeader
        pinTargetCard={pinTargetCard}
        directAddMode={directAddMode}
        expanded={expanded}
        caption="🗺️ ご近所マップ（見つかった場所は自動でピン／見つからない場所はタップで指定）"
        onToggleExpand={onToggleExpand}
        onStartDirectAdd={onStartDirectAdd}
        onCancelMapMode={onCancelMapMode}
      />
      <div ref={mapDivRef} className="spot-leaflet-box" style={{ height: expanded ? 350 : 235 }} />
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
        <div className="spot-leaflet-box" style={{ height: props.expanded ? 350 : 235 }} />
      </div>
    );
  }
  if (engine === "google") {
    return <GoogleSpotMap {...props} apiKey={key} onUnavailable={() => setEngine("osm")} />;
  }
  return <OsmSpotMap {...props} />;
};

interface SpotCardEditorProps {
  sessionId: string;
  card: SpotDraftCard;
  requiresMapPin: boolean;
  isPinTargetingThis: boolean;
  busy: boolean;
  onStartPinTarget: (cardId: string) => void;
  onSelectCandidate: (card: SpotDraftCard, cand: DisambiguationCandidate) => void;
  onSaveCard: (
    card: SpotDraftCard,
    spotName: string,
    rating: SpotWeatherRating | null,
    comment: string,
    modality: "TEXT" | "VOICE_TRANSCRIBED",
  ) => void;
  onDeleteCard: (cardId: string) => void;
  onError: (msg: string) => void;
}

const SpotCardEditor: React.FC<SpotCardEditorProps> = ({
  sessionId,
  card,
  requiresMapPin,
  isPinTargetingThis,
  busy,
  onStartPinTarget,
  onSelectCandidate,
  onSaveCard,
  onDeleteCard,
  onError,
}) => {
  const [spotName, setSpotName] = useState(card.spot_name);
  const [rating, setRating] = useState<SpotWeatherRating | null>(card.rating || null);
  const [comment, setComment] = useState(card.comment || "");
  const [modality, setModality] = useState<"TEXT" | "VOICE_TRANSCRIBED">("TEXT");
  const [isEditingSaved, setIsEditingSaved] = useState(!card.saved_entry_id);

  useEffect(() => {
    setSpotName(card.spot_name);
    setRating(card.rating || null);
    setComment(card.comment || "");
    setIsEditingSaved(!card.saved_entry_id);
  }, [card.card_id, card.saved_entry_id, card.spot_name, card.rating, card.comment]);

  const needsPin =
    card.entry_kind === "SPOT_EVAL" &&
    requiresMapPin &&
    (typeof card.lat !== "number" || typeof card.lng !== "number");
  const isItemCard = card.entry_kind === "ITEM_EVAL";
  const requiresWeather = card.requires_weather_rating !== false;
  // 自由回答（天気評価なし）は 2pt、スポット評価は 1pt（バックエンドの SPOT_ITEM_EVAL_POINTS と合わせる）
  const cardPoints = isItemCard && !requiresWeather ? 2 : 1;

  if (card.saved_entry_id && !isEditingSaved) {
    const badge =
      rating === "SUNNY"
        ? "☀️ 晴れ（良い・好き）"
        : rating === "CLOUDY"
          ? "☁️ 曇り（まあまあ・改善点あり）"
          : rating === "RAINY"
            ? "☔ 雨（だめ・要改善）"
            : "📝 回答済";
    return (
      <div className="spot-eval-card is-saved">
        <div className="spot-saved-header">
          <div>
            <span className="spot-saved-pt-badge">✓ +{cardPoints}pt 獲得済</span>
            <strong className="spot-saved-title">{card.spot_name}</strong>
          </div>
          <button
            type="button"
            className="subtle-link-btn"
            onClick={() => setIsEditingSaved(true)}
          >
            編集する
          </button>
        </div>
        <div className="spot-saved-rating-line">{badge}</div>
        <p className="spot-saved-comment">{card.comment}</p>
      </div>
    );
  }

  return (
    <div
      className={`spot-eval-card ${needsPin ? "is-flagged-unpinned" : ""} ${
        isPinTargetingThis ? "is-targeting" : ""
      }`}
    >
      <div className="spot-card-toprow">
        {isItemCard ? (
          <div>
            <div className="spot-item-title">{card.spot_name}</div>
            {card.subtitle && <div className="spot-item-sub">{card.subtitle}</div>}
          </div>
        ) : (
          <div style={{ flex: 1 }}>
            <label className="spot-mini-label">
              {needsPin ? "🚩 スポット名（確認・修正できます）" : "📍 スポット名"}
            </label>
            <input
              type="text"
              className="text-input compact-input"
              value={spotName}
              onChange={(e) => setSpotName(e.target.value)}
              placeholder="お店・公園・通りの名前を入力"
            />
          </div>
        )}

        {!isItemCard && !card.saved_entry_id && (
          <button
            type="button"
            className="subtle-link-btn"
            style={{ marginLeft: 8 }}
            onClick={() => onDeleteCard(card.card_id)}
          >
            ✕ 削除
          </button>
        )}
      </div>

      {/* 複数店舗の候補選択 または 辞書外フラグの場所指定ボタン */}
      {!isItemCard && card.candidates && card.candidates.length > 0 && needsPin && (
        <div className="spot-candidates-box">
          <div className="spot-candidates-caption">
            📍 どちらの店舗ですか？（タップで地図に赤ピンが立ちます）
          </div>
          <div className="chip-group-compact">
            {card.candidates.map((cand) => (
              <button
                key={cand.place_id}
                type="button"
                className="chip chip-compact"
                onClick={() => onSelectCandidate(card, cand)}
              >
                {cand.name}
                {cand.location_hint ? `（${cand.location_hint}）` : ""}
              </button>
            ))}
            <button
              type="button"
              className="chip chip-compact"
              onClick={() => onStartPinTarget(card.card_id)}
            >
              🗺️ リストにない（地図をタップ）
            </button>
          </div>
        </div>
      )}

      {!isItemCard && needsPin && (!card.candidates || card.candidates.length === 0) && (
        <div className="spot-unpinned-alert">
          <span>🚩 地域辞書で場所が特定できませんでした。地図で場所をタップしてください。</span>
          <button
            type="button"
            className="btn btn-outline btn-sm"
            onClick={() => onStartPinTarget(card.card_id)}
          >
            {isPinTargetingThis ? "👆 上の地図をタップ待ち..." : "🗺️ 地図で場所を指定する"}
          </button>
        </div>
      )}

      {!isItemCard && !needsPin && typeof card.lat === "number" && (
        <div className="spot-pinned-ok-row">
          <span>📍 地図ピン確定済み</span>
          <button
            type="button"
            className="subtle-link-btn"
            onClick={() => onStartPinTarget(card.card_id)}
          >
            ピンの位置を直す
          </button>
        </div>
      )}

      {/* 3段階 天気マーク評価ボタン */}
      {requiresWeather && (
        <div className="weather-rating-block">
          <div className="spot-mini-label">評価を選んでください</div>
          <div className="weather-btn-grid">
            <button
              type="button"
              className={`weather-choice-btn sunny ${rating === "SUNNY" ? "selected" : ""}`}
              onClick={() => setRating("SUNNY")}
            >
              <span className="weather-icon">☀️</span>
              <span className="weather-main">晴れ</span>
              <span className="weather-sub">良い・好き</span>
            </button>
            <button
              type="button"
              className={`weather-choice-btn cloudy ${rating === "CLOUDY" ? "selected" : ""}`}
              onClick={() => setRating("CLOUDY")}
            >
              <span className="weather-icon">☁️</span>
              <span className="weather-main">曇り</span>
              <span className="weather-sub">まあまあ・微妙・改善点あり</span>
            </button>
            <button
              type="button"
              className={`weather-choice-btn rainy ${rating === "RAINY" ? "selected" : ""}`}
              onClick={() => setRating("RAINY")}
            >
              <span className="weather-icon">☔</span>
              <span className="weather-main">雨</span>
              <span className="weather-sub">だめ・行きたくない</span>
            </button>
          </div>
        </div>
      )}

      {/* 大きめの評価理由・コメント入力欄 ＋ 音声入力 */}
      <div className="spot-comment-block">
        <div className="spot-comment-label-row">
          <label className="spot-mini-label">
            {requiresWeather
              ? "評価の理由・コメント（具体的に教えてください）"
              : "ご回答（思いつくまま自由にお書きください）"}
          </label>
          <VoiceMicButton
            sessionId={sessionId}
            labelIdle={requiresWeather ? "声で理由を入れる" : "声で答える"}
            compact
            disabled={busy}
            onError={onError}
            onTranscribed={(txt) => {
              setModality("VOICE_TRANSCRIBED");
              setComment((prev) => (prev ? `${prev} ${txt}` : txt));
            }}
          />
        </div>
        <textarea
          className="spot-comment-textarea"
          rows={requiresWeather ? 3 : 5}
          placeholder={
            card.placeholder ||
            "どんなところが良いか、または微妙・改善してほしい理由を教えてください"
          }
          value={comment}
          onChange={(e) => setComment(e.target.value)}
        />
      </div>

      <button
        type="button"
        className="btn btn-primary btn-wide-cta"
        disabled={busy}
        onClick={() => onSaveCard(card, spotName, rating, comment, modality)}
      >
        {busy
          ? "保存しています..."
          : card.saved_entry_id
            ? "変更を保存する"
            : requiresWeather
              ? `この評価を保存する（+${cardPoints}ポイント！）`
              : `この回答を保存する（+${cardPoints}ポイント！）`}
      </button>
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

const TutorialSlides: React.FC<{ onFinish: () => void; minPoints: number }> = ({
  onFinish,
  minPoints,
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
            名前が分からない場所や見つからない場所は、<strong>「＋ 地図タップで追加」</strong>
            から地図を直接タップしてください。何か所でも追加できます。
          </p>
        </>
      ),
    },
    {
      key: "weather",
      icon: "🌤️",
      title: "印象を天気で選んで、理由をひとこと",
      body: (
        <>
          <div className="tutorial-weather-demo" aria-hidden="true">
            <span className="tutorial-weather-chip sunny">☀️ 良い・好き</span>
            <span className="tutorial-weather-chip cloudy">☁️ まあまあ</span>
            <span className="tutorial-weather-chip rainy">☔ いまいち</span>
          </div>
          <p>
            いちばん知りたいのは<strong>「なぜそう感じるか」</strong>です。良いところも、困っているところも、そのまま書いてください。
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
          <p>
            場所の評価は1件<strong>+1ポイント</strong>、文章で答える質問は<strong>+2ポイント</strong>、追加の質問に答えると<strong>+1ポイント</strong>。{minPoints}ポイントたまると謝礼の対象になります。
          </p>
          <p className="tutorial-note">録音した音声は文字にしたあとすぐ削除し、保存しません。</p>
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
            {isLast ? "回答をはじめる" : "次へ"}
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
  const [voicePitchPreset, setVoicePitchPreset] = useState<MascotPitchPreset>(() => {
    try {
      const saved = window.localStorage.getItem(VOICE_PITCH_STORAGE_KEY);
      if (saved === "kotori" || saved === "piyoko" || saved === "gentle") return saved;
      return "kotori";
    } catch {
      return "kotori";
    }
  });
  const [voiceSpeedPreset, setVoiceSpeedPreset] = useState<MascotSpeedPreset>(() => {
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
  const [directMapAddMode, setDirectMapAddMode] = useState<boolean>(false);
  const [mapExpanded, setMapExpanded] = useState<boolean>(false);
  const [followupDraft, setFollowupDraft] = useState<string>("");
  const [followupModality, setFollowupModality] = useState<"TEXT" | "VOICE_TRANSCRIBED">("TEXT");
  const [historyOpen, setHistoryOpen] = useState<boolean>(false);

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

  // 未ピン指定のスポットカードが新しく追加されたら、自動的にそのカードを地図タップ対象にする
  useEffect(() => {
    const sp = session?.spot_survey;
    if (!sp) return;
    const activeTheme = sp.themes.find((t) => t.topic_code === sp.active_topic_code);
    if (!activeTheme || !activeTheme.requires_map_pin) {
      setPinTargetCardId(null);
      return;
    }
    const unpinned = sp.draft_cards.find(
      (c) =>
        c.topic_code === sp.active_topic_code &&
        c.entry_kind === "SPOT_EVAL" &&
        c.match_status === "NEEDS_PIN" &&
        (typeof c.lat !== "number" || typeof c.lng !== "number"),
    );
    if (unpinned) {
      setPinTargetCardId(unpinned.card_id);
    } else if (pinTargetCardId) {
      const stillExists = sp.draft_cards.find(
        (c) => c.card_id === pinTargetCardId && (typeof c.lat !== "number" || typeof c.lng !== "number"),
      );
      if (!stillExists) setPinTargetCardId(null);
    }
  }, [session?.spot_survey?.draft_cards, session?.spot_survey?.active_topic_code]);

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
      if (session?.spot_survey?.last_mascot_message) {
        void speakMascotMessage(session.session_id, session.spot_survey.last_mascot_message);
      }
    }
  };

  const cycleVoicePitchPreset = () => {
    const order: MascotPitchPreset[] = ["kotori", "piyoko", "gentle"];
    const next = order[(order.indexOf(voicePitchPreset) + 1) % order.length];
    setVoicePitchPreset(next);
    try {
      window.localStorage.setItem(VOICE_PITCH_STORAGE_KEY, next);
    } catch {
      // Ignore
    }
    if (session?.spot_survey?.last_mascot_message && voiceOutputEnabled) {
      unlockAudioForMobile();
      void speakMascotMessage(session.session_id, session.spot_survey.last_mascot_message, next, voiceSpeedPreset);
    }
  };

  const cycleVoiceSpeedPreset = () => {
    const order: MascotSpeedPreset[] = ["slow", "slower", "normal"];
    const next = order[(order.indexOf(voiceSpeedPreset) + 1) % order.length];
    setVoiceSpeedPreset(next);
    try {
      window.localStorage.setItem(VOICE_SPEED_STORAGE_KEY, next);
    } catch {
      // Ignore
    }
    if (session?.spot_survey?.last_mascot_message && voiceOutputEnabled) {
      unlockAudioForMobile();
      void speakMascotMessage(session.session_id, session.spot_survey.last_mascot_message, voicePitchPreset, next);
    }
  };

  useEffect(() => {
    if (!session || !voiceOutputEnabled) return;
    if (["COMPLETED", "REWARD_CLAIMED", "INTAKE_SYNCED"].includes(session.state)) {
      stopMascotSpeech();
      return;
    }
    const msg = session.spot_survey?.last_mascot_message || "";
    if (!msg || lastAutoSpokenMsgRef.current === msg) return;
    lastAutoSpokenMsgRef.current = msg;
    void speakMascotMessage(session.session_id, msg);
  }, [session?.session_id, session?.spot_survey?.last_mascot_message, session?.state, voiceOutputEnabled]);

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

  const handleBatchAddSpots = async (overrideText?: string, overrideModality?: "TEXT" | "VOICE_TRANSCRIBED") => {
    if (!session || !session.spot_survey) return;
    const raw = (overrideText ?? batchInput).trim();
    if (!raw) return;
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
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : "スポットの追加に失敗しました。");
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
        const view = await interviewApi.spotAssignPin(session.session_id, {
          card_id: pinTargetCardId,
          lat,
          lng,
        });
        setSession(view);
        setPinTargetCardId(null);
      } else if (directMapAddMode) {
        const view = await interviewApi.spotMapTapAdd(session.session_id, {
          topic_code: session.spot_survey.active_topic_code,
          lat,
          lng,
        });
        setSession(view);
        setDirectMapAddMode(false);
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
  ) => {
    if (!session) return;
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
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : "評価の保存に失敗しました。");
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
      setSession(view);
      setFollowupDraft("");
      setFollowupModality("TEXT");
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
      setDirectMapAddMode(false);
      window.scrollTo({ top: 0, behavior: "smooth" });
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
  const shouldShowTutorial = session.state === "INTERVIEWING" && !tutorialDone && (!session.spot_survey || session.spot_survey.entries.length === 0);
  if (shouldShowTutorial) {
    return (
      <TutorialSlides
        minPoints={session.spot_survey?.min_complete_points ?? 30}
        onFinish={() => {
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
  // Screen 4: メイン画面（地図スポット特定 × ☀️☁️☔評価 × 1ポイントAI追い質問）
  // =========================================================================
  const sp = session.spot_survey;
  const themes: SpotThemeSpec[] = sp?.themes || [];
  const activeTheme =
    themes.find((t) => t.topic_code === sp?.active_topic_code) ||
    themes[0] || {
      topic_code: "SHOPPING_ERRANDS",
      short_label: "🛒 お買い物",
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
  const targetPts = sp?.target_points ?? 18;
  const minPts = sp?.min_complete_points ?? 30;
  const pct = Math.min(100, Math.round((earnedPts / Math.max(1, targetPts)) * 100));
  const canComplete = earnedPts >= minPts || (session.is_employee_simulation && earnedPts >= 1);

  const activeDraftCards = (sp?.draft_cards || []).filter(
    (c) => c.topic_code === activeTheme.topic_code,
  );
  const pinTargetCard =
    (sp?.draft_cards || []).find((c) => c.card_id === pinTargetCardId) || null;
  const pendingFollowup = sp?.pending_followup || null;
  const showMapSection = activeTheme.mode === "MAP_SPOTS" || activeTheme.mode === "HYBRID";

  return (
    <div className="viewport-screen spot-main-screen">
      {/* 1. 上部ポイント進捗ヘッダー */}
      <div className="interview-topbar spot-sticky-header">
        <div className="slim-header-row">
          <div className="slim-header-left">
            <span className="slim-step-count">
              {activeThemeIdx + 1}/{Math.max(1, themes.length)}
            </span>
            <span className="slim-chapter-title">{activeTheme.short_label}</span>
            <span className={`slim-reward-pill ${earnedPts >= minPts ? "cleared" : ""}`}>
              {earnedPts >= minPts ? `✓ ${earnedPts}pt 達成！` : `🎯 ${earnedPts}/${targetPts} pt`}
            </span>
          </div>

          <div className="slim-header-actions">
            {earnedPts > 0 && (
              <button
                type="button"
                className="slim-detail-toggle-btn"
                onClick={() => setHistoryOpen(true)}
              >
                履歴({earnedPts})
              </button>
            )}
            <button
              type="button"
              className={`read-aloud-action-btn ${voiceOutputEnabled ? "turn-off" : "turn-on"}`}
              onClick={() => toggleVoiceOutput(!voiceOutputEnabled)}
            >
              {voiceOutputEnabled ? "読み上げ:ON" : "読み上げ:OFF"}
            </button>
            {voiceOutputEnabled && (
              <>
                <button type="button" className="slim-detail-toggle-btn" onClick={cycleVoiceSpeedPreset}>
                  {voiceSpeedPreset === "slower"
                    ? "速さ:もっと遅め"
                    : voiceSpeedPreset === "normal"
                      ? "速さ:ふつう"
                      : "速さ:ゆっくり"}
                </button>
                <button type="button" className="slim-detail-toggle-btn" onClick={cycleVoicePitchPreset}>
                  {voicePitchPreset === "piyoko"
                    ? "声:高め"
                    : voicePitchPreset === "gentle"
                      ? "声:優しめ"
                      : "声:標準"}
                </button>
              </>
            )}
            {onOpenQa && (
              <button type="button" className="slim-detail-toggle-btn" onClick={onOpenQa}>
                管理
              </button>
            )}
          </div>
        </div>

        {/* ゴールポイントゲージ */}
        <div className="spot-goal-bar-wrap">
          <div className="step-progress-line">
            <div className="step-progress-fill" style={{ width: `${pct}%` }} />
          </div>
          <div className="spot-goal-caption-row">
            <span>
              スポット評価 <strong>+1pt</strong> ／ 自由回答 <strong>+2pt</strong> ／ 追い質問 <strong>+1pt</strong>
            </span>
            <span>
              {earnedPts >= minPts
                ? `謝礼達成済！（目安${targetPts}ptまで追加もOK）`
                : `あと ${minPts - earnedPts} pt で完了可能（目標 ${targetPts} pt）`}
            </span>
          </div>
        </div>

        {/* 横スクロールテーマ切り替えピル */}
        <div className="spot-theme-strip" role="tablist" aria-label="質問テーマ一覧">
          {themes.map((th, idx) => {
            const ptsInTheme = (sp?.entries || []).filter((e) => e.topic_code === th.topic_code).length;
            const isActive = th.topic_code === activeTheme.topic_code;
            return (
              <button
                key={th.topic_code}
                type="button"
                className={`spot-theme-pill ${isActive ? "active" : ""} ${ptsInTheme > 0 ? "has-pts" : ""}`}
                onClick={() => void handleSelectTheme(th.topic_code)}
              >
                <span>
                  {idx + 1}. {th.short_label}
                </span>
                {ptsInTheme > 0 && <span className="spot-theme-pt-count">+{ptsInTheme}pt</span>}
              </button>
            );
          })}
        </div>
      </div>

      {/* 2. スクロール可能なメイン作業ステージ */}
      <div className="spot-scroll-stage">
        {errorMsg && <div className="error-banner compact-err">{errorMsg}</div>}

        {/* 小梅ちゃん（ペンギン）発問ガイド */}
        <div className="spot-mascot-banner">
          <BirdMascotAvatar
            mood={busy ? "thinking" : isMascotSpeaking ? "speaking" : pendingFollowup ? "nodding" : "idle"}
            size={56}
          />
          <div className="spot-mascot-bubble">
            <div className="spot-theme-question">{activeTheme.prompt_ja}</div>
            {activeTheme.sub_hint_ja && (
              <div className="spot-theme-subhint">{activeTheme.sub_hint_ja}</div>
            )}
            <div style={{ marginTop: 6 }}>
              <button
                type="button"
                className="subtle-link-btn"
                onClick={() => {
                  if (isMascotSpeaking && speakingTextKey === activeTheme.prompt_ja) {
                    stopMascotSpeech();
                  } else {
                    unlockAudioForMobile();
                    void speakMascotMessage(session.session_id, activeTheme.prompt_ja);
                  }
                }}
              >
                {isMascotSpeaking && speakingTextKey === activeTheme.prompt_ja ? "⏹ 停止" : "🔈 声で聞く"}
              </button>
            </div>
          </div>
        </div>

        {/* ★ AIからの1ポイント追い質問カード（発生時は最優先で目を引く表示） */}
        {pendingFollowup && (
          <div ref={followupCardRef} className="spot-followup-card">
            <div className="spot-followup-header">
              <span className="spot-followup-badge">💬 AI追い質問（答えると +1 ポイント！）</span>
              <span className="spot-followup-target">対象：{pendingFollowup.spot_name}</span>
            </div>
            {pendingFollowup.empathy_text && (
              <p className="spot-followup-empathy">{pendingFollowup.empathy_text}</p>
            )}
            <p className="spot-followup-question">{pendingFollowup.question_text}</p>
            <div style={{ marginBottom: 6 }}>
              <button
                type="button"
                className="subtle-link-btn"
                onClick={() => {
                  const fullFup = `${pendingFollowup.empathy_text || ""} ${pendingFollowup.question_text}`.trim();
                  if (isMascotSpeaking && speakingTextKey === fullFup) {
                    stopMascotSpeech();
                  } else {
                    unlockAudioForMobile();
                    void speakMascotMessage(session.session_id, fullFup);
                  }
                }}
              >
                {isMascotSpeaking ? "⏹ 停止" : "🔈 追い質問を声で聞く"}
              </button>
            </div>

            <div className="spot-comment-label-row" style={{ marginBottom: 6 }}>
              <span className="spot-mini-label">お答えを入力（音声・文字どちらもOK）</span>
              <VoiceMicButton
                sessionId={session.session_id}
                labelIdle="音声で答える"
                compact
                disabled={busy}
                onError={setErrorMsg}
                onTranscribed={(txt) => {
                  setFollowupModality("VOICE_TRANSCRIBED");
                  setFollowupDraft((prev) => (prev ? `${prev} ${txt}` : txt));
                }}
              />
            </div>
            <textarea
              className="spot-comment-textarea"
              rows={3}
              placeholder="思いつくまま一〜二言でお話しください"
              value={followupDraft}
              onChange={(e) => setFollowupDraft(e.target.value)}
            />
            <div className="spot-followup-actions">
              <button
                type="button"
                className="btn btn-primary"
                style={{ flex: 1 }}
                disabled={busy || !followupDraft.trim()}
                onClick={() => void handleAnswerFollowup(false)}
              >
                {busy ? "送信中..." : "追い質問に答える（+1ポイント！）"}
              </button>
              <button
                type="button"
                className="btn btn-outline btn-sm"
                disabled={busy}
                onClick={() => void handleAnswerFollowup(true)}
              >
                スキップ
              </button>
            </div>
          </div>
        )}

        {/* 3. 大きめ寄り地図（Zoom 16）＋ まとめてスポット追加ボックス */}
        {showMapSection && (
          <>
            <SpotZoomMap
              centerLat={session.map_center_lat ?? 35.5625}
              centerLng={session.map_center_lng ?? 139.716}
              defaultZoom={session.map_default_zoom ?? 16}
              cards={sp?.draft_cards || []}
              pinTargetCard={pinTargetCard}
              directAddMode={directMapAddMode}
              expanded={mapExpanded}
              onToggleExpand={() => setMapExpanded((v) => !v)}
              onStartDirectAdd={() => {
                setPinTargetCardId(null);
                setDirectMapAddMode(true);
              }}
              onCancelMapMode={() => {
                setPinTargetCardId(null);
                setDirectMapAddMode(false);
              }}
              onMapTap={(lat, lng) => void handleMapTap(lat, lng)}
            />

            <div className="spot-batch-box">
              <div className="spot-batch-header">
                <strong>🎤 音声または文字でスポットを追加（複数まとめてOK！）</strong>
                <VoiceMicButton
                  sessionId={session.session_id}
                  labelIdle="音声でまとめて話す"
                  disabled={busy}
                  onError={setErrorMsg}
                  onTranscribed={(txt) => {
                    setBatchModality("VOICE_TRANSCRIBED");
                    void handleBatchAddSpots(txt, "VOICE_TRANSCRIBED");
                  }}
                />
              </div>
              <div className="spot-batch-input-row">
                <input
                  type="text"
                  className="text-input"
                  placeholder={
                    activeTheme.input_placeholder ||
                    "例：ライフとオーケーと近所の〇〇商店（読点や「と」で区切って複数入力可）"
                  }
                  value={batchInput}
                  onChange={(e) => setBatchInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && !e.nativeEvent.isComposing && batchInput.trim()) {
                      e.preventDefault();
                      void handleBatchAddSpots();
                    }
                  }}
                />
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={busy || !batchInput.trim()}
                  onClick={() => void handleBatchAddSpots()}
                >
                  追加
                </button>
              </div>
            </div>
          </>
        )}

        {/* 4. スポット評価カード ／ 項目評価カード一覧 */}
        <div className="spot-cards-stack">
          {activeDraftCards.length === 0 ? (
            <div className="spot-empty-guide">
              上の欄に「お店や場所の名前」を音声または文字で入力すると、ここに<strong>☀️晴れ・☁️曇り・☔雨の評価カード</strong>が作られます（複数まとめて入力すると一気に作れて便利です！）。
            </div>
          ) : (
            activeDraftCards.map((card) => (
              <SpotCardEditor
                key={card.card_id}
                sessionId={session.session_id}
                card={card}
                requiresMapPin={activeTheme.requires_map_pin}
                isPinTargetingThis={pinTargetCardId === card.card_id}
                busy={busy}
                onStartPinTarget={(cid) => {
                  setDirectMapAddMode(false);
                  setPinTargetCardId(cid);
                  window.scrollTo({ top: 120, behavior: "smooth" });
                }}
                onSelectCandidate={(c, cand) => void handleSelectCandidate(c, cand)}
                onSaveCard={(c, sName, r, cm, mod) => void handleSaveCard(c, sName, r, cm, mod)}
                onDeleteCard={(cid) => void handleDeleteCard(cid)}
                onError={setErrorMsg}
              />
            ))
          )}
        </div>

        {/* 5. 次のテーマへ進む ＆ 完了ボタン */}
        <div className="spot-bottom-nav-box">
          {nextTheme && (
            <button
              type="button"
              className="btn btn-outline btn-wide-cta"
              disabled={busy}
              onClick={() => void handleSelectTheme(nextTheme.topic_code)}
            >
              次のテーマへ：{nextTheme.short_label} →
            </button>
          )}

          {canComplete && (
            <button
              type="button"
              className="btn btn-primary btn-wide-cta spot-complete-cta"
              disabled={busy}
              onClick={() => void handleCompleteSurvey()}
            >
              {earnedPts >= minPts
                ? `🎉 アンケートを完了して謝礼へ進む（現在 ${earnedPts} pt）`
                : `【社員テスト】ここで完了画面を確認する（現在 ${earnedPts} pt）`}
            </button>
          )}
        </div>
      </div>

      {/* 履歴確認モーダル */}
      {historyOpen && (
        <div className="modal-backdrop" onClick={() => setHistoryOpen(false)}>
          <div className="modal-panel" onClick={(e) => e.stopPropagation()}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10 }}>
              <strong>獲得ポイント履歴（合計 {earnedPts} pt）</strong>
              <button type="button" className="subtle-link-btn" onClick={() => setHistoryOpen(false)}>
                閉じる
              </button>
            </div>
            <div style={{ maxHeight: "65vh", overflowY: "auto", display: "flex", flexDirection: "column", gap: 8 }}>
              {(sp?.entries || []).map((ent, idx) => (
                <div key={ent.entry_id} className="spot-history-item">
                  <div style={{ fontSize: "0.78rem", fontWeight: 700, color: "var(--accent)" }}>
                    #{idx + 1}（+{ent.points_awarded || 1}pt）{ent.spot_name}{" "}
                    {ent.rating === "SUNNY"
                      ? "☀️晴れ"
                      : ent.rating === "CLOUDY"
                        ? "☁️曇り"
                        : ent.rating === "RAINY"
                          ? "☔雨"
                          : "💬追い質問回答"}
                  </div>
                  <div style={{ fontSize: "0.84rem", marginTop: 2 }}>{ent.comment_text}</div>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}
    </div>
  );
};



