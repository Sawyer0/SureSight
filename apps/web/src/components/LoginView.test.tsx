import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LoginView } from "@/components/LoginView";

const apiMocks = vi.hoisted(() => ({ requestEmailCode: vi.fn(), verifyEmailCode: vi.fn() }));
const routerMocks = vi.hoisted(() => ({ replace: vi.fn(), refresh: vi.fn() }));
let search = "returnTo=%2Flink%3Ftime%3D1780000000000%26nonce%3Dring-nonce";
vi.mock("@/lib/api", () => ({ api: apiMocks }));
vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams(search),
  useRouter: () => routerMocks,
}));

describe("LoginView", () => {
  afterEach(() => { cleanup(); search = "returnTo=%2Flink%3Ftime%3D1780000000000%26nonce%3Dring-nonce"; vi.clearAllMocks(); });

  it("returns to the Ring link after verified email sign-in", async () => {
    apiMocks.requestEmailCode.mockResolvedValue({ status: "sent" });
    apiMocks.verifyEmailCode.mockResolvedValue({ user_id: "user" });
    render(<LoginView />);
    expect(screen.getByRole("link", { name: "Create account" })).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Email address"), { target: { value: "user@example.test" } });
    fireEvent.click(screen.getByRole("button", { name: "Send sign-in code" }));
    await screen.findByRole("status");
    fireEvent.change(screen.getByLabelText("Six-digit code"), { target: { value: "123456" } });
    fireEvent.click(screen.getByRole("button", { name: "Verify code" }));
    await waitFor(() => expect(routerMocks.replace).toHaveBeenCalledWith(
      "/link?time=1780000000000&nonce=ring-nonce",
    ));
  });

  it("labels the shared passwordless flow as account creation when requested", () => {
    search = "mode=create&returnTo=%2Flink";
    render(<LoginView />);
    expect(screen.getByRole("heading", { name: "Create your SureSight account" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Send account code" })).toBeInTheDocument();
  });

  it("keeps account creation labels after requesting its code", async () => {
    search = "mode=create&returnTo=%2Flink";
    apiMocks.requestEmailCode.mockResolvedValue({ status: "sent" });
    render(<LoginView />);
    fireEvent.change(screen.getByLabelText("Email address"), { target: { value: "new@example.test" } });
    fireEvent.click(screen.getByRole("button", { name: "Send account code" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Check your email for your account code.");
    expect(screen.getByRole("button", { name: "Send account code" })).toBeInTheDocument();
  });

  it("does not accept an external return target", async () => {
    search = "returnTo=https%3A%2F%2Fevil.example";
    apiMocks.requestEmailCode.mockResolvedValue({ status: "sent" });
    apiMocks.verifyEmailCode.mockResolvedValue({ user_id: "user" });
    render(<LoginView />);
    expect(screen.getByRole("link", { name: "Create account" })).toHaveAttribute(
      "href", "/login?mode=create&returnTo=%2F",
    );
    fireEvent.change(screen.getByLabelText("Email address"), { target: { value: "user@example.test" } });
    fireEvent.click(screen.getByRole("button", { name: "Send sign-in code" }));
    await screen.findByRole("status");
    fireEvent.change(screen.getByLabelText("Six-digit code"), { target: { value: "123456" } });
    fireEvent.click(screen.getByRole("button", { name: "Verify code" }));
    await waitFor(() => expect(routerMocks.replace).toHaveBeenCalledWith("/"));
  });

  it("keeps the email step visible when code delivery fails", async () => {
    apiMocks.requestEmailCode.mockRejectedValue(new Error("provider failure"));
    render(<LoginView />);
    fireEvent.change(screen.getByLabelText("Email address"), { target: { value: "user@example.test" } });
    fireEvent.click(screen.getByRole("button", { name: "Send sign-in code" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("We couldn’t send a sign-in code. Please try again.");
    expect(screen.queryByLabelText("Six-digit code")).not.toBeInTheDocument();
  });
});
