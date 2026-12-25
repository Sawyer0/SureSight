import { afterEach, describe, expect, it, vi } from "vitest";
import { act, renderHook, waitFor } from "@testing-library/react";
import { useHomeData } from "@/hooks/useHomeData";
import type { DashboardCamera } from "@/lib/api";

const apiMocks = vi.hoisted(() => ({
  homeStatus: vi.fn(),
  cameraDashboard: vi.fn(),
  refreshCameraSnapshot: vi.fn(),
  cameraLiveTicket: vi.fn(),
  acceptCameraView: vi.fn(),
  updateHomeName: vi.fn(),
  httpStatus: vi.fn(),
}));
vi.mock("@/lib/api", () => ({ api: apiMocks }));

const camA: DashboardCamera = {
  deviceId: "cam-a",
  name: "Front Porch",
  online: true,
  powerSource: "wired",
  status: "online",
  viewChanged: true,
  snapshotUrl: null,
  snapshotCapturedAt: null,
};
const camB: DashboardCamera = {
  deviceId: "cam-b",
  name: "Backyard",
  online: true,
  powerSource: "battery",
  status: "online",
  viewChanged: false,
  snapshotUrl: null,
  snapshotCapturedAt: null,
};

describe("useHomeData", () => {
  afterEach(() => {
    vi.clearAllMocks();
  });

  it("ignores stale live tickets when switching cameras while a request is in flight", async () => {
    let resolveA!: (value: { ticket: string }) => void;
    apiMocks.homeStatus.mockResolvedValue({
      homeId: "home-1",
      name: "Ring Home",
      timezone: "America/New_York",
      ring: { status: "active" },
      packageWaiting: { enabled: false, status: "disabled" },
    });
    apiMocks.cameraDashboard.mockResolvedValue({ cameras: [camA, camB] });
    apiMocks.refreshCameraSnapshot.mockImplementation(async (_h: string, id: string) =>
      id === "cam-a" ? camA : camB,
    );
    apiMocks.cameraLiveTicket.mockImplementation(
      () =>
        new Promise<{ ticket: string }>((resolve) => {
          resolveA = resolve;
        }),
    );

    const { result } = renderHook(() => useHomeData());
    await waitFor(() => expect(result.current.cameras).toHaveLength(2));

    act(() => {
      result.current.selectCamera(camA);
    });
    act(() => {
      void result.current.startLive(camA);
    });
    act(() => {
      result.current.selectCamera(camB);
    });
    await act(async () => {
      resolveA({ ticket: "stale-ticket-a" });
      await Promise.resolve();
    });

    expect(result.current.selectedCameraId).toBe("cam-b");
    expect(result.current.liveTicket).toBeNull();
  });

  it("clears previous camera preview and error states on camera switch", async () => {
    const createObjectUrl = vi.fn(() => "blob:preview-a");
    const revokeObjectUrl = vi.fn();
    Object.defineProperty(URL, "createObjectURL", { value: createObjectUrl, configurable: true });
    Object.defineProperty(URL, "revokeObjectURL", { value: revokeObjectUrl, configurable: true });

    apiMocks.homeStatus.mockResolvedValue({
      homeId: "home-1",
      name: "Ring Home",
      timezone: "America/New_York",
      ring: { status: "active" },
      packageWaiting: { enabled: false, status: "disabled" },
    });
    apiMocks.cameraDashboard.mockResolvedValue({ cameras: [camA, camB] });
    apiMocks.refreshCameraSnapshot.mockImplementation(async (_h: string, id: string) =>
      id === "cam-a" ? camA : camB,
    );
    apiMocks.acceptCameraView.mockResolvedValue({
      frame: new Blob(["img"], { type: "image/jpeg" }),
      capturedAt: "2026-12-25T12:00:00Z",
    });

    const { result } = renderHook(() => useHomeData());
    await waitFor(() => expect(result.current.cameras).toHaveLength(2));

    act(() => {
      result.current.selectCamera(camA);
    });
    await act(async () => {
      await result.current.acceptChangedView(camA);
    });
    expect(result.current.acceptedViewPreview?.url).toBe("blob:preview-a");

    act(() => {
      result.current.selectCamera(camB);
    });
    expect(result.current.acceptedViewPreview).toBeNull();
    expect(result.current.acceptViewFailed).toBe(false);
    expect(result.current.snapshotRefreshFailed).toBe(false);
  });

  it("does not re-poll cameraDashboard when package status changes locally", async () => {
    apiMocks.homeStatus.mockResolvedValue({
      homeId: "home-1",
      name: "Ring Home",
      timezone: "America/New_York",
      ring: { status: "active" },
      packageWaiting: { enabled: true, status: "waiting" },
    });
    apiMocks.cameraDashboard.mockResolvedValue({ cameras: [] });

    const { result } = renderHook(() => useHomeData());
    await waitFor(() => expect(apiMocks.cameraDashboard).toHaveBeenCalledTimes(1));

    act(() => {
      result.current.clearPackageStatus();
    });
    await Promise.resolve();
    expect(apiMocks.cameraDashboard).toHaveBeenCalledTimes(1);
  });

  it("separates 401 auth redirect state from retryable load failures", async () => {
    apiMocks.homeStatus.mockRejectedValueOnce(new Error("unauthorized"));
    apiMocks.httpStatus.mockReturnValueOnce(401);

    const authHook = renderHook(() => useHomeData());
    await waitFor(() => expect(authHook.result.current.authRequired).toBe(true));
    expect(authHook.result.current.failed).toBe(false);
    authHook.unmount();

    apiMocks.homeStatus
      .mockRejectedValueOnce(new Error("unavailable"))
      .mockResolvedValueOnce({
        homeId: "home-1",
        name: "Ring Home",
        timezone: "America/New_York",
        ring: { status: "active" },
        packageWaiting: { enabled: false, status: "disabled" },
      });
    apiMocks.cameraDashboard.mockResolvedValue({ cameras: [] });
    apiMocks.httpStatus.mockReturnValueOnce(503);

    const retryHook = renderHook(() => useHomeData());
    await waitFor(() => expect(retryHook.result.current.failed).toBe(true));
    expect(retryHook.result.current.authRequired).toBe(false);

    act(() => {
      retryHook.result.current.retryHomeLoad();
    });
    await waitFor(() => expect(retryHook.result.current.status?.homeId).toBe("home-1"));
    expect(retryHook.result.current.failed).toBe(false);
  });
});
