"use client";

import { useEffect, useState } from "react";
import {
  THEME_CHANGE_EVENT,
  getSystemPrefersDark,
  readStoredTheme,
  setStoredTheme,
} from "@/lib/theme";
import { strings } from "@/strings";

function resolveIsDark(): boolean {
  const stored = readStoredTheme();
  if (stored === "dark") return true;
  if (stored === "light") return false;
  return getSystemPrefersDark();
}

export function AmbientBackdrop() {
  const [mounted, setMounted] = useState(false);
  const [isDark, setIsDark] = useState(false);
  const [isScrolled, setIsScrolled] = useState(false);

  useEffect(() => {
    setMounted(true);
    const sync = () => setIsDark(resolveIsDark());
    const syncScroll = () => setIsScrolled(window.scrollY > 24);
    sync();
    syncScroll();

    window.addEventListener(THEME_CHANGE_EVENT, sync);
    window.addEventListener("scroll", syncScroll, { passive: true });
    const media =
      typeof window.matchMedia === "function"
        ? window.matchMedia("(prefers-color-scheme: dark)")
        : null;
    media?.addEventListener("change", sync);
    return () => {
      window.removeEventListener(THEME_CHANGE_EVENT, sync);
      window.removeEventListener("scroll", syncScroll);
      media?.removeEventListener("change", sync);
    };
  }, []);

  function handleToggle() {
    const nextDark = !isDark;
    setIsDark(nextDark);
    setStoredTheme(nextDark ? "dark" : "light");
  }

  return (
    <>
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
              <stop
                offset="0%"
                style={{
                  stopColor: "var(--scene-moon-glow)",
                  stopOpacity: "var(--scene-moon-opacity)",
                }}
              />
              <stop offset="100%" style={{ stopColor: "var(--bg)", stopOpacity: 0 }} />
            </radialGradient>
            <radialGradient cx="56%" cy="40%" id="ss-lantern-glow" r="28%">
              <stop
                offset="0%"
                style={{
                  stopColor: "var(--scene-lantern-glow)",
                  stopOpacity: "var(--scene-lantern-opacity)",
                }}
              />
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

      {mounted && (
        <button
          aria-label={isDark ? strings.skyToggleToLight : strings.skyToggleToDark}
          className={`fixed right-4 top-4 z-20 flex h-14 w-14 items-center justify-center rounded-pill transition-[transform,opacity] duration-200 hover:scale-105 hover:opacity-100 active:scale-95 focus-visible:opacity-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focusRing focus-visible:ring-offset-2 focus-visible:ring-offset-bg motion-reduce:transition-none md:right-10 md:top-6 md:h-28 md:w-28 ${
            isScrolled ? "opacity-[0.12]" : "opacity-100"
          }`}
          data-sky-toggle="true"
          onClick={handleToggle}
          title={isDark ? strings.skyToggleToLight : strings.skyToggleToDark}
          type="button"
        >
          {isDark ? (
            <svg
              aria-hidden="true"
              className="h-12 w-12 md:h-24 md:w-24"
              viewBox="0 0 96 96"
            >
              <path
                d="M60 8 a40 40 0 1 0 28 62 a32 32 0 1 1 -28 -62 z"
                fill="#DCE5F7"
                opacity="0.72"
              />
            </svg>
          ) : (
            <svg
              aria-hidden="true"
              className="h-12 w-12 md:h-24 md:w-24"
              viewBox="0 0 96 96"
            >
              <circle cx="48" cy="48" fill="#E8BE6D" opacity="0.22" r="42" />
              <circle cx="48" cy="48" fill="#E6B85C" opacity="0.9" r="26" />
            </svg>
          )}
        </button>
      )}
    </>
  );
}
