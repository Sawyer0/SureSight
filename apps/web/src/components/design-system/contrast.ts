import type { CSSProperties } from "react";
import { palette } from "@/shared/design-tokens";

const HEX_PATTERN = /^#([0-9a-fA-F]{2})([0-9a-fA-F]{2})([0-9a-fA-F]{2})$/;

const BUTTON_VARS = {
  light: {
    dangerBg: "#B42318",
    disabledBg: "#ECEAE4",
    disabledInk: "#8E939E",
  },
  dark: {
    dangerBg: "#C92A2A",
    disabledBg: "#22252E",
    disabledInk: "#646978",
  },
} as const;

const SHADOW_VARS = {
  light: {
    card: "0 1px 2px rgb(30 34 43 / 4%), 0 6px 20px rgb(30 34 43 / 5%)",
    nav: "0 -2px 16px rgb(30 34 43 / 6%)",
  },
  dark: {
    card: "0 1px 2px rgb(0 0 0 / 28%), 0 8px 24px rgb(0 0 0 / 22%)",
    nav: "0 -2px 18px rgb(0 0 0 / 32%)",
  },
} as const;

function parseHexChannels(hex: string): [number, number, number] {
  const match = HEX_PATTERN.exec(hex.trim());
  if (!match) {
    throw new Error(`Expected 6-digit hex color, received "${hex}".`);
  }
  const red = match[1];
  const green = match[2];
  const blue = match[3];
  if (red === undefined || green === undefined || blue === undefined) {
    throw new Error(`Expected 6-digit hex color, received "${hex}".`);
  }
  return [
    Number.parseInt(red, 16),
    Number.parseInt(green, 16),
    Number.parseInt(blue, 16),
  ];
}

export function hexToRgbTuple(hex: string): string {
  const [red, green, blue] = parseHexChannels(hex);
  return `${red} ${green} ${blue}`;
}

function linearizeChannel(channel: number): number {
  const srgb = channel / 255;
  return srgb <= 0.04045 ? srgb / 12.92 : ((srgb + 0.055) / 1.055) ** 2.4;
}

export function relativeLuminance(hex: string): number {
  const [red, green, blue] = parseHexChannels(hex);
  return (
    0.2126 * linearizeChannel(red) +
    0.7152 * linearizeChannel(green) +
    0.0722 * linearizeChannel(blue)
  );
}

export function contrastRatio(foregroundHex: string, backgroundHex: string): number {
  const lumA = relativeLuminance(foregroundHex);
  const lumB = relativeLuminance(backgroundHex);
  const lighter = Math.max(lumA, lumB);
  const darker = Math.min(lumA, lumB);
  return (lighter + 0.05) / (darker + 0.05);
}

export function formatContrastRatio(ratio: number): string {
  return `${ratio.toFixed(2)}:1`;
}

export function buildThemeCssVars(theme: "light" | "dark"): CSSProperties {
  const colors = palette[theme];
  const shadows = SHADOW_VARS[theme];
  const buttons = BUTTON_VARS[theme];
  return {
    colorScheme: theme,
    "--bg": colors.bg,
    "--bg-rgb": hexToRgbTuple(colors.bg),
    "--surface": colors.surface,
    "--surface-rgb": hexToRgbTuple(colors.surface),
    "--surface-subtle": colors.surfaceSubtle,
    "--surface-subtle-rgb": hexToRgbTuple(colors.surfaceSubtle),
    "--line": colors.line,
    "--line-rgb": hexToRgbTuple(colors.line),
    "--ink": colors.ink,
    "--ink-rgb": hexToRgbTuple(colors.ink),
    "--ink-muted": colors.inkMuted,
    "--ink-muted-rgb": hexToRgbTuple(colors.inkMuted),
    "--accent": colors.accent,
    "--accent-rgb": hexToRgbTuple(colors.accent),
    "--accent-soft": colors.accentSoft,
    "--accent-soft-rgb": hexToRgbTuple(colors.accentSoft),
    "--accent-ink": colors.accentInk,
    "--accent-ink-rgb": hexToRgbTuple(colors.accentInk),
    "--status-ok": colors.statusOk,
    "--status-ok-rgb": hexToRgbTuple(colors.statusOk),
    "--status-ok-soft": colors.statusOkSoft,
    "--status-ok-soft-rgb": hexToRgbTuple(colors.statusOkSoft),
    "--status-warn": colors.statusWarn,
    "--status-warn-rgb": hexToRgbTuple(colors.statusWarn),
    "--status-warn-soft": colors.statusWarnSoft,
    "--status-warn-soft-rgb": hexToRgbTuple(colors.statusWarnSoft),
    "--status-danger": colors.statusDanger,
    "--status-danger-rgb": hexToRgbTuple(colors.statusDanger),
    "--status-danger-soft": colors.statusDangerSoft,
    "--status-danger-soft-rgb": hexToRgbTuple(colors.statusDangerSoft),
    "--focus-ring": colors.focusRing,
    "--focus-ring-rgb": hexToRgbTuple(colors.focusRing),
    "--button-danger-bg": buttons.dangerBg,
    "--button-disabled-bg": buttons.disabledBg,
    "--button-disabled-ink": buttons.disabledInk,
    "--shadow-card": shadows.card,
    "--shadow-nav": shadows.nav,
  } as CSSProperties;
}
