import type { StatusTone } from "@/shared/design-tokens";
import { Icon, type IconName } from "@/components/ui/Icon";

type StatusBadgeProps = {
  tone: StatusTone;
  label: string;
  icon?: IconName;
  role?: "status";
  live?: "polite" | "off";
  className?: string;
};

const TONE_CLASSES: Record<StatusTone, string> = {
  ok: "bg-statusOkSoft text-statusOk",
  warn: "bg-statusWarnSoft text-statusWarn",
  danger: "bg-statusDangerSoft text-statusDanger",
  accent: "bg-accentSoft text-accent",
  neutral: "bg-surfaceSubtle text-inkMuted",
};

const DOT_CLASSES: Record<StatusTone, string> = {
  ok: "bg-statusOk",
  warn: "bg-statusWarn",
  danger: "bg-statusDanger",
  accent: "bg-accent",
  neutral: "bg-inkMuted",
};

export function StatusBadge({ tone, label, icon, role = "status", live, className }: StatusBadgeProps) {
  return (
    <span
      aria-live={live}
      className={`inline-flex items-center gap-1.5 rounded-pill px-3 py-1 text-sm font-semibold ${TONE_CLASSES[tone]}${className ? ` ${className}` : ""}`}
      role={role}
    >
      {icon !== undefined ? (
        <Icon name={icon} size={14} />
      ) : (
        <span aria-hidden="true" className={`h-2 w-2 rounded-pill ${DOT_CLASSES[tone]}`} />
      )}
      {label}
    </span>
  );
}
