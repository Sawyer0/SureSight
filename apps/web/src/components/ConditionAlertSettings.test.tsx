// OpenSpec requirement: alerts and recovery history; condition-alert timing.
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ConditionAlertSettings } from "@/components/ConditionAlertSettings";

const { apiMocks } = vi.hoisted(() => ({
  apiMocks: { conditionAlertSettings: vi.fn(), updateConditionAlertSettings: vi.fn() },
}));
vi.mock("@/lib/api", () => ({ api: apiMocks }));

const settings = {
  push_enabled: true,
  email_enabled: true,
  email_verified: true,
  quiet_hours: null,
  package_wait_hours: 3,
};

describe("ConditionAlertSettings", () => {
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it("loads and saves alert channels, quiet hours, and package wait", async () => {
    apiMocks.conditionAlertSettings.mockResolvedValue(settings);
    apiMocks.updateConditionAlertSettings.mockImplementation(async (_home: string, value: object) => value);
    render(<ConditionAlertSettings homeId="0f807e8f-3df9-495a-adf1-5f526fc908fb" />);

    const push = await screen.findByRole("checkbox", { name: "Send alerts to this browser" });
    expect(push).toBeChecked();
    const waitSelect = screen.getByLabelText("Notify me if a package waits this long");
    fireEvent.change(waitSelect, { target: { value: "4" } });
    fireEvent.click(screen.getByRole("checkbox", { name: "Set quiet hours" }));
    fireEvent.change(screen.getByLabelText("Start time"), { target: { value: "21:30" } });
    fireEvent.change(screen.getByLabelText("End time"), { target: { value: "07:15" } });
    fireEvent.click(screen.getByRole("button", { name: "Save alert settings" }));

    await waitFor(() => expect(apiMocks.updateConditionAlertSettings).toHaveBeenCalledWith(
      "0f807e8f-3df9-495a-adf1-5f526fc908fb",
      expect.objectContaining({
        package_wait_hours: 4,
        quiet_hours: { start: "21:30", end: "07:15" },
      }),
    ));
    expect(await screen.findByRole("status")).toHaveTextContent("Alert settings saved.");
  });

  it("requires at least one channel and complete quiet-hour bounds", async () => {
    apiMocks.conditionAlertSettings.mockResolvedValue(settings);
    render(<ConditionAlertSettings homeId="0f807e8f-3df9-495a-adf1-5f526fc908fb" />);
    const push = await screen.findByRole("checkbox", { name: "Send alerts to this browser" });
    const email = screen.getByRole("checkbox", { name: "Use verified email as backup" });
    fireEvent.click(push);
    fireEvent.click(email);
    expect(screen.getByRole("button", { name: "Save alert settings" })).toBeDisabled();
    fireEvent.click(push);
    fireEvent.click(screen.getByRole("checkbox", { name: "Set quiet hours" }));
    expect(screen.getByRole("button", { name: "Save alert settings" })).toBeDisabled();
  });
});
