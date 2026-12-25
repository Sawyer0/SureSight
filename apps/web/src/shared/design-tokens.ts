export const palette = {
  light: {
    bg: "#FAF8F5",
    surface: "#FFFFFF",
    surfaceSubtle: "#F2EFEA",
    line: "#E4DFD6",
    ink: "#1C2422",
    inkMuted: "#5A6360",
    accent: "#7C334F",
    accentSoft: "#F6EBF0",
    accentInk: "#FFFFFF",
    statusOk: "#1C7C54",
    statusOkSoft: "#E4F4EC",
    statusWarn: "#A85414",
    statusWarnSoft: "#FDF0E4",
    statusDanger: "#AD3434",
    statusDangerSoft: "#FBEAEA",
    focusRing: "#7C334F",
  },
  dark: {
    bg: "#121413",
    surface: "#1B1E1D",
    surfaceSubtle: "#232726",
    line: "#2F3533",
    ink: "#F3F1EC",
    inkMuted: "#A4ABA8",
    accent: "#DE8CA8",
    accentSoft: "#301B24",
    accentInk: "#1F0B13",
    statusOk: "#4CD096",
    statusOkSoft: "#132E22",
    statusWarn: "#F0A45A",
    statusWarnSoft: "#332314",
    statusDanger: "#F27C7C",
    statusDangerSoft: "#361919",
    focusRing: "#E9A4BC",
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
