import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { AmbientBackdrop } from "@/components/shell/AmbientBackdrop";
import { THEME_STORAGE_KEY } from "@/lib/theme";

describe("AmbientBackdrop sky toggle", () => {
  beforeEach(() => {
    window.localStorage.clear();
    let meta = document.querySelector('meta[name="color-scheme"]');
    if (meta === null) {
      meta = document.createElement("meta");
      meta.setAttribute("name", "color-scheme");
      document.head.appendChild(meta);
    }
    meta.setAttribute("content", "light dark");
  });

  afterEach(() => {
    window.localStorage.clear();
  });

  it("toggles between light and dark mode when clicking the sun/moon", () => {
    render(<AmbientBackdrop />);

    const toDark = screen.getByRole("button", { name: "Switch to dark mode" });
    fireEvent.click(toDark);

    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBe("dark");
    expect(document.querySelector('meta[name="color-scheme"]')?.getAttribute("content")).toBe("dark");

    const toLight = screen.getByRole("button", { name: "Switch to light mode" });
    fireEvent.click(toLight);

    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBe("light");
    expect(document.querySelector('meta[name="color-scheme"]')?.getAttribute("content")).toBe("light");
  });
});
