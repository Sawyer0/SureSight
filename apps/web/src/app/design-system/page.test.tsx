import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

const notFoundMock = vi.fn(() => {
  throw new Error("NEXT_NOT_FOUND");
});

vi.mock("next/navigation", () => ({
  notFound: () => notFoundMock(),
}));

import DesignSystemPage, { metadata } from "./page";

describe("/design-system route gate", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    notFoundMock.mockClear();
  });

  it("declares noindex, nofollow metadata", () => {
    expect(metadata.robots).toEqual({ index: false, follow: false });
  });

  it("returns 404 via notFound() when NODE_ENV is production", () => {
    vi.stubEnv("NODE_ENV", "production");
    expect(() => DesignSystemPage()).toThrow("NEXT_NOT_FOUND");
    expect(notFoundMock).toHaveBeenCalledTimes(1);
  });

  it("renders DesignSystemSheet outside production", () => {
    vi.stubEnv("NODE_ENV", "test");
    render(DesignSystemPage());
    expect(
      screen.getByRole("heading", { level: 1, name: "SureSight Design System" }),
    ).toBeInTheDocument();
    expect(notFoundMock).not.toHaveBeenCalled();
  });
});
