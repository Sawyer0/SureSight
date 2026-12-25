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
          ? "inline-flex min-h-touch items-center justify-center gap-2 rounded-control px-3 font-semibold text-accent transition-colors hover:bg-accentSoft disabled:opacity-55 pressable"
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
