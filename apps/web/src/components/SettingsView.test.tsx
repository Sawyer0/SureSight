// OpenSpec requirement:
// openspec/changes/pivot-ring-alexa-camera-health/specs/single-holder-home-account/spec.md.
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { SettingsView } from "@/components/SettingsView";

const { apiMocks } = vi.hoisted(() => ({
  apiMocks: {
    me: vi.fn(), deleteAccount: vi.fn(), changeReviewPreference: vi.fn(),
    updateChangeReviewPreference: vi.fn(),
  },
}));

vi.mock("@/lib/api", () => ({ api: apiMocks }));
vi.mock("@/components/PushNotificationsPanel", () => ({
  PushNotificationsPanel: () => <div>Push settings</div>,
}));
vi.mock("@/components/ConditionAlertSettings", () => ({
  ConditionAlertSettings: () => <div>Condition alert preferences</div>,
}));
vi.mock("next/link", () => ({ default: ({ href, children }: { href: string; children: ReactNode }) => <a href={href}>{children}</a> }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ replace: vi.fn(), refresh: vi.fn() }) }));

const holder = {
  user_id: "6c0e73c9-d714-4cca-8179-d4df8c039338",
  email: "holder@example.test",
  memberships: [{
    home_id: "4c0e73c9-d714-4cca-8179-d4df8c039338",
    member_id: "6c0e73c9-d714-4cca-8179-d4df8c039338",
    role: "holder",
    is_person_at_home: false,
  }],
};
const homeId = "4c0e73c9-d714-4cca-8179-d4df8c039338";

describe("SettingsView account deletion", () => {
  beforeEach(() => {
    cleanup();
    vi.clearAllMocks();
    apiMocks.me.mockResolvedValue(holder);
    apiMocks.deleteAccount.mockResolvedValue({ confirmation_email_sent: true });
    apiMocks.changeReviewPreference.mockResolvedValue({ require_change_review: true });
    apiMocks.updateChangeReviewPreference.mockImplementation(async (require_change_review: boolean) => ({ require_change_review }));
  });

  it("requires the exact phrase and submits the holder's home", async () => {
    render(<SettingsView />);
    const button = await screen.findByRole("button", { name: "Permanently delete my SureSight data" });
    expect(screen.getByText(/camera and package settings.*snapshots and clips/i)).toBeVisible();
    expect(screen.queryByText("Phone settings")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Phone number in international format")).not.toBeInTheDocument();
    expect(button).toBeDisabled();

    fireEvent.change(screen.getByLabelText("Type DELETE MY DATA to confirm"), {
      target: { value: "DELETE MY DATA " },
    });
    expect(button).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Type DELETE MY DATA to confirm"), {
      target: { value: "DELETE MY DATA" },
    });
    fireEvent.click(button);

    await waitFor(() => expect(apiMocks.deleteAccount).toHaveBeenCalledWith(
      homeId, "DELETE MY DATA",
    ));
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Your SureSight data was deleted. A confirmation email was sent.",
    );
  });

  it("does not offer deletion when the verified session has no holder membership", async () => {
    apiMocks.me.mockResolvedValue({ ...holder, memberships: [] });
    render(<SettingsView />);

    expect(await screen.findByText("Account deletion is available only to the verified account holder.")).toBeVisible();
    expect(screen.queryByLabelText("Type DELETE MY DATA to confirm")).not.toBeInTheDocument();
    expect(apiMocks.deleteAccount).not.toHaveBeenCalled();
  });

  it("saves the holder's Change Assistant review preference", async () => {
    render(<SettingsView />);
    const review = await screen.findByRole("checkbox", { name: "Ask me before applying eligible changes" });
    expect(review).toBeChecked();
    fireEvent.click(review);
    await waitFor(() => expect(apiMocks.updateChangeReviewPreference).toHaveBeenCalledWith(false));
    expect(await screen.findByRole("checkbox", { name: "Ask me before applying eligible changes" })).not.toBeChecked();
  });
});
