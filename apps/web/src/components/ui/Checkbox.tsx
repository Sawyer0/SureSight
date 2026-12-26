import { forwardRef, type InputHTMLAttributes, type ReactNode } from "react";

export type CheckboxProps = Omit<InputHTMLAttributes<HTMLInputElement>, "type"> & {
  label: ReactNode;
  description?: string;
};

export const Checkbox = forwardRef<HTMLInputElement, CheckboxProps>(function Checkbox(
  { label, description, className, id, disabled, ...props },
  ref,
) {
  return (
    <label
      className={`flex min-h-touch cursor-pointer items-start gap-3 py-2 text-ink transition-colors hover:text-accent ${disabled ? "cursor-not-allowed opacity-55" : ""}${className ? ` ${className}` : ""}`}
      htmlFor={id}
    >
      <input
        ref={ref}
        className="mt-0.5 h-5 w-5 shrink-0 accent-accent"
        disabled={disabled}
        id={id}
        type="checkbox"
        {...props}
      />
      <span className="flex min-w-0 flex-col">
        <span className="text-sm font-medium leading-6">{label}</span>
        {description !== undefined && (
          <span className="text-xs leading-5 text-inkMuted">{description}</span>
        )}
      </span>
    </label>
  );
});
