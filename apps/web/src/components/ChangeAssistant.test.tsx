import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ChangeAssistant } from "@/components/ChangeAssistant";

const { streamChat } = vi.hoisted(() => ({ streamChat: vi.fn() }));
vi.mock("@/lib/api", () => ({ api: { streamChat } }));

describe("ChangeAssistant", () => {
  beforeEach(() => streamChat.mockReset());

  it("offers only the confirmation link returned by a completed change request", async () => {
    streamChat.mockResolvedValue("thread-1");
    render(<ChangeAssistant homeId="d3214fc4-0f7a-4d85-8e5f-306a1dc76a2c" />);

    fireEvent.change(screen.getByLabelText("What would you like to change?"), {
      target: { value: "Pause camera checks" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Review change" }));
    expect(streamChat.mock.calls[0]).toHaveLength(5);

    await waitFor(() => expect(streamChat).toHaveBeenCalledWith(
      "d3214fc4-0f7a-4d85-8e5f-306a1dc76a2c",
      "Pause camera checks",
      null,
      expect.any(Function),
      expect.any(Function),
    ));
    const onConfirmation = streamChat.mock.calls[0]?.[4];
    expect(onConfirmation).toEqual(expect.any(Function));
    if (typeof onConfirmation === "function") {
      onConfirmation({
        message: "Review the change",
        url: `${window.location.origin}/confirm/9be8d2b5-425b-4b7a-a4e2-48c21d1b23b4`,
      });
    }
    const link = await screen.findByRole("link", { name: "Review and approve this change" });
    expect(link).toHaveAttribute(
      "href",
      `${window.location.origin}/confirm/9be8d2b5-425b-4b7a-a4e2-48c21d1b23b4`,
    );
  });
});
