import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LiveCameraView } from "@/components/LiveCameraView";

const startLiveSession = vi.hoisted(() => vi.fn());
const stopLiveSession = vi.hoisted(() => vi.fn());
const httpStatus = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({ api: { startLiveSession, stopLiveSession, httpStatus } }));

class FailedPeerConnection extends EventTarget {
  iceGatheringState = "complete";
  connectionState = "new";
  localDescription: RTCSessionDescription | null = null;
  ontrack: ((event: RTCTrackEvent) => void) | null = null;
  onconnectionstatechange: (() => void) | null = null;
  addTransceiver = vi.fn();
  createOffer = vi.fn(async () => ({ type: "offer" as const, sdp: "video offer" }));
  setLocalDescription = vi.fn(async (description: RTCSessionDescriptionInit) => {
    this.localDescription = description as RTCSessionDescription;
  });
  setRemoteDescription = vi.fn(async (): Promise<void> => {});
  close = vi.fn();
}

class ConnectionFailurePeer extends FailedPeerConnection {
  override connectionState = "failed";
  override setRemoteDescription = vi.fn(async (): Promise<void> => {
    this.onconnectionstatechange?.();
  });
}

class LivePeerConnection extends FailedPeerConnection {
  static active: LivePeerConnection | null = null;

  constructor() {
    super();
    LivePeerConnection.active = this;
  }

  override setRemoteDescription = vi.fn(async (): Promise<void> => {
    this.ontrack?.({ streams: [{} as MediaStream] } as unknown as RTCTrackEvent);
  });
}

class GatheringPeerConnection extends FailedPeerConnection {
  override iceGatheringState = "gathering";
  static active: GatheringPeerConnection | null = null;
  static waitingForGathering = false;

  constructor() {
    super();
    GatheringPeerConnection.active = this;
    GatheringPeerConnection.waitingForGathering = false;
  }

  override addEventListener(
    type: string,
    callback: EventListenerOrEventListenerObject | null,
    options?: boolean | AddEventListenerOptions,
  ): void {
    super.addEventListener(type, callback, options);
    if (type === "icegatheringstatechange") GatheringPeerConnection.waitingForGathering = true;
  }
}

function ticketWithSnapshot(snapshotUrl: string): string {
  const payload = btoa(JSON.stringify({ snapshot_url: snapshotUrl }))
    .replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");
  return `header.${payload}.signature`;
}

