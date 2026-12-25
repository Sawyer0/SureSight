import type { HTMLAttributes, ReactNode } from "react";

type CardProps = HTMLAttributes<HTMLElement> & {
  as?: "section" | "article" | "div";
  subtle?: boolean;
  children: ReactNode;
};

export function Card({ as = "section", subtle = false, className, children, ...props }: CardProps) {
  const Component = as;
  const surface = subtle
    ? "rounded-card border border-line bg-surfaceSubtle"
    : "card";
  return (
    <Component className={`${surface}${className ? ` ${className}` : ""}`} {...props}>
      {children}
    </Component>
  );
}
