import React from "react";

export type MascotMood = "idle" | "nodding" | "speaking" | "thinking" | "happy";

interface BirdMascotAvatarProps {
  mood: MascotMood;
  size?: number;
  className?: string;
}

/**
 * まるっこい小鳥のAIインタビュアー「小梅ちゃん」（丸い枠線なし・単体立ち絵）
 * - idle: ふわふわ呼吸＋まばたき
 * - nodding: 回答者が🎤録音中・⌨️入力中に「うん、うん♪」と頷く
 * - speaking: 質問読み上げ中にくちばしがパクパク動く＋♪音符
 * - thinking: AI思考中に小首をかしげて考える＋💭
 * - happy: 完了・達成時ににっこりジャンプ＋✨
 */
export const BirdMascotAvatar: React.FC<BirdMascotAvatarProps> = ({
  mood,
  size = 64,
  className = "",
}) => {
  return (
    <div
      className={`bird-mascot-wrap bird-mood-${mood} ${className}`}
      style={{ width: size, height: size }}
      aria-hidden="true"
    >
      {mood === "speaking" && <span className="bird-fx-badge bird-fx-note">♪</span>}
      {mood === "thinking" && <span className="bird-fx-badge bird-fx-think">💭</span>}
      {mood === "happy" && <span className="bird-fx-badge bird-fx-sparkle">✨</span>}
      {mood === "nodding" && <span className="bird-fx-badge bird-fx-nod">♪</span>}

      <svg
        viewBox="8 4 84 90"
        width={size}
        height={size}
        className="bird-svg"
        xmlns="http://www.w3.org/2000/svg"
      >
        <defs>
          <linearGradient id="birdPlumage" x1="0%" y1="0%" x2="0%" y2="100%">
            <stop offset="0%" stopColor="#38bdf8" />
            <stop offset="100%" stopColor="#0ea5e9" />
          </linearGradient>
        </defs>

        {/* 足元のやさしい接地影（丸い枠線は一切なし） */}
        <ellipse cx="50" cy="90" rx="22" ry="3.5" fill="rgba(15, 23, 42, 0.08)" />

        {/* Little orange feet */}
        <g className="bird-feet">
          <ellipse cx="40" cy="87" rx="6.5" ry="3.4" fill="#f59e0b" />
          <ellipse cx="60" cy="87" rx="6.5" ry="3.4" fill="#f59e0b" />
        </g>

        {/* Main animated body + head group */}
        <g className="bird-body-group">
          {/* Fluffy head tuft */}
          <path
            d="M48 16 C45 7, 53 6, 52 15 C56 9, 61 12, 55 18 Z"
            fill="#0ea5e9"
          />

          {/* Left & Right Wings */}
          <ellipse
            cx="20"
            cy="58"
            rx="9.5"
            ry="15.5"
            transform="rotate(18 20 58)"
            fill="url(#birdPlumage)"
            className="bird-wing-left"
          />
          <ellipse
            cx="80"
            cy="58"
            rx="9.5"
            ry="15.5"
            transform="rotate(-18 80 58)"
            fill="url(#birdPlumage)"
            className="bird-wing-right"
          />

          {/* Chubby round bird body */}
          <ellipse cx="50" cy="54" rx="31.5" ry="33.5" fill="url(#birdPlumage)" />

          {/* Fluffy white face & tummy */}
          <ellipse cx="50" cy="57" rx="25.5" ry="27.5" fill="#ffffff" />
          <circle cx="39" cy="45" r="12" fill="#ffffff" />
          <circle cx="61" cy="45" r="12" fill="#ffffff" />

          {/* Cute rosy cheeks */}
          <ellipse
            cx="30"
            cy="52"
            rx="5.8"
            ry="3.8"
            fill="#fda4af"
            opacity={mood === "nodding" || mood === "happy" ? 0.9 : 0.72}
          />
          <ellipse
            cx="70"
            cy="52"
            rx="5.8"
            ry="3.8"
            fill="#fda4af"
            opacity={mood === "nodding" || mood === "happy" ? 0.9 : 0.72}
          />

          {/* Expressive Eyes */}
          {mood === "happy" ? (
            <g stroke="#1e293b" strokeWidth="3.2" strokeLinecap="round" fill="none">
              <path d="M33 46 Q38 40 43 46" />
              <path d="M57 46 Q62 40 67 46" />
            </g>
          ) : (
            <g className="bird-eyes">
              <circle
                cx={mood === "thinking" ? 39 : 38}
                cy={mood === "thinking" ? 43 : 45}
                r="4.7"
                fill="#1e293b"
              />
              <circle
                cx={mood === "thinking" ? 40.5 : 39.5}
                cy={mood === "thinking" ? 41.2 : 43.2}
                r="1.8"
                fill="#ffffff"
              />
              <circle
                cx={mood === "thinking" ? 63 : 62}
                cy={mood === "thinking" ? 43 : 45}
                r="4.7"
                fill="#1e293b"
              />
              <circle
                cx={mood === "thinking" ? 64.5 : 63.5}
                cy={mood === "thinking" ? 41.2 : 43.2}
                r="1.8"
                fill="#ffffff"
              />
            </g>
          )}

          {/* Beak */}
          {mood === "speaking" ? (
            <g className="bird-beak-speaking">
              <path d="M45 50 Q50 45 55 50 Z" fill="#f59e0b" />
              <ellipse cx="50" cy="53" rx="4.2" ry="4.5" fill="#fb7185" className="bird-mouth-open" />
              <path d="M45.5 51 Q50 56 54.5 51 Z" fill="#fbbf24" className="bird-beak-lower" />
            </g>
          ) : (
            <path
              d="M45.5 49.5 Q50 46.5 54.5 49.5 Q50 54.5 45.5 49.5 Z"
              fill="#f59e0b"
            />
          )}

          {/* Soft chest feather accent */}
          <path
            d="M44 68 Q50 72 56 68"
            stroke="#e2e8f0"
            strokeWidth="2.2"
            strokeLinecap="round"
            fill="none"
          />
        </g>
      </svg>
    </div>
  );
};