describe("LiveCameraView (OpenSpec camera-state-routine-triggers 4.3)", () => {
  afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.clearAllMocks(); });
  it("shows the signed snapshot after live setup fails", async () => {
    vi.stubGlobal("RTCPeerConnection", FailedPeerConnection);
    startLiveSession.mockRejectedValue(new Error("live setup failed"));
    render(<LiveCameraView ticket={ticketWithSnapshot("https://suresight-media.s3.us-east-1.amazonaws.com/snapshot?sig=short-lived")} />);
    expect(await screen.findByRole("img", { name: "Latest camera snapshot" })).toHaveAttribute(
      "src", "https://suresight-media.s3.us-east-1.amazonaws.com/snapshot?sig=short-lived",
    );
  });

  it("shows a Ring 503 as offline and preserves the latest snapshot", async () => {
    vi.stubGlobal("RTCPeerConnection", FailedPeerConnection);
    startLiveSession.mockRejectedValue(new Error("Ring returned 503"));
    httpStatus.mockReturnValue(503);
    const onOffline = vi.fn();
    render(<LiveCameraView ticket={ticketWithSnapshot("https://suresight-media.s3.us-east-1.amazonaws.com/snapshot?sig=short-lived")} onOffline={onOffline} />);
    expect(await screen.findByText("This camera is offline. Here is the latest snapshot.")).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "Latest camera snapshot" })).toBeInTheDocument();
    expect(onOffline).toHaveBeenCalledOnce();
  });

  it("does not render a snapshot URL that is not HTTPS", async () => {
    vi.stubGlobal("RTCPeerConnection", FailedPeerConnection);
    startLiveSession.mockRejectedValue(new Error("live setup failed"));
    render(<LiveCameraView ticket={ticketWithSnapshot("http://suresight-media.s3.us-east-1.amazonaws.com/snapshot")} />);
    expect(await screen.findByText(/latest snapshot is still available/)).toBeInTheDocument();
    expect(screen.queryByRole("img")).not.toBeInTheDocument();
  });

  it("does not render a snapshot from an external origin", async () => {
    vi.stubGlobal("RTCPeerConnection", FailedPeerConnection);
    startLiveSession.mockRejectedValue(new Error("live setup failed"));
    render(<LiveCameraView ticket={ticketWithSnapshot("https://attacker.example/snapshot")} />);
    expect(await screen.findByText(/latest snapshot is still available/)).toBeInTheDocument();
    expect(screen.queryByRole("img")).not.toBeInTheDocument();
  });

  it("shows the snapshot and closes Ring when the connection fails before video starts", async () => {
    vi.stubGlobal("RTCPeerConnection", ConnectionFailurePeer);
    startLiveSession.mockResolvedValue({ session_id: "camera-session", answer_sdp: "answer", expires_in_seconds: 30 });
    render(<LiveCameraView ticket={ticketWithSnapshot("https://suresight-media.s3.us-east-1.amazonaws.com/snapshot")} />);
    expect(await screen.findByRole("img", { name: "Latest camera snapshot" })).toBeInTheDocument();
    await waitFor(() => expect(stopLiveSession).toHaveBeenCalledWith("camera-session"));
  });

  it("cancels ICE gathering on unmount without consuming the single-use ticket", async () => {
    vi.stubGlobal("RTCPeerConnection", GatheringPeerConnection);
    const view = render(<LiveCameraView ticket="header.payload.signature" />);
    await waitFor(() => expect(GatheringPeerConnection.waitingForGathering).toBe(true));
    const peer = GatheringPeerConnection.active;
    view.unmount();
    await waitFor(() => expect(peer?.close).toHaveBeenCalled());
    expect(startLiveSession).not.toHaveBeenCalled();
  });

  it("draws normalized crop coordinates over a live camera frame", async () => {
    const cropChange = vi.fn();
    vi.stubGlobal("RTCPeerConnection", LivePeerConnection);
    Object.defineProperty(HTMLVideoElement.prototype, "srcObject", {
      configurable: true,
      set: () => undefined,
    });
    startLiveSession.mockResolvedValue({ session_id: "camera-session", answer_sdp: "answer", expires_in_seconds: 30 });
    render(<LiveCameraView ticket="header.payload.signature" cropSelection={{ bbox: null, onChange: cropChange }} />);
    await waitFor(() => expect(LivePeerConnection.active?.setRemoteDescription).toHaveBeenCalled());
    await waitFor(() => {
      expect(screen.getByLabelText("Live camera video").parentElement?.querySelector("[aria-hidden='true']")).not.toBeNull();
    });
    const overlay = screen.getByLabelText("Live camera video").parentElement?.querySelector("[aria-hidden='true']");
    if (!(overlay instanceof HTMLElement)) throw new Error("Crop selection overlay was not rendered");
    vi.spyOn(overlay, "getBoundingClientRect").mockReturnValue({
      x: 0, y: 0, left: 0, top: 0, right: 100, bottom: 100, width: 100, height: 100, toJSON: () => ({}),
    } as DOMRect);
    Object.defineProperty(overlay, "setPointerCapture", { value: vi.fn(), configurable: true });
    Object.defineProperty(overlay, "hasPointerCapture", { value: () => true, configurable: true });
    Object.defineProperty(overlay, "releasePointerCapture", { value: vi.fn(), configurable: true });
    fireEvent.pointerDown(overlay, { pointerId: 1, clientX: 10, clientY: 20 });
    fireEvent.pointerMove(overlay, { pointerId: 1, clientX: 70, clientY: 80 });
    fireEvent.pointerUp(overlay, { pointerId: 1, clientX: 70, clientY: 80 });
    expect(cropChange).toHaveBeenLastCalledWith([0.1, 0.2, 0.7, 0.8]);
  });
});
