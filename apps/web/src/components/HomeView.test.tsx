import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { HomeView } from "@/components/HomeView";

const apiMocks = vi.hoisted(() => ({
  homeStatus: vi.fn(), me: vi.fn(), packageCameras: vi.fn(), cameraDashboard: vi.fn(),
  refreshCameraSnapshot: vi.fn(), cameraLiveTicket: vi.fn(), httpStatus: vi.fn(),
}));
vi.mock("@/lib/api", () => ({ api: apiMocks }));
vi.mock("@/components/VirtualSensorConsent", () => ({ VirtualSensorConsent: () => null }));
vi.mock("@/components/PackageWatchSetup", () => ({ PackageWatchSetup: () => null }));
vi.mock("@/components/LiveCameraView", () => ({
  LiveCameraView: ({ ticket }: { ticket: string }) => <video aria-label="Single camera live stream" data-ticket={ticket} />,
}));

describe("HomeView", () => {
  afterEach(() => { vi.restoreAllMocks(); vi.clearAllMocks(); vi.useRealTimers(); });
  it("shows Ring and package status without check-in or emergency surfaces (single-holder-home-account)", async () => {
    apiMocks.homeStatus.mockResolvedValue({
      homeId: "4c0e73c9-d714-4cca-8179-d4df8c039338",
      timezone: "America/New_York", ring: { status: "active" },
      packageWaiting: { enabled: false, status: "disabled" },
    });
    apiMocks.me.mockResolvedValue({
      memberships: [{ home_id: "4c0e73c9-d714-4cca-8179-d4df8c039338", member_id: "6c0e73c9-d714-4cca-8179-d4df8c039338", role: "holder", is_person_at_home: false }],
    });
    apiMocks.packageCameras.mockResolvedValue({ cameras: [] });
    apiMocks.cameraDashboard.mockResolvedValue({ cameras: [] });
    render(<HomeView />);
    expect(await screen.findByText("Connected")).toHaveAttribute("role", "status");
    expect(screen.queryByText(/check-in|emergency|circle/i)).not.toBeInTheDocument();
  });

  it("keeps the home screen free of live video and automatic snapshot polling (OpenSpec pivot-ring-alexa-camera-health: Main screen is a snapshot status grid)", async () => {
    vi.useFakeTimers();
    apiMocks.homeStatus.mockResolvedValue({
      homeId: "4c0e73c9-d714-4cca-8179-d4df8c039338",
      timezone: "America/New_York", ring: { status: "active" },
      packageWaiting: { enabled: false, status: "disabled" },
    });
    apiMocks.me.mockResolvedValue({
      memberships: [{ home_id: "4c0e73c9-d714-4cca-8179-d4df8c039338", member_id: "6c0e73c9-d714-4cca-8179-d4df8c039338", role: "holder", is_person_at_home: false }],
    });
    apiMocks.packageCameras.mockResolvedValue({ cameras: [] });
    apiMocks.cameraDashboard.mockResolvedValue({ cameras: [] });
    const view = render(<HomeView />);

    await act(async () => { await Promise.resolve(); });
    expect(view.container.querySelector("video")).toBeNull();
    await act(async () => { await vi.advanceTimersByTimeAsync(5 * 60 * 1000); });
    expect(apiMocks.homeStatus).toHaveBeenCalledTimes(1);
  });

  it("shows one camera snapshot and starts one browser live view only after Live is pressed", async () => {
    apiMocks.homeStatus.mockResolvedValue({
      homeId: "4c0e73c9-d714-4cca-8179-d4df8c039338", timezone: "America/New_York",
      ring: { status: "active" }, packageWaiting: { enabled: false, status: "disabled" },
    });
    apiMocks.cameraDashboard.mockResolvedValue({ cameras: [{
      deviceId: "6c0e73c9-d714-4cca-8179-d4df8c039338", name: "Front door",
      status: "online", online: true, powerSource: "battery",
      snapshotUrl: "https://media.example/snapshot.jpg?short-lived",
      snapshotCapturedAt: "2026-12-13T16:00:00Z",
    }] });
    apiMocks.refreshCameraSnapshot.mockResolvedValue({
      deviceId: "6c0e73c9-d714-4cca-8179-d4df8c039338", name: "Front door",
      status: "online", online: true, powerSource: "battery",
      snapshotUrl: "https://media.example/new-snapshot.jpg?short-lived",
      snapshotCapturedAt: "2026-12-13T16:00:00Z",
    });
    apiMocks.cameraLiveTicket.mockResolvedValue({ ticket: "one-camera-ticket" });
    render(<HomeView />);

    fireEvent.click(await screen.findByRole("button", { name: /Front door/ }));
    expect(apiMocks.refreshCameraSnapshot).toHaveBeenCalledWith(
      "4c0e73c9-d714-4cca-8179-d4df8c039338",
      "6c0e73c9-d714-4cca-8179-d4df8c039338",
    );
    expect(await screen.findByText(/Snapshot captured/)).toBeInTheDocument();
    expect(screen.getByText(/Live views appear in your Ring history/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Single camera live stream")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Live" }));
    expect(await screen.findByLabelText("Single camera live stream")).toHaveAttribute("data-ticket", "one-camera-ticket");
    expect(apiMocks.cameraLiveTicket).toHaveBeenCalledWith(
      "4c0e73c9-d714-4cca-8179-d4df8c039338",
      "6c0e73c9-d714-4cca-8179-d4df8c039338",
    );
  });

  it("shows a 503 from Ring as offline while retaining the snapshot", async () => {
    apiMocks.homeStatus.mockResolvedValue({
      homeId: "4c0e73c9-d714-4cca-8179-d4df8c039338", timezone: "America/New_York",
      ring: { status: "active" }, packageWaiting: { enabled: false, status: "disabled" },
    });
    apiMocks.cameraDashboard.mockResolvedValue({ cameras: [{
      deviceId: "6c0e73c9-d714-4cca-8179-d4df8c039338", name: "Front door",
      status: "online", online: true, powerSource: "wired",
      snapshotUrl: "https://media.example/snapshot.jpg?short-lived",
      snapshotCapturedAt: "2026-12-13T16:00:00Z",
    }] });
    apiMocks.refreshCameraSnapshot.mockResolvedValue({
      deviceId: "6c0e73c9-d714-4cca-8179-d4df8c039338", name: "Front door",
      status: "online", online: true, powerSource: "wired",
      snapshotUrl: "https://media.example/new-snapshot.jpg?short-lived",
      snapshotCapturedAt: "2026-12-13T16:00:00Z",
    });
    apiMocks.cameraLiveTicket.mockRejectedValue(new Error("offline"));
    apiMocks.httpStatus.mockReturnValue(503);
    render(<HomeView />);
    fireEvent.click(await screen.findByRole("button", { name: /Front door/ }));
    fireEvent.click(screen.getByRole("button", { name: "Live" }));
    expect(await screen.findByText("This camera is offline. Here is the latest snapshot.")).toBeInTheDocument();
    expect(screen.getAllByText("Offline")).toHaveLength(2);
    expect(screen.getByRole("img", { name: "Front door latest snapshot" })).toBeInTheDocument();
  });
});
