import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import LinkPage from "@/app/link/page";

const apiMocks = vi.hoisted(() => ({
  homeStatus: vi.fn(), ringPasswordlessSession: vi.fn(), ringCameraCandidates: vi.fn(), completeRingLink: vi.fn(),
  ringManagedCameraCandidates: vi.fn(), addRingCamera: vi.fn(), httpStatus: vi.fn(),
}));
const routerMocks = vi.hoisted(() => ({ replace: vi.fn() }));
let params = new URLSearchParams("time=1780000000000&nonce=ring-nonce");
vi.mock("@/lib/api", () => ({ api: apiMocks }));
vi.mock("next/navigation", () => ({ useSearchParams: () => params, useRouter: () => routerMocks }));

describe("Ring camera selection page", () => {
  afterEach(() => { cleanup(); params = new URLSearchParams("time=1780000000000&nonce=ring-nonce"); vi.clearAllMocks(); });

  it("offers email sign-in with Ring state preserved when passwordless login fails", async () => {
    apiMocks.ringPasswordlessSession.mockRejectedValue(new Error("Unauthorized"));
    apiMocks.httpStatus.mockReturnValue(400);
    render(<LinkPage />);
    expect(await screen.findByRole("link", { name: "Create account" })).toHaveAttribute(
      "href", "/login?mode=create&returnTo=%2Flink%3Ftime%3D1780000000000%26nonce%3Dring-nonce",
    );
    expect(await screen.findByRole("alert")).toHaveTextContent("We couldn’t load cameras for this account. Sign in as the home holder and try again.");
    expect(screen.getByRole("link", { name: "Try email sign-in instead" })).toHaveAttribute(
      "href", "/login?returnTo=%2Flink%3Ftime%3D1780000000000%26nonce%3Dring-nonce",
    );
    expect(routerMocks.replace).not.toHaveBeenCalled();
  });

  it.each([
    "time=1780000000000",
    "nonce=ring-nonce",
    "time=1780000000000&nonce=",
  ])("does not offer email sign-in for a partial Ring callback (%s)", async (query) => {
    params = new URLSearchParams(query);
    render(<LinkPage />);

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "This page is missing the authorization details. Return to your camera app and try again.",
    );
    expect(screen.queryByRole("link", { name: "Try email sign-in instead" })).not.toBeInTheDocument();
    expect(apiMocks.ringPasswordlessSession).not.toHaveBeenCalled();
  });

  it("lists covered cameras and submits the holder’s checked selection", async () => {
    apiMocks.ringPasswordlessSession.mockResolvedValue({ user_id: "5c0e73c9-d714-4cca-8179-d4df8c039338" });
    apiMocks.homeStatus.mockResolvedValue({ homeId: "4c0e73c9-d714-4cca-8179-d4df8c039338", name: "Ring Home" });
    apiMocks.ringCameraCandidates.mockResolvedValue({ cameras: [
      { device_id: "ring-camera-a", name: "Entry", location_id: "location-a", subscription_covered: true },
      { device_id: "ring-camera-b", name: "Garage", location_id: "location-a", subscription_covered: true },
    ] });
    apiMocks.completeRingLink.mockResolvedValue({ status: "active" });
    render(<LinkPage />);

    expect(await screen.findByLabelText("Entry")).toBeChecked();
    expect(screen.getByLabelText("Garage")).toBeChecked();
    fireEvent.click(screen.getByLabelText("Garage"));
    fireEvent.click(screen.getByRole("button", { name: "Connect selected cameras" }));

    await waitFor(() => expect(apiMocks.completeRingLink).toHaveBeenCalledWith(
      "4c0e73c9-d714-4cca-8179-d4df8c039338", 1780000000000, "ring-nonce", ["ring-camera-a"],
    ));
    expect(await screen.findByText("Your selected cameras are connected to SureSight.")).toHaveAttribute("role", "status");
  });

  it("lets the holder connect an uncovered camera while explaining it will not be checked", async () => {
    apiMocks.ringPasswordlessSession.mockResolvedValue({ user_id: "5c0e73c9-d714-4cca-8179-d4df8c039338" });
    apiMocks.homeStatus.mockResolvedValue({ homeId: "4c0e73c9-d714-4cca-8179-d4df8c039338", name: "Ring Home" });
    apiMocks.ringCameraCandidates.mockResolvedValue({ cameras: [
      { device_id: "ring-camera-uncovered", name: "Indoor Cam", location_id: "location-a", subscription_covered: false },
    ] });
    apiMocks.completeRingLink.mockResolvedValue({ status: "active" });
    render(<LinkPage />);

    expect(await screen.findByText("No active Ring coverage. SureSight will not check this camera until coverage is active.")).toBeVisible();
    expect(screen.getByLabelText(/Indoor Cam/)).toBeChecked();
    fireEvent.click(screen.getByRole("button", { name: "Connect selected cameras" }));

    await waitFor(() => expect(apiMocks.completeRingLink).toHaveBeenCalledWith(
      "4c0e73c9-d714-4cca-8179-d4df8c039338", 1780000000000, "ring-nonce", ["ring-camera-uncovered"],
    ));
  });

  it("OpenSpec ring-account-linking / Ring inventory remains empty after activation offers retry", async () => {
    type RetryResult = { cameras: Array<{ device_id: string; name: string; location_id: string; subscription_covered: boolean }> };
    const pendingRetry: { resolve?: (result: RetryResult) => void } = {};
    apiMocks.ringPasswordlessSession.mockResolvedValue({ user_id: "5c0e73c9-d714-4cca-8179-d4df8c039338" });
    apiMocks.homeStatus.mockResolvedValue({ homeId: "4c0e73c9-d714-4cca-8179-d4df8c039338", name: "Ring Home" });
    apiMocks.ringCameraCandidates
      .mockResolvedValueOnce({ cameras: [] })
      .mockImplementationOnce(() => new Promise((resolve) => { pendingRetry.resolve = resolve; }));
    render(<LinkPage />);

    expect(await screen.findByText("No Ring devices are connected to SureSight yet. Check SureSight's connection and device access in the Ring app, then retry.")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    const retrying = await screen.findByRole("button", { name: "Loading cameras from Ring…" });
    expect(retrying).toBeDisabled();
    pendingRetry.resolve?.({ cameras: [
      { device_id: "ring-camera-a", name: "Entry", location_id: "location-a", subscription_covered: true },
    ] });
    expect(await screen.findByLabelText("Entry")).toBeVisible();
    expect(apiMocks.ringCameraCandidates).toHaveBeenCalledTimes(2);
  });

  it("surfaces active-link cameras as uncovered until the holder adds each one", async () => {
    params = new URLSearchParams();
    apiMocks.homeStatus.mockResolvedValue({ homeId: "4c0e73c9-d714-4cca-8179-d4df8c039338", name: "Ring Home" });
    apiMocks.ringManagedCameraCandidates.mockResolvedValue({ cameras: [
      { device_id: "ring-camera-new", name: "Patio", location_id: "location-a", added_to_suresight: false, subscription_covered: true },
      { device_id: "ring-camera-uncovered", name: "Driveway", location_id: "location-a", added_to_suresight: false, subscription_covered: false },
    ] });
    apiMocks.addRingCamera.mockResolvedValue({ status: "added" });
    render(<LinkPage />);
    expect(screen.queryByRole("link", { name: "Create account" })).not.toBeInTheDocument();
    expect(await screen.findAllByText("Not added to SureSight")).toHaveLength(2);
    expect(screen.getByRole("link", { name: "See device access instructions" })).toHaveAttribute("href", "https://pa.ring.com/support/articles/e2sg9/Ring-appstore-third-party-integrations");
    fireEvent.click(await screen.findByRole("button", { name: "Add camera to SureSight" }));
    await waitFor(() => expect(apiMocks.addRingCamera).toHaveBeenCalledWith(
      "4c0e73c9-d714-4cca-8179-d4df8c039338", "ring-camera-new",
    ));
    expect(await screen.findByText("Added to SureSight")).toBeInTheDocument();
  });

  it("shows calm guidance instead of an error alert when no Ring link is connected yet", async () => {
    params = new URLSearchParams();
    apiMocks.homeStatus.mockResolvedValue({ homeId: "4c0e73c9-d714-4cca-8179-d4df8c039338", name: "Ring Home" });
    apiMocks.ringManagedCameraCandidates.mockRejectedValue(new Error("not found"));
    apiMocks.httpStatus.mockReturnValue(404);
    render(<LinkPage />);
    expect(await screen.findByText("Connect your camera account above to see your cameras here.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Create account" })).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});
