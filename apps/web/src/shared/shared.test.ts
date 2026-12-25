import { describe, expect, it } from "vitest";
import { getMascotAssetSrc, resolveMascotSeason } from "@/shared/mascot-season";
import { formatInHomeTimezone } from "@/shared/format";
import { getCameraStatusPresentation, getPackageStatusPresentation } from "@/shared/status";
import { readStoredTheme, setStoredTheme, THEME_STORAGE_KEY } from "@/lib/theme";

describe("shared portable modules", () => {
  it("resolves holiday season in December and January UTC and neutral otherwise", () => {
    expect(resolveMascotSeason(new Date("2026-12-25T00:00:00Z")).id).toBe("holiday");
    expect(resolveMascotSeason(new Date("2026-01-31T23:59:59Z")).id).toBe("holiday");
    expect(resolveMascotSeason(new Date("2026-02-01T00:00:00Z")).id).toBe("neutral");
    expect(resolveMascotSeason(new Date("2026-11-30T23:59:59Z")).id).toBe("neutral");
    expect(getMascotAssetSrc("lost", resolveMascotSeason(new Date("2026-06-15T00:00:00Z")))).toBe(
      "/mascot/neutral/pip-lost.png",
    );
  });

  it("formats timestamps in the supplied home timezone", () => {
    const formatted = formatInHomeTimezone("2026-12-25T15:30:00Z", "America/New_York");
    expect(formatted).toContain("10:30");
  });

  it("maps camera and package states to expected tones and poses", () => {
    expect(getCameraStatusPresentation("online", false).tone).toBe("ok");
    expect(getCameraStatusPresentation("needs_light", false).tone).toBe("warn");
    expect(getCameraStatusPresentation("offline", false).tone).toBe("danger");
    expect(getPackageStatusPresentation("waiting").tone).toBe("warn");
    expect(getPackageStatusPresentation("clear").tone).toBe("ok");
  });

  it("persists and normalizes theme preferences", () => {
    window.localStorage.setItem(THEME_STORAGE_KEY, "sepia");
    expect(readStoredTheme()).toBe("system");
    setStoredTheme("dark");
    expect(readStoredTheme()).toBe("dark");
    setStoredTheme("system");
    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBeNull();
  });
});
