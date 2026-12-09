import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { HomeView } from "@/components/HomeView";

const homeStatus = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({ api: { homeStatus } }));

describe("HomeView", () => {
  afterEach(() => { vi.clearAllMocks(); });
  it("announces check-in and Ring status with readable labels", async () => {
    homeStatus.mockResolvedValue({
      timezone: "America/New_York", checkin: { status: "okay", scheduledFor: "2026-12-09T14:00:00Z" },
      emergency: { active: false }, ring: { status: "active" },
    });
    render(<HomeView />);
    expect(await screen.findByText("Okay")).toHaveAttribute("role", "status");
    expect(screen.getByText("Connected")).toHaveAttribute("role", "status");
    expect(screen.getByText(/America\/New_York/)).toBeInTheDocument();
  });
});
