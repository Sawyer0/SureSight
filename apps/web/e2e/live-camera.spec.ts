import { expect, test } from "@playwright/test";

const cameraId = "b46ad4a6-1f6c-4c29-b5c5-73b880317f23";
const snapshotUrl = "https://suresight-media.s3.us-east-1.amazonaws.com/snapshot.jpg?signature=short-lived";
const ticketPayload = btoa(JSON.stringify({ camera_id: cameraId, snapshot_url: snapshotUrl }))
  .replaceAll("+", "-")
  .replaceAll("/", "_")
  .replaceAll("=", "");
const ticket = `header.${ticketPayload}.signature`;
const sessionId = "d0458f49-e2ce-47a4-b2f5-aad8a3c9e6e0";

async function installPeerConnectionMock(page: import("@playwright/test").Page): Promise<void> {
  await page.addInitScript(() => {
    class FakePeerConnection {
      iceGatheringState = "complete";
      connectionState = "connected";
      localDescription: RTCSessionDescriptionInit | null = null;
      ontrack: ((event: { streams: MediaStream[] }) => void) | null = null;
      onconnectionstatechange: (() => void) | null = null;

      addTransceiver(kind: string, options: RTCRtpTransceiverInit): void {
        if (kind !== "video" || options.direction !== "recvonly") {
          throw new Error("The viewer must request video only with recvonly direction");
        }
      }

      async createOffer(): Promise<RTCSessionDescriptionInit> {
        return {
          type: "offer",
          sdp: "v=0\r\ns=-\r\nt=0 0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=recvonly\r\n",
        };
      }

      async setLocalDescription(description: RTCSessionDescriptionInit): Promise<void> {
        this.localDescription = description;
      }

      async setRemoteDescription(): Promise<void> {
        this.ontrack?.({ streams: [new MediaStream()] });
      }

      addEventListener(): void {}
      removeEventListener(): void {}
      close(): void {}
    }

    Object.defineProperty(window, "RTCPeerConnection", {
      configurable: true,
      value: FakePeerConnection,
    });
  });
}

test("Browser negotiation is proxied without Ring credentials: signed links start and stop video at phone and desktop sizes", async ({ page }) => {
  await installPeerConnectionMock(page);
  let postCount = 0;
  let deleteCount = 0;
  await page.route(`http://127.0.0.1:8001/v1/live/${cameraId}/sessions`, async (route) => {
    postCount += 1;
    expect(route.request().headers()["content-type"]).toBe("application/sdp");
    expect(route.request().headers()["x-suresight-live-view-ticket"]).toBe(ticket);
    expect(route.request().headers()["authorization"]).toBeUndefined();
    expect(route.request().postData()).toContain("m=video");
    expect(route.request().postData()).not.toContain("m=audio");
    await route.fulfill({ json: { session_id: sessionId, answer_sdp: "v=0\r\ns=-\r\nt=0 0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n", expires_in_seconds: 60 } });
  });
  await page.route(`http://127.0.0.1:8001/v1/live/sessions/${sessionId}`, async (route) => {
    deleteCount += 1;
    await route.fulfill({ status: 204 });
  });
  for (const viewport of [{ width: 390, height: 844 }, { width: 1280, height: 800 }]) {
    await page.setViewportSize(viewport);
    await page.goto(`/live/${ticket}`);
    await expect(page.getByRole("status").filter({ hasText: "Live view ends in" })).toBeVisible();
    await page.getByRole("button", { name: "Stop live view" }).click();
    await expect(page.getByText("Live view has ended.")).toBeVisible();
  }
  expect(postCount).toBe(2);
  expect(deleteCount).toBe(2);
});

test("Snapshot remains the live-view fallback when Ring refuses setup", async ({ page }) => {
  await installPeerConnectionMock(page);
  await page.route(`http://127.0.0.1:8001/v1/live/${cameraId}/sessions`, async (route) => {
    await route.fulfill({ status: 503, json: { detail: "Live viewing is unavailable" } });
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`/live/${ticket}?snapshot=${encodeURIComponent("https://attacker.example/image.jpg")}`);
  await expect(page.getByText("Live view is unavailable. Here is the latest snapshot.")).toBeVisible();
  await expect(page.getByRole("img", { name: "Latest camera snapshot" })).toHaveAttribute(
    "src",
    snapshotUrl,
  );
});
