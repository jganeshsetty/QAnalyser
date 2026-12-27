import * as React from "react";
import { cn } from "../../lib/utils";

export function Skeleton({
  className,
  ...props
}: React.HTMLAttributes<HTMLDivElement>) {
  return (
    <div
      aria-hidden="true"
      className={cn(
        "relative overflow-hidden rounded-none bg-surface-muted border border-border",
        "after:absolute after:inset-0 after:-translate-x-full after:animate-[qa-shimmer_1.6s_infinite] after:bg-gradient-to-r after:from-transparent after:via-surface-solid/60 after:to-transparent",
        className,
      )}
      {...props}
    />
  );
}
