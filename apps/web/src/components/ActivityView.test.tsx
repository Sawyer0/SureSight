// Acceptance reference: openspec/changes/pivot-ring-alexa-camera-health/specs/camera-status-dashboard/spec.md.
import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import { ActivityView } from "@/components/ActivityView";

vi.mock("@/lib/api", () => ({ api: {
  homeStatus: vi.fn(), dashboardActivity: vi.fn(),
} }));

const apiMocks = vi.mocked(api);

describe("account-holder activity views", () => {
  afterEach(() => vi.resetAllMocks());

  it("separates delivered alerts and recoveries from app-only camera checks", async () => {
    apiMocks.homeStatus.mockResolvedValue({
      homeId: "00000000-0000-4000-8000-000000000001", timezone: "UTC",
      name: "Ring Home",
      ring: { status: "active" }, packageWaiting: { enabled: true, status: "waiting" },
    });
    apiMocks.dashboardActivity.mockResolvedValue({
      alerts: [{
        event_id: "00000000-0000-4000-8000-000000000002", condition: "camera_offline",
        transition: "opened", camera_name: "Driveway", message: "Driveway is offline.",
        delivered_at: "2026-12-13T12:00:00Z", channel: "push",
      }, {
        event_id: "00000000-0000-4000-8000-000000000003", condition: "camera_offline",
        transition: "recovered", camera_name: "Driveway", message: "Driveway is back online.",
        delivered_at: "2026-12-13T12:15:00Z", channel: "email",
      }],
      coverage_checks: [{ camera_name: "Driveway", outcome: "clear", checked_at: "2026-12-13T12:10:00Z" }],
    });

    render(<ActivityView />);

    expect(await screen.findByText("Driveway: Driveway is offline.")).toBeVisible();
    expect(screen.getByText(/Recovery sent/)).toBeVisible();
    expect(screen.getByText("Driveway: clear")).toBeVisible();
    expect(screen.getByText(/not sent to Alexa or announced/)).toBeVisible();
  });
});
