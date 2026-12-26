import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { InlineAlert } from "./InlineAlert";
import { StatusBadge } from "./StatusBadge";

describe("StatusBadge and InlineAlert (Option F, text-first)", () => {
  afterEach(() => cleanup());

  it("renders bare semantic status text with no pill fill, border, or icon", () => {
    const { container } = render(
      <StatusBadge icon="check" label="Online" tone="ok" />,
    );
    const badge = screen.getByRole("status");
    expect(badge).toHaveTextContent("Online");
    expect(badge.className).toContain("text-statusOk");
    expect(badge.className).not.toContain("bg-status");
    expect(badge.className).not.toContain("rounded-pill");
    expect(container.querySelector("svg")).toBeNull();
  });

  it("renders ok InlineAlert as an inverted toast pill with no icon", () => {
    const { container } = render(
      <InlineAlert action={<button type="button">Undo</button>} tone="ok">
        Home name saved
      </InlineAlert>,
    );
    const alert = screen.getByRole("status");
    expect(alert).toHaveTextContent("Home name saved");
    expect(alert.parentElement?.className).toContain("rounded-pill");
    expect(alert.parentElement?.className).toContain("bg-ink");
    expect(alert.parentElement?.className).toContain("text-bg");
    expect(screen.getByRole("button", { name: "Undo" })).toBeInTheDocument();
    expect(container.querySelector("svg")).toBeNull();
  });

  it("renders warn and danger InlineAlert as neutral actionable rows with no pastel fill or icon", () => {
    const { container } = render(
      <InlineAlert action={<button type="button">Check</button>} tone="warn">
        Back porch is too dark
      </InlineAlert>,
    );
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("Back porch is too dark");
    expect(alert.parentElement?.className).toContain("bg-surface");
    expect(alert.parentElement?.className).toContain("border-line");
    expect(alert.parentElement?.className).not.toContain("bg-status");
    expect(alert.className).toContain("text-statusWarn");
    expect(screen.getByRole("button", { name: "Check" })).toBeInTheDocument();
    expect(container.querySelector("svg")).toBeNull();
  });
});
