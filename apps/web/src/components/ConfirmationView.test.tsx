import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ConfirmationView } from "@/components/ConfirmationView";

const { confirmation, respondToConfirmation } = vi.hoisted(() => ({ confirmation: vi.fn(), respondToConfirmation: vi.fn() }));
vi.mock("@/lib/api", () => ({ api: { confirmation, respondToConfirmation } }));

describe("ConfirmationView", () => {
  it("submits only after a person approves or declines", async () => {
    confirmation.mockResolvedValue({
      id: "b46ad4a6-1f6c-4c29-b5c5-73b880317f23", status: "pending", summary: "Pause check-ins for one day",
      requestedBy: "Home holder", expiresAt: "2026-12-09T16:00:00Z", timezone: "America/New_York",
    });
    respondToConfirmation.mockResolvedValue({ status: "approved" });
    render(<ConfirmationView id="b46ad4a6-1f6c-4c29-b5c5-73b880317f23" />);
    expect(await screen.findByText("Pause check-ins for one day")).toBeInTheDocument();
    expect(respondToConfirmation).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Approve change" }));
    expect(await screen.findByText("Your response was recorded.")).toBeInTheDocument();
    expect(screen.getAllByText("Your response was recorded.")).toHaveLength(1);
    expect(respondToConfirmation).toHaveBeenCalledWith("b46ad4a6-1f6c-4c29-b5c5-73b880317f23", "accept");
  });

  it("renders a superseded confirmation as inactive", async () => {
    confirmation.mockResolvedValue({
      id: "b46ad4a6-1f6c-4c29-b5c5-73b880317f23", status: "superseded", summary: "Pause check-ins for one day",
      requestedBy: "Home holder", expiresAt: "2026-12-09T16:00:00Z", timezone: "America/New_York",
    });
    render(<ConfirmationView id="b46ad4a6-1f6c-4c29-b5c5-73b880317f23" />);
    expect(await screen.findByText("This request was replaced by a newer request and can no longer be approved.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve change" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Decline change" })).not.toBeInTheDocument();
  });
});
