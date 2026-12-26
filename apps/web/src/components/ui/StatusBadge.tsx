import type { StatusTone } from "@/shared/design-tokens";
import type { IconName } from "@/components/ui/Icon";

type StatusBadgeProps = {
  tone: StatusTone;
  label: string;
  /** @deprecated Content icons are intentionally omitted (text-first status labels). */
  icon?: IconName;
  role?: "status";
  live?: "polite" | "off";
  className?: string;
};

const TONE_CLASSES: Record<StatusTone, string> = {
  ok: "text-statusOk",
  warn: "text-statusWarn",
  danger: "text-statusDanger",
  accent: "text-accent",
  neutral: "text-inkMuted",
};

export function StatusBadge({ tone, label, role = "status", live, className }: StatusBadgeProps) {
  return (
    <span
      aria-live={live}
      className={`inline-flex items-center text-sm font-semibold ${TONE_CLASSES[tone]}${className ? ` ${className}` : ""}`}
      role={role}
    >
      {label}
    </span>
  );
}
