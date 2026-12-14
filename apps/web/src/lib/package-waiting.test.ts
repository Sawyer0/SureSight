/** Acceptance reference: pivot-ring-alexa-camera-health/specs/package-waiting/spec.md; holder clear decision is recorded in tasks.md. */
import { afterEach, describe, expect, it, vi } from "vitest";
import { clearPackageWaiting } from "@/lib/package-waiting";

const HOME_ID = "4c0e73c9-d714-4cca-8179-d4df8c039338";

describe("clearPackageWaiting", () => {
  afterEach(() => { vi.unstubAllEnvs(); vi.unstubAllGlobals(); vi.clearAllMocks(); });

  it("posts to the signed-in home's clear action and validates its response", async () => {
    vi.stubEnv("NEXT_PUBLIC_SURESIGHT_API_URL", "https://api.suresight.test/");
    const fetchMock = vi.fn().mockResolvedValue(new Response(
      JSON.stringify({ status: "cleared", cameras_cleared: 2 }),
      { status: 200, headers: { "Content-Type": "application/json" } },
    ));
    vi.stubGlobal("fetch", fetchMock);

    await expect(clearPackageWaiting(HOME_ID)).resolves.toEqual({
      status: "cleared",
      cameras_cleared: 2,
    });
    expect(fetchMock).toHaveBeenCalledWith(
      `https://api.suresight.test/homes/${HOME_ID}/package-watch/clear`,
      expect.objectContaining({ method: "POST", credentials: "include" }),
    );
  });

  it("rejects responses outside the clear action contract", async () => {
    vi.stubEnv("NEXT_PUBLIC_SURESIGHT_API_URL", "https://api.suresight.test");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(
      JSON.stringify({ status: "deleted", cameras_cleared: 0 }),
      { status: 200, headers: { "Content-Type": "application/json" } },
    )));

    await expect(clearPackageWaiting(HOME_ID)).rejects.toThrow();
  });
});
