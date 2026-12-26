import type { ReactNode } from "react";
import { buildThemeCssVars } from "./contrast";

type ThemeSpecimenProps = {
  theme: "light" | "dark";
  title?: string;
  children: ReactNode;
  className?: string;
};

export function ThemeSpecimen({
  theme,
  title = theme === "light" ? "Light" : "Dark",
  children,
  className,
}: ThemeSpecimenProps) {
  return (
    <div
      className={`min-w-0 rounded-card border border-line bg-bg p-4 text-ink sm:p-5${className ? ` ${className}` : ""}`}
      data-theme-specimen={theme}
      style={buildThemeCssVars(theme)}
    >
      <div className="mb-4 flex items-center justify-between border-b border-line pb-2">
        <span className="text-xs font-bold uppercase tracking-[0.12em] text-inkMuted">
          {title}
        </span>
        <span className="text-xs font-medium text-inkMuted tabular-nums">
          {theme === "light" ? "#F8F7F4" : "#15171C"}
        </span>
      </div>
      {children}
    </div>
  );
}
