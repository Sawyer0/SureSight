import type { ReactNode } from "react";
import type { StatusTone } from "@/shared/design-tokens";

type InlineAlertProps = {
  tone?: Extract<StatusTone, "ok" | "warn" | "danger" | "accent">;
  role?: "status" | "alert";
  live?: "polite" | "assertive";
  action?: ReactNode;
  children: ReactNode;
  className?: string;
};

const CONTAINER_CLASSES: Record<NonNullable<InlineAlertProps["tone"]>, string> = {
  ok: "inline-flex max-w-full items-center gap-3 rounded-pill bg-ink px-4 py-2.5 text-sm font-semibold text-bg shadow-card",
  warn: "flex items-center justify-between gap-4 rounded-2xl border border-line bg-surface px-4 py-3 text-sm leading-6 text-ink",
  danger: "flex items-center justify-between gap-4 rounded-2xl border border-line bg-surface px-4 py-3 text-sm leading-6 text-ink",
  accent: "flex items-center justify-between gap-4 rounded-2xl border border-line bg-surface px-4 py-3 text-sm leading-6 text-ink",
};

const TEXT_CLASSES: Record<NonNullable<InlineAlertProps["tone"]>, string> = {
  ok: "min-w-0",
  warn: "min-w-0 flex-1 font-medium text-statusWarn",
  danger: "min-w-0 flex-1 font-medium text-statusDanger",
  accent: "min-w-0 flex-1 font-medium text-ink",
};

export function InlineAlert({
  tone = "warn",
  role = tone === "danger" || tone === "warn" ? "alert" : "status",
  live,
  action,
  children,
  className,
}: InlineAlertProps) {
  return (
    <div className={`${CONTAINER_CLASSES[tone]}${className ? ` ${className}` : ""}`}>
      <div aria-live={live} className={TEXT_CLASSES[tone]} role={role}>
        {children}
      </div>
      {action !== undefined && <div className="shrink-0">{action}</div>}
    </div>
  );
}
