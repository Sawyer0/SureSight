import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { HomeView } from "@/components/HomeView";

const apiMocks = vi.hoisted(() => ({
  homeStatus: vi.fn(), me: vi.fn(), packageCameras: vi.fn(), cameraDashboard: vi.fn(),
  refreshCameraSnapshot: vi.fn(), cameraLiveTicket: vi.fn(), acceptCameraView: vi.fn(), httpStatus: vi.fn(),
  updateHomeName: vi.fn(),
}));
const routerMocks = vi.hoisted(() => ({ replace: vi.fn() }));
vi.mock("next/navigation", () => ({ useRouter: () => routerMocks }));
vi.mock("@/lib/api", () => ({ api: apiMocks }));
vi.mock("@/components/VirtualSensorConsent", () => ({ VirtualSensorConsent: () => null }));
vi.mock("@/components/LiveCameraView", () => ({
  LiveCameraView: ({ ticket }: { ticket: string }) => <video aria-label="Single camera live stream" data-ticket={ticket} />,
}));

describe("HomeView", () => {
  afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.clearAllMocks(); vi.useRealTimers(); });
  it("shows Ring and package status without check-in or emergency surfaces (single-holder-home-account)", async () => {
    apiMocks.homeStatus.mockResolvedValue({
      homeId: "4c0e73c9-d714-4cca-8179-d4df8c039338",
      name: "Ring Home",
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

  it("shows confirmed darkness as Needs light on the camera tile", async () => {
    apiMocks.homeStatus.mockResolvedValue({
      homeId: "4c0e73c9-d714-4cca-8179-d4df8c039338", timezone: "America/New_York",
      name: "Ring Home",
      ring: { status: "active" }, packageWaiting: { enabled: false, status: "disabled" },
    });
    apiMocks.cameraDashboard.mockResolvedValue({ cameras: [{
      deviceId: "6c0e73c9-d714-4cca-8179-d4df8c039338", name: "Front door",
      status: "needs_light", online: true, powerSource: "wired", viewChanged: false,
      snapshotUrl: null, snapshotCapturedAt: null,
    }] });
    render(<HomeView />);

    expect(await screen.findByText("Needs light")).toHaveAttribute("role", "status");
  });

  it("lets the holder save a home name", async () => {
    apiMocks.homeStatus.mockResolvedValue({
      homeId: "4c0e73c9-d714-4cca-8179-d4df8c039338", name: "Ring Home",
      timezone: "America/New_York", ring: { status: "active" },
      packageWaiting: { enabled: false, status: "disabled" },
    });
    apiMocks.cameraDashboard.mockResolvedValue({ cameras: [] });
    apiMocks.updateHomeName.mockResolvedValue({ name: "Lake House" });
    render(<HomeView />);

    const input = await screen.findByLabelText("Home name");
    fireEvent.change(input, { target: { value: "Lake House" } });
    fireEvent.click(screen.getByRole("button", { name: "Save name" }));

    await waitFor(() => expect(apiMocks.updateHomeName).toHaveBeenCalledWith(
      "4c0e73c9-d714-4cca-8179-d4df8c039338", "Lake House",
    ));
    expect(await screen.findByText("Home name saved.")).toBeInTheDocument();
  });

  it("clears a home-name save error while the holder edits the input", async () => {
    apiMocks.homeStatus.mockResolvedValue({
      homeId: "4c0e73c9-d714-4cca-8179-d4df8c039338", name: "Ring Home",
      timezone: "America/New_York", ring: { status: "active" },
      packageWaiting: { enabled: false, status: "disabled" },
    });
    apiMocks.cameraDashboard.mockResolvedValue({ cameras: [] });
    apiMocks.updateHomeName.mockRejectedValue(new Error("save failed"));
    render(<HomeView />);

    const input = await screen.findByLabelText("Home name");
    fireEvent.change(input, { target: { value: "Lake House" } });
    fireEvent.click(screen.getByRole("button", { name: "Save name" }));
    expect(await screen.findByText("We couldn’t save the home name. Please try again.")).toBeInTheDocument();
    fireEvent.change(input, { target: { value: "Lake House 2" } });
    expect(screen.queryByText("We couldn’t save the home name. Please try again.")).not.toBeInTheDocument();
  });

  it("refreshes status periodically without automatically capturing new snapshots (OpenSpec pivot-ring-alexa-camera-health: Main screen is a snapshot status grid)", async () => {
    vi.useFakeTimers();
    apiMocks.homeStatus.mockResolvedValue({
      homeId: "4c0e73c9-d714-4cca-8179-d4df8c039338",
      name: "Ring Home",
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
    expect(apiMocks.cameraDashboard).toHaveBeenCalledTimes(6);
    expect(apiMocks.refreshCameraSnapshot).not.toHaveBeenCalled();
  });

  it("keeps unchanged snapshot URLs and capture times stable during status checks", async () => {
    vi.useFakeTimers();
    const camera = {
      deviceId: "6c0e73c9-d714-4cca-8179-d4df8c039338", name: "Front door",
      status: "online" as const, online: true, powerSource: "battery" as const,
      snapshotUrl: "https://media.example/dashboard-initial.jpg?first-signature",
      snapshotCapturedAt: "2026-12-13T16:00:00Z",
    };
    apiMocks.homeStatus.mockResolvedValue({
      homeId: "4c0e73c9-d714-4cca-8179-d4df8c039338", timezone: "America/New_York",
      name: "Ring Home",
      ring: { status: "active" }, packageWaiting: { enabled: false, status: "disabled" },
    });
    apiMocks.cameraDashboard
      .mockResolvedValueOnce({ cameras: [camera] })
      .mockResolvedValueOnce({ cameras: [{
        ...camera,
        snapshotUrl: "https://media.example/dashboard-renewed.jpg?new-signature",
        snapshotCapturedAt: "2026-12-13T16:01:00Z",
      }] });
    apiMocks.refreshCameraSnapshot.mockResolvedValue({
      ...camera, snapshotUrl: "https://media.example/delivered.jpg?delivery-signature",
    });
    render(<HomeView />);

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });
    fireEvent.click(screen.getByRole("button", { name: /Front door/ }));
    await act(async () => { await Promise.resolve(); });
    const displayedImage = screen.getByRole("img", { name: "Front door latest snapshot" });
    const originalUrl = displayedImage.getAttribute("src");
    const originalCaptureTime = screen.getByText(/Snapshot captured/).textContent;
    expect(originalUrl).toBe("https://media.example/delivered.jpg?delivery-signature");

    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });

    expect(screen.getByRole("img", { name: "Front door latest snapshot" })).toHaveAttribute("src", originalUrl);
    expect(screen.getByText(/Snapshot captured/).textContent).toBe(originalCaptureTime);
    expect(apiMocks.refreshCameraSnapshot).toHaveBeenCalledTimes(1);
  });

  it("refreshes snapshots only for status changes found by status-only checks", async () => {
    vi.useFakeTimers();
    const first = {
      deviceId: "6c0e73c9-d714-4cca-8179-d4df8c039338", name: "Front door",
      status: "online" as const, online: true, powerSource: "battery" as const,
      viewChanged: false,
      snapshotUrl: "https://media.example/front.jpg?short-lived", snapshotCapturedAt: null,
    };
    const second = {
      deviceId: "7c0e73c9-d714-4cca-8179-d4df8c039338", name: "Back door",
      status: "online" as const, online: true, powerSource: "wired" as const,
      viewChanged: false,
      snapshotUrl: "https://media.example/back.jpg?short-lived", snapshotCapturedAt: null,
    };
    apiMocks.homeStatus.mockResolvedValue({
      homeId: "4c0e73c9-d714-4cca-8179-d4df8c039338", timezone: "America/New_York",
      name: "Ring Home",
      ring: { status: "active" }, packageWaiting: { enabled: false, status: "disabled" },
    });
    apiMocks.cameraDashboard
      .mockResolvedValueOnce({ cameras: [first, second] })
      .mockResolvedValueOnce({ cameras: [
        { ...first, status: "needs_attention" },
        { ...second, snapshotUrl: "https://media.example/back-new-url.jpg?short-lived" },
      ] });
    apiMocks.refreshCameraSnapshot.mockResolvedValue({
      ...first, status: "needs_attention", snapshotUrl: "https://media.example/front-new.jpg?short-lived",
    });
    render(<HomeView />);

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByRole("button", { name: /Front door/ })).toBeInTheDocument();
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });

    expect(screen.getByText("Camera status refreshed.")).toBeInTheDocument();
    expect(apiMocks.refreshCameraSnapshot).toHaveBeenCalledTimes(1);
    expect(apiMocks.refreshCameraSnapshot).toHaveBeenCalledWith(
      "4c0e73c9-d714-4cca-8179-d4df8c039338",
      first.deviceId,
    );
    expect(screen.getByAltText("Back door snapshot")).toHaveAttribute("src", second.snapshotUrl);
  });

  it("supports pull-to-refresh and announces the update accessibly", async () => {
    apiMocks.homeStatus.mockResolvedValue({
      homeId: "4c0e73c9-d714-4cca-8179-d4df8c039338", timezone: "America/New_York",
      name: "Ring Home",
      ring: { status: "active" }, packageWaiting: { enabled: false, status: "disabled" },
    });
    apiMocks.cameraDashboard.mockResolvedValue({ cameras: [] });
    render(<HomeView />);

    await waitFor(() => expect(screen.getByRole("button", { name: "Refresh status" })).not.toBeDisabled());
    const dashboard = (await screen.findByRole("heading", { name: "Camera snapshots" })).closest("article");
    if (dashboard === null) throw new Error("Camera dashboard section is missing");
    fireEvent.touchStart(dashboard, { touches: [{ clientY: 10 }] });
    fireEvent.touchEnd(dashboard, { changedTouches: [{ clientY: 100 }] });

    expect(await screen.findByText("Camera status refreshed.")).toHaveAttribute("aria-live", "polite");
    expect(apiMocks.cameraDashboard).toHaveBeenCalledTimes(2);
    expect(screen.getByRole("button", { name: "Refresh status" })).toBeInTheDocument();
  });

  it("shows one camera snapshot and starts one browser live view only after Live is pressed", async () => {
    apiMocks.homeStatus.mockResolvedValue({
      homeId: "4c0e73c9-d714-4cca-8179-d4df8c039338", timezone: "America/New_York",
      name: "Ring Home",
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
    expect(screen.getByText(/Live views appear in your camera app history/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Single camera live stream")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Live" }));
    expect(await screen.findByLabelText("Single camera live stream")).toHaveAttribute("data-ticket", "one-camera-ticket");
    expect(apiMocks.cameraLiveTicket).toHaveBeenCalledWith(
      "4c0e73c9-d714-4cca-8179-d4df8c039338",
      "6c0e73c9-d714-4cca-8179-d4df8c039338",
    );
  });

  it("lets the holder accept a changed view and shows the returned Ring frame", async () => {
    // OpenSpec camera-health-monitoring: View changes require confirmation.
    apiMocks.homeStatus.mockResolvedValue({
      homeId: "4c0e73c9-d714-4cca-8179-d4df8c039338", timezone: "America/New_York",
      name: "Ring Home",
      ring: { status: "active" }, packageWaiting: { enabled: false, status: "disabled" },
    });
    apiMocks.cameraDashboard.mockResolvedValue({ cameras: [{
      deviceId: "6c0e73c9-d714-4cca-8179-d4df8c039338", name: "Front door",
      status: "needs_attention", online: true, powerSource: "wired", viewChanged: true,
      snapshotUrl: "https://media.example/latest.jpg?short-lived",
      snapshotCapturedAt: "2026-12-13T16:00:00Z",
    }] });
    apiMocks.refreshCameraSnapshot.mockResolvedValue({
      deviceId: "6c0e73c9-d714-4cca-8179-d4df8c039338", name: "Front door",
      status: "needs_attention", online: true, powerSource: "wired", viewChanged: true,
      snapshotUrl: "https://media.example/latest.jpg?short-lived", snapshotCapturedAt: null,
    });
    apiMocks.acceptCameraView.mockResolvedValue({
      frame: new Blob(["ring-jpeg"], { type: "image/jpeg" }),
      capturedAt: "2026-12-13T16:01:00Z",
    });
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:accepted-view");
    render(<HomeView />);

    fireEvent.click(await screen.findByRole("button", { name: /Front door/ }));
    fireEvent.click(await screen.findByRole("button", { name: "This is the new view" }));

    expect(apiMocks.acceptCameraView).toHaveBeenCalledWith(
      "4c0e73c9-d714-4cca-8179-d4df8c039338",
      "6c0e73c9-d714-4cca-8179-d4df8c039338",
    );
    expect(await screen.findByAltText("Front door confirmed new view")).toHaveAttribute("src", "blob:accepted-view");
    expect(screen.getByText(/Camera view updated/)).toBeInTheDocument();
  });

  it("shows a 503 from Ring as offline while retaining the snapshot", async () => {
    apiMocks.homeStatus.mockResolvedValue({
      homeId: "4c0e73c9-d714-4cca-8179-d4df8c039338", timezone: "America/New_York",
      name: "Ring Home",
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

  it("redirects straight to /login when homeStatus returns 401", async () => {
    apiMocks.homeStatus.mockRejectedValue(new Error("unauthorized"));
    apiMocks.httpStatus.mockReturnValue(401);
    render(<HomeView />);
    await waitFor(() => expect(routerMocks.replace).toHaveBeenCalledWith("/login"));
    expect(screen.queryByText("We couldn’t load your home right now. Try again in a moment.")).not.toBeInTheDocument();
  });

  it("offers a Try again button on non-401 load failures and retries homeStatus", async () => {
    apiMocks.homeStatus
      .mockRejectedValueOnce(new Error("unavailable"))
      .mockResolvedValueOnce({
        homeId: "4c0e73c9-d714-4cca-8179-d4df8c039338",
        name: "Ring Home",
        timezone: "America/New_York",
        ring: { status: "active" },
        packageWaiting: { enabled: false, status: "disabled" },
      });
    apiMocks.cameraDashboard.mockResolvedValue({ cameras: [] });
    apiMocks.httpStatus.mockReturnValue(503);
    render(<HomeView />);
    expect(await screen.findByText("Couldn’t reach your home")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Connected")).toHaveAttribute("role", "status");
    expect(apiMocks.homeStatus).toHaveBeenCalledTimes(2);
  });
});
