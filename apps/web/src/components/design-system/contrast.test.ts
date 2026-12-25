import { describe, expect, it } from "vitest";
import { palette } from "@/shared/design-tokens";
import {
  buildThemeCssVars,
  contrastRatio,
  formatContrastRatio,
  hexToRgbTuple,
  relativeLuminance,
} from "./contrast";

describe("design-system contrast helper", () => {
  it("converts valid 6-digit hex colors to space-separated RGB tuples", () => {
    expect(hexToRgbTuple("#F8F7F4")).toBe("248 247 244");
    expect(hexToRgbTuple("#15171c")).toBe("21 23 28");
  });

  it("rejects malformed hex colors loudly", () => {
    expect(() => hexToRgbTuple("#fff")).toThrow(/hex/i);
    expect(() => hexToRgbTuple("not-a-color")).toThrow(/hex/i);
  });

  it("computes WCAG 2.2 relative luminance and contrast ratios", () => {
    expect(relativeLuminance("#000000")).toBeCloseTo(0, 5);
    expect(relativeLuminance("#FFFFFF")).toBeCloseTo(1, 5);
    expect(contrastRatio("#000000", "#FFFFFF")).toBeCloseTo(21, 2);
    expect(contrastRatio("#FFFFFF", "#FFFFFF")).toBeCloseTo(1, 2);
    expect(formatContrastRatio(14.784)).toBe("14.78:1");
  });

  it("verifies WCAG AA >= 4.5:1 on core text pairs in both themes", () => {
    for (const mode of ["light", "dark"] as const) {
      const colors = palette[mode];
      expect(contrastRatio(colors.ink, colors.bg)).toBeGreaterThanOrEqual(4.5);
      expect(contrastRatio(colors.inkMuted, colors.bg)).toBeGreaterThanOrEqual(4.5);
      expect(contrastRatio(colors.ink, colors.surface)).toBeGreaterThanOrEqual(4.5);
      expect(contrastRatio(colors.accentInk, colors.accent)).toBeGreaterThanOrEqual(4.5);
      expect(contrastRatio(colors.statusOk, colors.statusOkSoft)).toBeGreaterThanOrEqual(4.5);
      expect(contrastRatio(colors.statusWarn, colors.statusWarnSoft)).toBeGreaterThanOrEqual(4.5);
      expect(contrastRatio(colors.statusDanger, colors.statusDangerSoft)).toBeGreaterThanOrEqual(4.5);
    }
  });

  it("builds scoped CSS variables and RGB channels matching globals.css", () => {
    const lightVars = buildThemeCssVars("light") as Record<string, string>;
    expect(lightVars.colorScheme).toBe("light");
    expect(lightVars["--bg"]).toBe("#F8F7F4");
    expect(lightVars["--bg-rgb"]).toBe("248 247 244");
    expect(lightVars["--surface"]).toBe("#FFFFFF");
    expect(lightVars["--surface-rgb"]).toBe("255 255 255");
    expect(lightVars["--shadow-card"]).toBeTruthy();

    const darkVars = buildThemeCssVars("dark") as Record<string, string>;
    expect(darkVars.colorScheme).toBe("dark");
    expect(darkVars["--bg"]).toBe("#15171C");
    expect(darkVars["--bg-rgb"]).toBe("21 23 28");
    expect(darkVars["--surface"]).toBe("#1D2027");
    expect(darkVars["--surface-rgb"]).toBe("29 32 39");
    expect(darkVars["--shadow-nav"]).toBeTruthy();
  });
});
