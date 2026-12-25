import type { ReactNode } from "react";
import type { StatusTone } from "@/shared/design-tokens";
import { Icon, type IconName } from "@/components/ui/Icon";

type InlineAlertProps = {
  tone?: Extract<StatusTone, "ok" | "warn" | "danger" | "accent">;
  role?: "status" | "alert";
  live?: "polite" | "assertive";
  children: ReactNode;
  className?: string;
};

const ALERT_CLASSES: Record<NonNullable<InlineAlertProps["tone"]>, string> = {
  ok: "border-statusOk/25 bg-statusOkSoft text-statusOk",
  warn: "border-statusWarn/25 bg-statusWarnSoft text-statusWarn",
  danger: "border-statusDanger/25 bg-statusDangerSoft text-statusDanger",
  accent: "border-accent/25 bg-accentSoft text-ink",
};

const ALERT_ICONS: Record<NonNullable<InlineAlertProps["tone"]>, IconName> = {
  ok: "check",
  warn: "alert",
  danger: "alert",
  accent: "shield",
};

export function InlineAlert({
  tone = "warn",
  role = tone === "danger" || tone === "warn" ? "alert" : "status",
  live,
  children,
  className,
}: InlineAlertProps) {
  return (
    <div
      className={`flex items-start gap-2.5 rounded-control border px-4 py-3 text-sm font-medium ${ALERT_CLASSES[tone]}${className ? ` ${className}` : ""}`}
    >
      <Icon className="mt-0.5 shrink-0" name={ALERT_ICONS[tone]} size={18} />
      <div aria-live={live} className="min-w-0 flex-1" role={role}>
        {children}
      </div>
    </div>
  );
}
