import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { HomeView } from "@/components/HomeView";

const apiMocks = vi.hoisted(() => ({ homeStatus: vi.fn(), me: vi.fn(), packageCameras: vi.fn(), httpStatus: vi.fn() }));
vi.mock("@/lib/api", () => ({ api: apiMocks }));

describe("HomeView", () => {
  afterEach(() => { vi.clearAllMocks(); });
  it("announces check-in and Ring status with readable labels", async () => {
    apiMocks.homeStatus.mockResolvedValue({
      homeId: "4c0e73c9-d714-4cca-8179-d4df8c039338",
      timezone: "America/New_York", checkin: { status: "okay", scheduledFor: "2026-12-09T14:00:00Z" },
      emergency: { active: false }, ring: { status: "active" },
      packageWaiting: { enabled: false, status: "disabled" },
    });
    apiMocks.me.mockResolvedValue({
      memberships: [{ home_id: "4c0e73c9-d714-4cca-8179-d4df8c039338", member_id: "6c0e73c9-d714-4cca-8179-d4df8c039338", role: "holder", is_person_at_home: false }],
    });
    apiMocks.packageCameras.mockResolvedValue({ cameras: [] });
    render(<HomeView />);
    expect(await screen.findByText("Okay")).toHaveAttribute("role", "status");
    expect(screen.getByText("Connected")).toHaveAttribute("role", "status");
    expect(screen.getByText(/America\/New_York/)).toBeInTheDocument();
  });
});
