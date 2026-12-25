import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { ICON_NAMES, MASCOT_POSES, ROUTE_SEO_MATRIX, DRIFT_ITEMS } from "./catalog";
import { DesignSystemSheet } from "./DesignSystemSheet";

describe("DesignSystemSheet", () => {
  afterEach(() => cleanup());
  it("renders main heading, local-only badge, and side-by-side light/dark specimens", () => {
    const { container } = render(<DesignSystemSheet />);
    expect(
      screen.getByRole("heading", { level: 1, name: "SureSight Design System" }),
    ).toBeInTheDocument();
    expect(screen.getByText(/local dev only/i)).toBeInTheDocument();
    expect(container.querySelectorAll('[data-theme-specimen="light"]').length).toBeGreaterThanOrEqual(4);
    expect(container.querySelectorAll('[data-theme-specimen="dark"]').length).toBeGreaterThanOrEqual(4);
  });

  it("lists all 26 icons and both seasonal sets of 7 Pip poses", () => {
    const { container } = render(<DesignSystemSheet />);
    expect(ICON_NAMES).toHaveLength(26);
    const iconsSection = screen.getByRole("region", { name: "Icons" });
    for (const iconName of ICON_NAMES) {
      expect(within(iconsSection).getByText(iconName)).toBeInTheDocument();
    }

    expect(MASCOT_POSES).toHaveLength(7);
    const neutralImgs = container.querySelectorAll('img[src^="/mascot/neutral/pip-"]');
    const holidayImgs = container.querySelectorAll('img[src^="/mascot/holiday/pip-"]');
    expect(neutralImgs.length).toBeGreaterThanOrEqual(7);
    expect(holidayImgs.length).toBeGreaterThanOrEqual(7);
  });

  it("renders buttons, badges, alerts, form controls, loading/empty states, nav routes, and drift items", () => {
    render(<DesignSystemSheet />);
    expect(screen.getAllByRole("button", { name: "Primary" }).length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByRole("button", { name: "Secondary" }).length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByRole("button", { name: "Danger" }).length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByRole("button", { name: "Ghost" }).length).toBeGreaterThanOrEqual(2);
    expect(screen.getByRole("group", { name: "Appearance" })).toBeInTheDocument();
    expect(screen.getAllByRole("checkbox", { name: /front door/i })).toHaveLength(2);
    expect(screen.getAllByText(/noindex, nofollow/i).length).toBeGreaterThanOrEqual(ROUTE_SEO_MATRIX.filter((r) => r.targetRobots === "noindex, nofollow").length);

    const driftSection = screen.getByRole("region", { name: /verified drift/i });
    for (const item of DRIFT_ITEMS) {
      expect(within(driftSection).getByText(item.title)).toBeInTheDocument();
    }

    // Generic camera copy rule: "Ring" must appear only inside the explicit drift inventory
    const cloned = document.body.cloneNode(true) as HTMLElement;
    cloned.querySelector("#drift")?.remove();
    expect(cloned.textContent ?? "").not.toMatch(/\bRing\b/);
  });
});
