import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { Mascot } from "@/components/ui/Mascot";

describe("Mascot", () => {
  afterEach(() => cleanup());

  it("renders accessible pose artwork and hides decorative instances", () => {
    const { rerender } = render(<Mascot pose="lost" size={120} />);
    const img = screen.getByRole("img", { name: /checking a map/i });
    expect(img).toHaveAttribute("width", "120");
    expect(img).toHaveAttribute("height", "120");

    rerender(<Mascot decorative pose="wave" size={48} />);
    expect(screen.queryByRole("img")).not.toBeInTheDocument();
  });
});
