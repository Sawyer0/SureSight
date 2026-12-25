export function AmbientBackdrop() {
  return (
    <div
      aria-hidden="true"
      className="pointer-events-none fixed inset-0 z-0 overflow-hidden"
    >
      <svg
        className="h-full w-full"
        preserveAspectRatio="xMidYMax slice"
        viewBox="0 0 1440 900"
      >
        <defs>
          <radialGradient cx="84%" cy="17%" id="ss-moon-glow" r="36%">
            <stop offset="0%" style={{ stopColor: "var(--scene-moon-glow)", stopOpacity: "var(--scene-moon-opacity)" }} />
            <stop offset="100%" style={{ stopColor: "var(--bg)", stopOpacity: 0 }} />
          </radialGradient>
          <radialGradient cx="56%" cy="40%" id="ss-lantern-glow" r="28%">
            <stop offset="0%" style={{ stopColor: "var(--scene-lantern-glow)", stopOpacity: "var(--scene-lantern-opacity)" }} />
            <stop offset="100%" style={{ stopColor: "var(--bg)", stopOpacity: 0 }} />
          </radialGradient>
        </defs>

        <rect fill="url(#ss-moon-glow)" height="900" width="1440" />
        <rect fill="url(#ss-lantern-glow)" height="900" width="1440" />

        {/* Subtle stars (visible in dark mode only) */}
        <g style={{ fill: "var(--scene-star)", opacity: "var(--scene-star-opacity)" }}>
          <circle cx="240" cy="110" opacity="0.45" r="2" />
          <circle cx="420" cy="176" opacity="0.28" r="1.5" />
          <circle cx="590" cy="92" opacity="0.38" r="1.8" />
          <circle cx="780" cy="134" opacity="0.3" r="1.6" />
          <circle cx="940" cy="84" opacity="0.42" r="1.9" />
          <circle cx="1090" cy="210" opacity="0.26" r="1.4" />
          <circle cx="1310" cy="190" opacity="0.34" r="1.6" />
          <circle cx="160" cy="245" opacity="0.22" r="1.4" />
          <circle cx="670" cy="235" opacity="0.2" r="1.3" />
        </g>

        {/* Crescent moon (visible in dark mode only) */}
        <path
          d="M1238 148 a46 46 0 1 0 50 68 a38 38 0 1 1 -50 -68 z"
          style={{ fill: "var(--scene-moon-fill)", opacity: "var(--scene-moon-fill-opacity)" }}
        />

        {/* Far rolling ridge */}
        <path
          d="M0 785 Q380 715 760 778 T1440 748 L1440 900 L0 900 Z"
          style={{ fill: "var(--scene-hill)" }}
        />

        {/* Left framing pines */}
        <g style={{ fill: "var(--scene-pine-mid)" }}>
          <path d="M56 350 L-36 530 L148 530 Z" />
          <path d="M56 460 L-58 670 L170 670 Z" />
          <path d="M56 575 L-78 845 L190 845 Z" />
        </g>
        <g style={{ fill: "var(--scene-pine-far)" }}>
          <path d="M188 470 L118 605 L258 605 Z" />
          <path d="M188 552 L98 712 L278 712 Z" />
          <path d="M188 640 L82 835 L294 835 Z" />
        </g>
        <g style={{ fill: "var(--scene-pine-near)" }}>
          <path d="M300 622 L250 718 L350 718 Z" />
          <path d="M300 678 L236 785 L364 785 Z" />
          <path d="M300 732 L222 840 L378 840 Z" />
        </g>

        {/* Right framing pines */}
        <g style={{ fill: "var(--scene-pine-far)" }}>
          <path d="M1192 528 L1132 642 L1252 642 Z" />
          <path d="M1192 598 L1116 734 L1268 734 Z" />
          <path d="M1192 672 L1102 835 L1282 835 Z" />
        </g>
        <g style={{ fill: "var(--scene-pine-mid)" }}>
          <path d="M1318 395 L1234 558 L1402 558 Z" />
          <path d="M1318 495 L1214 686 L1422 686 Z" />
          <path d="M1318 600 L1196 840 L1440 840 Z" />
        </g>
        <g style={{ fill: "var(--scene-pine-near)" }}>
          <path d="M1414 310 L1320 495 L1508 495 Z" />
          <path d="M1414 425 L1296 645 L1532 645 Z" />
          <path d="M1414 550 L1274 850 L1554 850 Z" />
        </g>

        {/* Soft foreground ridge */}
        <path
          d="M0 832 Q460 790 920 826 T1440 812 L1440 900 L0 900 Z"
          style={{ fill: "var(--scene-ridge-front)" }}
        />
      </svg>
    </div>
  );
}
