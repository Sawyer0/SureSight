"use client";

import { useEffect, useState } from "react";
import type { ThemeMode } from "@/shared/design-tokens";
import {
  THEME_CHANGE_EVENT,
  THEME_STORAGE_KEY,
  applyThemeMeta,
  getSystemPrefersDark,
  readStoredTheme,
  setStoredTheme,
} from "@/lib/theme";
import { Icon, type IconName } from "@/components/ui/Icon";
import { strings } from "@/strings";

const OPTIONS: ReadonlyArray<{ mode: ThemeMode; icon: IconName }> = [
  { mode: "system", icon: "monitor" },
  { mode: "light", icon: "sun" },
  { mode: "dark", icon: "moon" },
];

export function ThemeToggle() {
  const [mode, setMode] = useState<ThemeMode>("system");
  const [systemDark, setSystemDark] = useState(false);

  useEffect(() => {
    setMode(readStoredTheme());
    const media = typeof window.matchMedia === "function"
      ? window.matchMedia("(prefers-color-scheme: dark)")
      : null;
    setSystemDark(media?.matches ?? getSystemPrefersDark());

    const handleMediaChange = (event: MediaQueryListEvent) => {
      setSystemDark(event.matches);
    };
    const handleStorage = (event: StorageEvent) => {
      if (event.key === null || event.key === THEME_STORAGE_KEY) {
        const next = readStoredTheme();
        setMode(next);
        applyThemeMeta(next);
      }
    };
    const handleLocalTheme = () => {
      setMode(readStoredTheme());
    };

    media?.addEventListener("change", handleMediaChange);
    window.addEventListener("storage", handleStorage);
    window.addEventListener(THEME_CHANGE_EVENT, handleLocalTheme);
    return () => {
      media?.removeEventListener("change", handleMediaChange);
      window.removeEventListener("storage", handleStorage);
      window.removeEventListener(THEME_CHANGE_EVENT, handleLocalTheme);
    };
  }, []);

  function selectMode(next: ThemeMode): void {
    setMode(next);
    setStoredTheme(next);
  }

  function optionLabel(optionMode: ThemeMode): string {
    if (optionMode === "system") return strings.themeSystemDetail(systemDark);
    return optionMode === "light" ? strings.themeLight : strings.themeDark;
  }

  return (
    <div
      aria-label={strings.appearanceTitle}
      className="grid grid-cols-1 gap-2 rounded-control bg-surfaceSubtle p-1 sm:grid-cols-3"
      role="group"
    >
      {OPTIONS.map((option) => {
        const active = mode === option.mode;
        return (
          <button
            key={option.mode}
            aria-pressed={active}
            className={`inline-flex min-h-touch items-center justify-center gap-2 rounded-control px-3 py-2 text-sm font-semibold transition-colors pressable ${
              active
                ? "bg-surface text-ink shadow-card"
                : "text-inkMuted hover:text-ink"
            }`}
            onClick={() => selectMode(option.mode)}
            type="button"
          >
            <Icon name={option.icon} size={18} />
            <span>{optionLabel(option.mode)}</span>
          </button>
        );
      })}
    </div>
  );
}
