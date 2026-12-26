import { createRef } from "react";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Checkbox } from "./Checkbox";
import { Field, fieldHintId, fieldErrorId } from "./Field";
import { TextInput } from "./TextInput";

describe("Field, TextInput, and Checkbox wrappers", () => {
  afterEach(() => cleanup());
  it("associates Field label, hint, and error alert with the input", () => {
    render(
      <Field
        error="Enter a valid email address."
        hint="Used for sign-in codes only."
        id="email-field"
        label="Email address"
        required
      >
        <TextInput
          aria-describedby={`${fieldHintId("email-field")} ${fieldErrorId("email-field")}`}
          hasError
          id="email-field"
          placeholder="you@example.com"
          type="email"
        />
      </Field>,
    );

    const input = screen.getByLabelText(/email address/i);
    expect(input).toHaveAttribute("aria-invalid", "true");
    expect(input).toHaveAttribute(
      "aria-describedby",
      "email-field-hint email-field-error",
    );
    expect(screen.getByText("Used for sign-in codes only.")).toHaveAttribute("id", "email-field-hint");
    expect(screen.getByRole("alert")).toHaveTextContent("Enter a valid email address.");
    expect(screen.getByRole("alert")).toHaveAttribute("id", "email-field-error");
  });

  it("forwards ref and defaults TextInput styling without error state", () => {
    const ref = createRef<HTMLInputElement>();
    render(<TextInput aria-label="Home name" ref={ref} />);
    expect(ref.current).toBeInstanceOf(HTMLInputElement);
    expect(ref.current).not.toHaveAttribute("aria-invalid", "true");
    expect(ref.current?.className).toContain("min-h-touch");
    expect(ref.current?.className).toContain("rounded-control");
  });

  it("forces aria-invalid='true' when hasError is set even if aria-invalid={false} is passed", () => {
    render(<TextInput aria-invalid={false} aria-label="Validated name" hasError />);
    expect(screen.getByLabelText("Validated name")).toHaveAttribute("aria-invalid", "true");
  });

  it("renders accessible Checkbox with 48px minimum touch target and toggles state", () => {
    const onChange = vi.fn();
    render(
      <Checkbox
        description="Checked every hour while enabled."
        id="cam-front"
        label="Front door"
        onChange={onChange}
      />,
    );

    const checkbox = screen.getByRole("checkbox", { name: /front door/i });
    expect(checkbox.closest("label")?.className).toContain("min-h-touch");
    fireEvent.click(checkbox);
    expect(onChange).toHaveBeenCalledTimes(1);
    expect(checkbox).toBeChecked();
    expect(screen.getByText("Checked every hour while enabled.")).toBeInTheDocument();
  });
});
