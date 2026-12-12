import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { VirtualSensorConsent } from "@/components/VirtualSensorConsent";

const apiMocks = vi.hoisted(() => ({ me: vi.fn(), virtualSensorConsent: vi.fn(), setVirtualSensorConsent: vi.fn() }));
vi.mock("@/lib/api", () => ({ api: apiMocks }));

describe("VirtualSensorConsent", () => {
  afterEach(() => { cleanup(); vi.clearAllMocks(); });

  it("explains Alexa sharing and lets the resident grant and withdraw consent", async () => {
    apiMocks.me.mockResolvedValue({
      user_id: "2c0e73c9-d714-4cca-8179-d4df8c039338", email: "resident@example.test",
      memberships: [{ home_id: "4c0e73c9-d714-4cca-8179-d4df8c039338", member_id: "6c0e73c9-d714-4cca-8179-d4df8c039338", role: "circle_member", is_person_at_home: true }],
      phone_e164: null, phone_verified_at: null,
    });
    apiMocks.virtualSensorConsent.mockResolvedValue({ accepted: false });
    apiMocks.setVirtualSensorConsent.mockImplementation(async (_home: string, accepted: boolean) => ({ accepted }));
    render(<VirtualSensorConsent homeId="4c0e73c9-d714-4cca-8179-d4df8c039338" />);

    expect(await screen.findByText("Alexa sensor consent is off.")).toHaveAttribute("role", "status");
    expect(screen.getByText(/shares camera state and package waiting sensor events/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Allow Alexa sensors" }));
    expect(await screen.findByText("Alexa sensor consent is active.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Withdraw Alexa sensor consent" }));
    await waitFor(() => expect(apiMocks.setVirtualSensorConsent).toHaveBeenLastCalledWith(
      "4c0e73c9-d714-4cca-8179-d4df8c039338", false,
    ));
    expect(await screen.findByText("Alexa sensor consent is off.")).toBeInTheDocument();
  });

  it("does not expose a consent control to a user without a resident membership", async () => {
    apiMocks.me.mockResolvedValue({
      user_id: "2c0e73c9-d714-4cca-8179-d4df8c039338", email: "holder@example.test",
      memberships: [{ home_id: "4c0e73c9-d714-4cca-8179-d4df8c039338", member_id: "6c0e73c9-d714-4cca-8179-d4df8c039338", role: "holder", is_person_at_home: false }],
      phone_e164: null, phone_verified_at: null,
    });
    render(<VirtualSensorConsent homeId="4c0e73c9-d714-4cca-8179-d4df8c039338" />);
    await waitFor(() => expect(apiMocks.me).toHaveBeenCalledOnce());
    expect(screen.queryByRole("button", { name: "Allow Alexa sensors" })).not.toBeInTheDocument();
  });

  it("shows a generic load error when session lookup fails", async () => {
    apiMocks.me.mockRejectedValue(new Error("session unavailable"));
    render(<VirtualSensorConsent homeId="4c0e73c9-d714-4cca-8179-d4df8c039338" />);
    expect(await screen.findByRole("alert")).toHaveTextContent(/couldn’t update/i);
    expect(screen.queryByText("Only the person at home can manage this consent.")).not.toBeInTheDocument();
  });
});
