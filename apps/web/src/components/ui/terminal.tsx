import * as React from "react";
import { cn } from "../../lib/utils";

export interface TerminalProps extends React.HTMLAttributes<HTMLDivElement> {
  title?: string;
  trailing?: React.ReactNode;
}

/**
 * Sharp monochrome terminal frame matching the Swarm Event Stream aesthetic.
 */
export function Terminal({
  title = "event.stream",
  trailing,
  className,
  children,
  ...props
}: TerminalProps) {
  return (
    <div
      className={cn(
        "overflow-hidden rounded-none border border-[var(--border-frame)] bg-surface backdrop-blur-md",
        className,
      )}
      {...props}
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-frame)] bg-surface-muted px-4 py-2.5">
        <div className="flex items-center gap-2.5">
          <span
            className="h-1.5 w-1.5 rounded-none bg-ink"
            aria-hidden="true"
          />
          <span className="font-mono text-[10px] font-medium uppercase tracking-[0.12em] text-ink-muted">
            {title}
          </span>
        </div>
        {trailing}
      </div>
      <div className="font-mono text-xs">{children}</div>
    </div>
  );
}
