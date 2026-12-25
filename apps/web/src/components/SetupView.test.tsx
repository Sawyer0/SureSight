import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { SetupView } from "@/components/SetupView";

const { api } = vi.hoisted(() => ({
  api: {
    me: vi.fn(),
    homeStatus: vi.fn(),
    cameraDashboard: vi.fn(),
  },
}));

vi.mock("@/lib/api", () => ({ api }));
vi.mock("@/components/PushNotificationsPanel", () => ({ PushNotificationsPanel: () => <section>Push permission controls</section> }));

describe("SetupView (OpenSpec pivot-ring-alexa-camera-health specs/camera-status-dashboard/spec.md — Setup links Ring and selects covered devices)", () => {
  afterEach(() => { cleanup(); vi.clearAllMocks(); });

  it("guides a verified holder through Ring, camera selection, push, Alexa, and the first camera check", async () => {
    api.me.mockResolvedValue({ user_id: "user-1", email: "holder@example.test", memberships: [{ home_id: "home-1", member_id: "member-1", role: "holder", is_person_at_home: false }] });
    api.homeStatus.mockResolvedValue({ homeId: "home-1", name: "Ring Home", timezone: "America/New_York", ring: { status: "unlinked" }, packageWaiting: { enabled: false, status: "disabled" } });
    api.cameraDashboard.mockResolvedValue({ cameras: [] });

    render(<SetupView />);

    expect(await screen.findByText("holder@example.test")).toBeVisible();
    expect(screen.getByRole("link", { name: "Connect Ring" })).toHaveAttribute("href", "/link");
    expect(screen.getByText("Only cameras covered by your Ring subscription can be selected.")).toBeVisible();
    expect(screen.getByText("Push permission controls")).toBeVisible();
    expect(screen.getByRole("heading", { name: "Optional Alexa setup" })).toBeVisible();
    expect(screen.getByText(/Alexa, ask SureSight if all my cameras are watching/)).toBeVisible();
    expect(screen.getByText("Your first snapshot and status will appear after camera selection.")).toBeVisible();
  });

  it("reflects linked cameras and the completed initial dashboard load", async () => {
    api.me.mockResolvedValue({ user_id: "user-1", email: "holder@example.test", memberships: [{ home_id: "home-1", member_id: "member-1", role: "holder", is_person_at_home: false }] });
    api.homeStatus.mockResolvedValue({ homeId: "home-1", name: "Ring Home", timezone: "America/New_York", ring: { status: "active" }, packageWaiting: { enabled: false, status: "disabled" } });
    api.cameraDashboard.mockResolvedValue({ cameras: [{ deviceId: "camera-1", name: "Driveway", status: "online", online: true, powerSource: "wired", viewChanged: false, snapshotUrl: null, snapshotCapturedAt: null }] });

    render(<SetupView />);

    expect(await screen.findByText("1 covered camera is connected.")).toBeVisible();
    expect(screen.getByText("Your dashboard has loaded the selected cameras and their current status.")).toBeVisible();
    expect(screen.getAllByText("Complete")).toHaveLength(4);
  });
});
