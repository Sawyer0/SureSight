import { expect, test } from "@playwright/test";

const homeId = "4c0e73c9-d714-4cca-8179-d4df8c039338";
const memberId = "6c0e73c9-d714-4cca-8179-d4df8c039338";
const cameraId = "7c0e73c9-d714-4cca-8179-d4df8c039338";
const sessionId = "8c0e73c9-d714-4cca-8179-d4df8c039338";
const snapshotUrl = "https://suresight-media.s3.us-east-1.amazonaws.com/front.jpg?signature=short-lived";
const liveTicketPayload = btoa(JSON.stringify({ camera_id: cameraId, snapshot_url: snapshotUrl }))
  .replaceAll("+", "-")
  .replaceAll("/", "_")
  .replaceAll("=", "");
const liveTicket = `header.${liveTicketPayload}.signature`;

test("home dashboard opens one camera snapshot and starts only that camera live on demand", async ({ page }) => {
  await page.addInitScript(() => {
    class FakePeerConnection {
      iceGatheringState = "complete";
      connectionState = "connected";
      localDescription: RTCSessionDescriptionInit | null = null;
      ontrack: ((event: { streams: MediaStream[] }) => void) | null = null;
      onconnectionstatechange: (() => void) | null = null;
      addTransceiver(kind: string, options: RTCRtpTransceiverInit): void {
        if (kind !== "video" || options.direction !== "recvonly") throw new Error("Expected one receive-only video");
      }
      async createOffer(): Promise<RTCSessionDescriptionInit> {
        return { type: "offer", sdp: "v=0\r\ns=-\r\nt=0 0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=recvonly\r\n" };
      }
      async setLocalDescription(description: RTCSessionDescriptionInit): Promise<void> { this.localDescription = description; }
      async setRemoteDescription(): Promise<void> { this.ontrack?.({ streams: [new MediaStream()] }); }
      addEventListener(): void {}
      removeEventListener(): void {}
      close(): void {}
    }
    Object.defineProperty(window, "RTCPeerConnection", { configurable: true, value: FakePeerConnection });
  });

  await page.route("http://127.0.0.1:8001/auth/me", (route) => route.fulfill({ json: {
    user_id: memberId,
    email: "holder@example.test",
    memberships: [{ home_id: homeId, member_id: memberId, role: "holder", is_person_at_home: false }],
    phone_e164: null,
    phone_verified_at: null,
  } }));
  await page.route("http://127.0.0.1:8001/home/status", (route) => route.fulfill({ json: {
    homeId,
    timezone: "America/New_York",
    ring: { status: "active" },
    packageWaiting: { enabled: false, status: "disabled" },
  } }));
  const camera = {
    deviceId: cameraId,
    name: "Front door",
    status: "online",
    online: true,
    powerSource: "battery",
    viewChanged: false,
    snapshotUrl,
    snapshotCapturedAt: "2026-12-13T16:00:00Z",
  };
  await page.route(`http://127.0.0.1:8001/homes/${homeId}/camera-dashboard`, (route) =>
    route.fulfill({ json: { cameras: [camera] } }));
  await page.route(`http://127.0.0.1:8001/homes/${homeId}/cameras/${cameraId}/snapshot`, (route) =>
    route.fulfill({ json: camera }));
  await page.route(`http://127.0.0.1:8001/homes/${homeId}/package-watch/cameras`, (route) =>
    route.fulfill({ json: { cameras: [] } }));
  await page.route(`http://127.0.0.1:8001/homes/${homeId}/cameras/${cameraId}/live-ticket`, (route) => {
    expect(route.request().method()).toBe("POST");
    return route.fulfill({ json: { ticket: liveTicket } });
  });
  let liveStarts = 0;
  await page.route(`http://127.0.0.1:8001/v1/live/${cameraId}/sessions`, async (route) => {
    liveStarts += 1;
    expect(route.request().headers()["x-suresight-live-view-ticket"]).toBe(liveTicket);
    await route.fulfill({ json: {
      session_id: sessionId,
      answer_sdp: "v=0\r\ns=-\r\nt=0 0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n",
      expires_in_seconds: 30,
    } });
  });
  await page.route(`http://127.0.0.1:8001/v1/live/sessions/${sessionId}`, (route) => route.fulfill({ status: 204 }));

  await page.goto("/");
  await expect(page.getByRole("button", { name: /Front door/ })).toBeVisible();
  await page.getByRole("button", { name: /Front door/ }).click();
  await expect(page.getByRole("img", { name: "Front door latest snapshot" })).toHaveAttribute("src", snapshotUrl);
  await expect(page.getByText(/Snapshot captured/)).toBeVisible();
  await expect(page.getByText("Live views appear in your Ring history.")).toBeVisible();
  await expect(page.getByLabel("Single camera live stream")).toHaveCount(0);

  await page.getByRole("button", { name: "Live" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Live view ends in" })).toBeVisible();
  await expect(page.getByLabel("Live camera video")).toBeVisible();
  expect(liveStarts).toBe(1);
});
