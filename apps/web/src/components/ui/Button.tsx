import type { ButtonHTMLAttributes, ReactNode } from "react";

export type ButtonVariant = "primary" | "secondary" | "danger" | "ghost";

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: ButtonVariant;
  children: ReactNode;
};

export function buttonClasses(variant: ButtonVariant = "primary", extra?: string): string {
  const base =
    variant === "primary"
      ? "button button-primary"
      : variant === "danger"
        ? "button button-danger"
        : variant === "ghost"
          ? "relative inline-flex min-h-[42px] items-center justify-center gap-1.5 rounded-pill px-2.5 text-sm font-semibold text-inkMuted transition-colors hover:text-ink disabled:cursor-not-allowed disabled:opacity-45 after:absolute after:inset-x-0 after:-inset-y-[3px] pressable"
          : "button button-secondary";
  return extra ? `${base} ${extra}` : base;
}

export function Button({ variant = "primary", className, type = "button", children, ...props }: ButtonProps) {
  return (
    <button className={buttonClasses(variant, className)} type={type} {...props}>
      {children}
    </button>
  );
}
