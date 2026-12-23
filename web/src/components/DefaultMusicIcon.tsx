interface DefaultMusicIconProps {
  size?: "sm" | "lg";
  testId?: string;
}

/**
 * Clean minimalist beamed-eighth music note emblem matching the Blender Cyber HUD
 * default placeholder cover used when source audio has no cover art.
 */
export function DefaultMusicIcon({ size = "lg", testId }: DefaultMusicIconProps) {
  const isSmall = size === "sm";
  return (
    <div
      className={`default-music-icon ${isSmall ? "default-music-icon--sm" : "default-music-icon--lg"}`}
      data-testid={testId}
      aria-label="默认音乐图标占位"
    >
      <svg
        viewBox="0 0 120 120"
        fill="none"
        xmlns="http://www.w3.org/2000/svg"
        className="default-music-icon__svg"
        aria-hidden="true"
      >
        <circle
          cx="60"
          cy="60"
          r="46"
          fill="rgba(14, 17, 26, 0.72)"
          stroke="rgba(240, 244, 252, 0.32)"
          strokeWidth="1.6"
        />
        <circle
          cx="60"
          cy="60"
          r="39"
          stroke="rgba(255, 34, 68, 0.55)"
          strokeWidth="1.2"
        />
        <path d="M49 74V43L76 37V68" stroke="#F4F7FF" strokeWidth="4.2" strokeLinecap="square" />
        <polygon points="47,42 78,35 78,42 47,49" fill="#F4F7FF" />
        <polygon points="47,51 78,44 78,48 47,55" fill="#FF2244" />
        <ellipse cx="44" cy="75" rx="7.5" ry="5.5" fill="#F4F7FF" />
        <ellipse cx="71" cy="69" rx="7.5" ry="5.5" fill="#F4F7FF" />
      </svg>
      {!isSmall && <span className="default-music-icon__label">默认音乐图标占位</span>}
    </div>
  );
}
