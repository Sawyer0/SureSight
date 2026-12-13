/** Acceptance reference: pivot-ring-alexa-camera-health/specs/package-waiting/spec.md; holder clear decision is recorded in tasks.md. */
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PackageWaitingClear } from "@/components/PackageWaitingClear";

const apiMocks = vi.hoisted(() => ({ clearPackageWaiting: vi.fn() }));
vi.mock("@/lib/package-waiting", () => apiMocks);

describe("PackageWaitingClear", () => {
  afterEach(() => { cleanup(); vi.clearAllMocks(); });

  it("lets the dashboard account holder clear Package Waiting", async () => {
    apiMocks.clearPackageWaiting.mockResolvedValue({ status: "cleared", cameras_cleared: 1 });
    const onCleared = vi.fn();
    render(<PackageWaitingClear homeId="4c0e73c9-d714-4cca-8179-d4df8c039338" onCleared={onCleared} />);

    fireEvent.click(screen.getByRole("button", { name: "Clear Package Waiting" }));
    expect(await screen.findByRole("button", { name: "Clear Package Waiting" })).toBeEnabled();
    expect(apiMocks.clearPackageWaiting).toHaveBeenCalledWith("4c0e73c9-d714-4cca-8179-d4df8c039338");
    expect(onCleared).toHaveBeenCalledOnce();
  });

  it("keeps the active state visible when the clear request fails", async () => {
    apiMocks.clearPackageWaiting.mockRejectedValue(new Error("request failed"));
    const onCleared = vi.fn();
    render(<PackageWaitingClear homeId="4c0e73c9-d714-4cca-8179-d4df8c039338" onCleared={onCleared} />);

    fireEvent.click(screen.getByRole("button", { name: "Clear Package Waiting" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Package Waiting could not be cleared. Try again.",
    );
    expect(onCleared).not.toHaveBeenCalled();
  });
});
