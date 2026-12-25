import type { ReactNode } from "react";

export function fieldHintId(id: string): string {
  return `${id}-hint`;
}

export function fieldErrorId(id: string): string {
  return `${id}-error`;
}

type FieldProps = {
  id: string;
  label: string;
  hint?: string;
  error?: string;
  required?: boolean;
  className?: string;
  children: ReactNode;
};

export function Field({
  id,
  label,
  hint,
  error,
  required = false,
  className,
  children,
}: FieldProps) {
  return (
    <div className={`flex flex-col gap-1.5${className ? ` ${className}` : ""}`}>
      <label className="text-sm font-semibold text-ink" htmlFor={id}>
        {label}
        {required && (
          <span aria-hidden="true" className="ml-0.5 text-statusDanger">
            *
          </span>
        )}
      </label>
      {children}
      {hint !== undefined && (
        <p className="text-xs leading-5 text-inkMuted" id={fieldHintId(id)}>
          {hint}
        </p>
      )}
      {error !== undefined && (
        <p
          className="text-xs font-medium leading-5 text-statusDanger"
          id={fieldErrorId(id)}
          role="alert"
        >
          {error}
        </p>
      )}
    </div>
  );
}
