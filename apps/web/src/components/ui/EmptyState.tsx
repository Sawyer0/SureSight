import type { ReactNode } from "react";
import { Mascot, type MascotPose } from "@/components/ui/Mascot";

type EmptyStateProps = {
  pose?: MascotPose;
  title?: string;
  description: string;
  action?: ReactNode;
};

export function EmptyState({ pose = "clear", title, description, action }: EmptyStateProps) {
  return (
    <div className="flex flex-col items-center justify-center rounded-card border border-dashed border-line bg-surfaceSubtle px-6 py-8 text-center">
      <Mascot decorative pose={pose} size={88} />
      {title !== undefined && <h3 className="mt-3 text-base font-bold text-ink">{title}</h3>}
      <p className="mt-1.5 max-w-sm text-sm leading-6 text-inkMuted">{description}</p>
      {action !== undefined && <div className="mt-4">{action}</div>}
    </div>
  );
}
