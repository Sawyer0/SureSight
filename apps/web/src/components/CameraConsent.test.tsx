import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CameraConsent } from "@/components/CameraConsent";

const apiMocks = vi.hoisted(() => ({ me: vi.fn(), cameraConsent: vi.fn(), setCameraConsent: vi.fn() }));
vi.mock("@/lib/api", () => ({ api: apiMocks }));

describe("CameraConsent", () => {
  afterEach(() => { cleanup(); vi.clearAllMocks(); });

  it("allows the verified holder to grant camera consent while not at home", async () => {
    apiMocks.me.mockResolvedValue({
      user_id: "2c0e73c9-d714-4cca-8179-d4df8c039338", email: "holder@example.test",
      memberships: [{ home_id: "4c0e73c9-d714-4cca-8179-d4df8c039338", member_id: "6c0e73c9-d714-4cca-8179-d4df8c039338", role: "holder", is_person_at_home: false }],
    });
    apiMocks.cameraConsent.mockResolvedValue({ accepted: false });
    apiMocks.setCameraConsent.mockImplementation(async (_home: string, accepted: boolean) => ({ accepted }));
    render(<CameraConsent homeId="4c0e73c9-d714-4cca-8179-d4df8c039338" />);

    expect(await screen.findByText("Camera consent is off.")).toHaveAttribute("role", "status");
    fireEvent.click(screen.getByRole("button", { name: "Allow camera checks" }));
    expect(await screen.findByText("Camera consent is active.")).toBeInTheDocument();
    await waitFor(() => expect(apiMocks.setCameraConsent).toHaveBeenCalledWith(
      "4c0e73c9-d714-4cca-8179-d4df8c039338", true,
    ));
  });

  it("does not offer camera consent to a non-holder", async () => {
    apiMocks.me.mockResolvedValue({
      user_id: "2c0e73c9-d714-4cca-8179-d4df8c039338", email: "member@example.test",
      memberships: [{ home_id: "4c0e73c9-d714-4cca-8179-d4df8c039338", member_id: "6c0e73c9-d714-4cca-8179-d4df8c039338", role: "circle_member", is_person_at_home: true }],
    });
    render(<CameraConsent homeId="4c0e73c9-d714-4cca-8179-d4df8c039338" />);
    await waitFor(() => expect(apiMocks.me).toHaveBeenCalledOnce());
    expect(apiMocks.cameraConsent).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Allow camera checks" })).not.toBeInTheDocument();
  });
});
