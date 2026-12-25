import { forwardRef, type InputHTMLAttributes } from "react";

export type TextInputProps = InputHTMLAttributes<HTMLInputElement> & {
  hasError?: boolean;
};

export const TextInput = forwardRef<HTMLInputElement, TextInputProps>(function TextInput(
  { hasError = false, className, type = "text", "aria-invalid": ariaInvalid, ...props },
  ref,
) {
  const borderClass = hasError ? "border-statusDanger" : "border-line";
  return (
    <input
      {...props}
      ref={ref}
      aria-invalid={hasError ? true : ariaInvalid}
      className={`min-h-touch w-full rounded-control border ${borderClass} bg-surface px-3.5 py-2.5 text-base text-ink placeholder:text-inkMuted transition-colors focus:border-focusRing disabled:cursor-not-allowed disabled:opacity-55${className ? ` ${className}` : ""}`}
      type={type}
    />
  );
});
