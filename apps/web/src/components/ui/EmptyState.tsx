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
    <div className="flex flex-col items-center justify-center px-6 py-10 text-center">
      <div className="flex h-32 w-32 items-center justify-center rounded-pill bg-accentSoft">
        <Mascot decorative pose={pose} size={112} />
      </div>
      {title !== undefined && <h3 className="mt-4 text-lg font-bold tracking-tight text-ink">{title}</h3>}
      <p className="mt-1.5 max-w-sm text-sm leading-6 text-inkMuted">{description}</p>
      {action !== undefined && <div className="mt-5">{action}</div>}
    </div>
  );
}
