export const palette = {
  light: {
    bg: "#F8F7F4",
    surface: "#FFFFFF",
    surfaceSubtle: "#EFECE6",
    line: "#E3DFD7",
    ink: "#1E222B",
    inkMuted: "#596070",
    accent: "#3B4D7A",
    accentSoft: "#EAEEF7",
    accentInk: "#FFFFFF",
    statusOk: "#1C7C54",
    statusOkSoft: "#E4F4EC",
    statusWarn: "#A85414",
    statusWarnSoft: "#FDF0E4",
    statusDanger: "#AD3434",
    statusDangerSoft: "#FBEAEA",
    focusRing: "#3B4D7A",
  },
  dark: {
    bg: "#15171C",
    surface: "#1D2027",
    surfaceSubtle: "#262A34",
    line: "#333845",
    ink: "#F2F0EB",
    inkMuted: "#A7ACBA",
    accent: "#9BB2E8",
    accentSoft: "#202738",
    accentInk: "#111520",
    statusOk: "#4CD096",
    statusOkSoft: "#132E22",
    statusWarn: "#F0A45A",
    statusWarnSoft: "#332314",
    statusDanger: "#F27C7C",
    statusDangerSoft: "#361919",
    focusRing: "#B2C5F0",
  },
} as const;

export const radii = {
  card: 20,
  control: 12,
  pill: 9999,
} as const;

export const spacing = {
  unit: 4,
  touchMin: 48,
} as const;

export const motion = {
  durationMs: 180,
  pressDurationMs: 120,
  easeOut: "cubic-bezier(0.23, 1, 0.32, 1)",
  pressScale: 0.97,
} as const;

export type ThemeMode = "system" | "light" | "dark";
export type StatusTone = "ok" | "warn" | "danger" | "accent" | "neutral";