/**
 * トップ画面用：カラフルで温かみのある街並みイラスト ＋ 丸枠なしの大きな小梅ちゃんアニメーション
 */
export const TopTownscapeHero: React.FC = () => {
  return (
    <div className="top-hero-stage" aria-hidden="true">
      <svg
        viewBox="0 0 400 230"
        className="townscape-bg-svg"
        xmlns="http://www.w3.org/2000/svg"
        preserveAspectRatio="xMidYMid meet"
      >
        <defs>
          <linearGradient id="townSkyGrad" x1="0%" y1="0%" x2="0%" y2="100%">
            <stop offset="0%" stopColor="#e0f2fe" />
            <stop offset="68%" stopColor="#f0f9ff" />
            <stop offset="100%" stopColor="#fef9c3" stopOpacity="0.45" />
          </linearGradient>
        </defs>

        {/* やわらかい青空の背景シェイプ */}
        <rect x="8" y="10" width="384" height="192" rx="28" fill="url(#townSkyGrad)" />

        {/* 太陽と白い雲 */}
        <circle cx="62" cy="44" r="15" fill="#fde68a" opacity="0.9" />
        <path
          d="M84 52 C84 43, 97 40, 104 46 C111 38, 128 40, 131 52 Z"
          fill="#ffffff"
          opacity="0.95"
        />
        <path
          d="M286 42 C286 34, 298 31, 305 37 C312 30, 327 32, 330 42 Z"
          fill="#ffffff"
          opacity="0.95"
        />

        {/* 遠景の淡い緑の丘 */}
        <path
          d="M8 188 Q105 154 205 178 T392 172 L392 202 L8 202 Z"
          fill="#dcfce7"
        />

        {/* 左側：マンション・赤い三角屋根のお家・商店街アーチ */}
        <g>
          {/* ベージュのマンション */}
          <rect x="20" y="88" width="44" height="106" rx="3" fill="#fed7aa" stroke="#fdba74" strokeWidth="1.2" />
          <g fill="#ffffff" opacity="0.9">
            <rect x="28" y="98" width="9" height="10" rx="1" />
            <rect x="45" y="98" width="9" height="10" rx="1" />
            <rect x="28" y="116" width="9" height="10" rx="1" />
            <rect x="45" y="116" width="9" height="10" rx="1" />
            <rect x="28" y="134" width="9" height="10" rx="1" />
            <rect x="45" y="134" width="9" height="10" rx="1" />
          </g>

          {/* 赤い屋根の戸建て住宅 */}
          <rect x="54" y="132" width="46" height="62" fill="#fffbeb" stroke="#fcd34d" strokeWidth="1.2" />
          <polygon points="48,132 77,108 106,132" fill="#f87171" />
          <rect x="64" y="146" width="11" height="11" rx="1.5" fill="#bae6fd" />
          <rect x="81" y="146" width="11" height="11" rx="1.5" fill="#bae6fd" />
          <rect x="73" y="168" width="10" height="26" rx="1.5" fill="#d97706" />

          {/* 商店街の黄色いアーチ */}
          <path
            d="M108 194 L108 136 Q132 116 156 136 L156 194"
            fill="none"
            stroke="#f59e0b"
            strokeWidth="4"
            strokeLinecap="round"
          />
          <path
            d="M112 139 Q132 123 152 139"
            fill="none"
            stroke="#fbbf24"
            strokeWidth="2"
            strokeDasharray="4 3"
          />
        </g>

        {/* 右側：駅舎（時計台）・ミント屋根のベーカリー／カフェ・ブルーのマンション */}
        <g>
          {/* ブルー系マンション */}
          <rect x="334" y="82" width="46" height="112" rx="3" fill="#bfdbfe" stroke="#93c5fd" strokeWidth="1.2" />
          <g fill="#ffffff" opacity="0.9">
            <rect x="343" y="94" width="9" height="10" rx="1" />
            <rect x="361" y="94" width="9" height="10" rx="1" />
            <rect x="343" y="112" width="9" height="10" rx="1" />
            <rect x="361" y="112" width="9" height="10" rx="1" />
            <rect x="343" y="130" width="9" height="10" rx="1" />
            <rect x="361" y="130" width="9" height="10" rx="1" />
          </g>

          {/* 時計のある駅舎 */}
          <rect x="248" y="122" width="54" height="72" rx="2" fill="#f8fafc" stroke="#94a3b8" strokeWidth="1.2" />
          <polygon points="243,122 275,100 307,122" fill="#60a5fa" />
          <circle cx="275" cy="114" r="6" fill="#ffffff" stroke="#3b82f6" strokeWidth="1.3" />
          <line x1="275" y1="114" x2="275" y2="110.5" stroke="#1e3a8a" strokeWidth="1.2" />
          <line x1="275" y1="114" x2="278" y2="114" stroke="#1e3a8a" strokeWidth="1.2" />
          <rect x="265" y="162" width="20" height="32" rx="3" fill="#93c5fd" />

          {/* ミントグリーンひさしのカフェ・お店 */}
          <rect x="296" y="138" width="46" height="56" fill="#fffbeb" stroke="#fde68a" strokeWidth="1.2" />
          <path d="M293 138 L345 138 L341 150 L297 150 Z" fill="#34d399" />
          <rect x="305" y="158" width="14" height="14" rx="2" fill="#fde68a" />
          <rect x="324" y="158" width="11" height="36" rx="1.5" fill="#fb923c" />
        </g>

        {/* 緑の街路樹 */}
        <g>
          <rect x="22" y="176" width="5" height="18" fill="#92400e" />
          <circle cx="24.5" cy="168" r="13" fill="#4ade80" />
          <circle cx="18" cy="173" r="9" fill="#22c55e" />

          <rect x="114" y="178" width="4" height="16" fill="#92400e" />
          <circle cx="116" cy="171" r="10" fill="#86efac" />

          <rect x="372" y="176" width="5" height="18" fill="#92400e" />
          <circle cx="374.5" cy="168" r="13" fill="#4ade80" />
          <circle cx="381" cy="173" r="9" fill="#22c55e" />
        </g>

        {/* 遊歩道・地面ライン */}
        <rect x="8" y="192" width="384" height="14" rx="7" fill="#e2e8f0" />
        <path d="M8 192 L392 192" stroke="#cbd5e1" strokeWidth="1.5" />
      </svg>

      {/* 中央：丸枠なしで大きく立つ小梅ちゃん ＋ 右下ネームプレート */}
      <div className="top-hero-bird-frame">
        <BirdMascotAvatar mood="idle" size={184} className="top-hero-koume-large" />
        
      </div>
    </div>
  );
};
