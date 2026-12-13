import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PackageWatchSetup } from "@/components/PackageWatchSetup";

const apiMocks = vi.hoisted(() => ({
  me: vi.fn(), packageCameras: vi.fn(), packagePreviewTicket: vi.fn(), requestCameraVirtualSensorChange: vi.fn(),
}));
vi.mock("@/lib/api", () => ({ api: apiMocks }));
vi.mock("@/components/LiveCameraView", async () => {
  const React = await import("react");
  return {
    LiveCameraView: ({
      cropSelection,
      onStateChange,
    }: {
      cropSelection?: { bbox: [number, number, number, number] | null; onChange: (bbox: [number, number, number, number]) => void };
      onStateChange?: (state: "live") => void;
    }) => {
      React.useEffect(() => { onStateChange?.("live"); }, [onStateChange]);
      return <button type="button" onClick={() => cropSelection?.onChange([0.2, 0.2, 0.8, 0.8])}>Mock pointer crop</button>;
    },
  };
});

describe("PackageWatchSetup (OpenSpec camera-state-routine-triggers 4.3)", () => {
  afterEach(() => { cleanup(); vi.clearAllMocks(); });

  const holderIdentity = {
    user_id: "2c0e73c9-d714-4cca-8179-d4df8c039338", email: "holder@example.test",
    memberships: [{ home_id: "8c125c02-c78b-4531-b379-f799cafe2d05", member_id: "6c0e73c9-d714-4cca-8179-d4df8c039338", role: "holder", is_person_at_home: false }],
    phone_e164: null, phone_verified_at: null,
  };

  it("accepts keyboard crop coordinates and saves settings as the account holder", async () => {
    apiMocks.me.mockResolvedValue(holderIdentity);
    apiMocks.packageCameras.mockResolvedValue({ cameras: [{
      deviceId: "4c0e73c9-d714-4cca-8179-d4df8c039338", name: "Front Door", online: true,
      powerSource: "wired", isSolar: false, packageWatchEnabled: false, packageCropBbox: null,
    }] });
    apiMocks.packagePreviewTicket.mockResolvedValue({ ticket: "ephemeral-ticket", camera_name: "Front Door" });
    apiMocks.requestCameraVirtualSensorChange.mockResolvedValue({ status: "applied" });
    render(<PackageWatchSetup homeId="8c125c02-c78b-4531-b379-f799cafe2d05" />);

    fireEvent.click(await screen.findByRole("button", { name: "Open live preview" }));
    const left = await screen.findByRole("spinbutton", { name: "Left edge (%)" });
    fireEvent.change(left, { target: { value: "10" } });
    fireEvent.change(screen.getByRole("spinbutton", { name: "Top edge (%)" }), { target: { value: "15" } });
    fireEvent.change(screen.getByRole("spinbutton", { name: "Right edge (%)" }), { target: { value: "90" } });
    fireEvent.change(screen.getByRole("spinbutton", { name: "Bottom edge (%)" }), { target: { value: "85" } });
    fireEvent.click(screen.getByRole("checkbox", { name: "Enable Package Waiting checks" }));
    fireEvent.click(screen.getByRole("button", { name: "Save camera settings" }));

    await waitFor(() => expect(apiMocks.requestCameraVirtualSensorChange).toHaveBeenCalledWith(
      "8c125c02-c78b-4531-b379-f799cafe2d05",
      "4c0e73c9-d714-4cca-8179-d4df8c039338",
      {
        package_watch_enabled: true,
        is_solar: false,
        package_crop_bbox: [0.1, 0.15, 0.9, 0.85],
      },
    ));
    await waitFor(() => expect(screen.queryByText(/approve|approval/i)).not.toBeInTheDocument());
  });

  it("does not enable package monitoring without a crop rectangle", async () => {
    apiMocks.me.mockResolvedValue(holderIdentity);
    apiMocks.packageCameras.mockResolvedValue({ cameras: [{
      deviceId: "4c0e73c9-d714-4cca-8179-d4df8c039338", name: "Front Door", online: true,
      powerSource: "wired", isSolar: false, packageWatchEnabled: false, packageCropBbox: null,
    }] });
    render(<PackageWatchSetup homeId="8c125c02-c78b-4531-b379-f799cafe2d05" />);
    fireEvent.click(await screen.findByRole("checkbox", { name: "Enable Package Waiting checks" }));
    expect(screen.getByRole("button", { name: "Save camera settings" })).toBeDisabled();
  });

  it("keeps crop controls available without preview and requires an explicit clear", async () => {
    apiMocks.me.mockResolvedValue(holderIdentity);
    apiMocks.packageCameras.mockResolvedValue({ cameras: [{
      deviceId: "4c0e73c9-d714-4cca-8179-d4df8c039338", name: "Front Door", online: true,
      powerSource: "wired", isSolar: false, packageWatchEnabled: false,
      packageCropBbox: [0.1, 0.2, 0.8, 0.9],
    }] });
    apiMocks.packagePreviewTicket.mockRejectedValue(new Error("preview unavailable"));
    apiMocks.requestCameraVirtualSensorChange.mockResolvedValue({ status: "applied" });
    render(<PackageWatchSetup homeId="8c125c02-c78b-4531-b379-f799cafe2d05" />);

    fireEvent.click(await screen.findByRole("button", { name: "Open live preview" }));
    const left = await screen.findByRole("spinbutton", { name: "Left edge (%)" });
    expect(left).toHaveValue(10);
    fireEvent.change(left, { target: { value: "" } });
    fireEvent.click(screen.getByRole("checkbox", { name: "This camera is solar powered" }));
    expect(screen.getByRole("button", { name: "Save camera settings" })).toBeDisabled();
    expect(apiMocks.requestCameraVirtualSensorChange).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Clear crop rectangle" }));
    fireEvent.click(screen.getByRole("button", { name: "Save camera settings" }));
    await waitFor(() => expect(apiMocks.requestCameraVirtualSensorChange).toHaveBeenCalledWith(
      "8c125c02-c78b-4531-b379-f799cafe2d05",
      "4c0e73c9-d714-4cca-8179-d4df8c039338",
      { package_watch_enabled: false, is_solar: true, package_crop_bbox: null },
    ));
  });

  it("does not load camera settings for a non-holder", async () => {
    apiMocks.me.mockResolvedValue({
      ...holderIdentity,
      memberships: [{ ...holderIdentity.memberships[0], role: "circle_member", is_person_at_home: true }],
    });
    render(<PackageWatchSetup homeId="8c125c02-c78b-4531-b379-f799cafe2d05" />);
    await waitFor(() => expect(apiMocks.me).toHaveBeenCalledOnce());
    expect(apiMocks.packageCameras).not.toHaveBeenCalled();
    expect(screen.queryByRole("heading", { name: "Package camera setup" })).not.toBeInTheDocument();
  });
});
