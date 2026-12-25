import type { ThemeMode } from "@/shared/design-tokens";

export const THEME_STORAGE_KEY = "suresight-color-scheme";
export const THEME_CHANGE_EVENT = "suresight:theme-changed";

export const THEME_INIT_SCRIPT = `(function(){try{var v=localStorage.getItem("${THEME_STORAGE_KEY}");var c=v==="light"||v==="dark"?v:"light dark";var m=document.querySelector('meta[name="color-scheme"]');if(m){m.setAttribute("content",c);}}catch(e){}})();`;

function toMetaContent(mode: ThemeMode): "light dark" | "light" | "dark" {
  return mode === "light" || mode === "dark" ? mode : "light dark";
}

export function readStoredTheme(): ThemeMode {
  if (typeof window === "undefined") return "system";
  try {
    const value = window.localStorage.getItem(THEME_STORAGE_KEY);
    return value === "light" || value === "dark" ? value : "system";
  } catch {
    return "system";
  }
}

export function applyThemeMeta(mode: ThemeMode): void {
  if (typeof document === "undefined") return;
  const meta = document.querySelector('meta[name="color-scheme"]');
  if (meta !== null) meta.setAttribute("content", toMetaContent(mode));
}

export function setStoredTheme(mode: ThemeMode): void {
  try {
    if (mode === "system") window.localStorage.removeItem(THEME_STORAGE_KEY);
    else window.localStorage.setItem(THEME_STORAGE_KEY, mode);
  } catch {
    // Theme still applies for the current session when storage is blocked.
  }
  applyThemeMeta(mode);
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event(THEME_CHANGE_EVENT));
  }
}

export function getSystemPrefersDark(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return false;
  return window.matchMedia("(prefers-color-scheme: dark)").matches;
}
