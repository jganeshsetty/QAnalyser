import * as React from "react";
import { cn } from "../../lib/utils";

export function BentoGrid({
  className,
  children,
  ...props
}: React.HTMLAttributes<HTMLDivElement>) {
  return (
    <div
      className={cn(
        "grid w-full grid-cols-1 gap-px border border-border bg-border md:grid-cols-6",
        className,
      )}
      {...props}
    >
      {children}
    </div>
  );
}

export interface BentoCardProps extends React.HTMLAttributes<HTMLDivElement> {
  title: string;
  description: string;
  icon: React.ReactNode;
  eyebrow?: string;
  visual?: React.ReactNode;
}

export function BentoCard({
  title,
  description,
  icon,
  eyebrow,
  visual,
  className,
  ...props
}: BentoCardProps) {
  return (
    <div
      className={cn(
        "group relative flex flex-col justify-between overflow-hidden rounded-none bg-surface p-5 sm:p-6 transition-colors duration-150 ease-out hover:bg-surface-muted",
        className,
      )}
      {...props}
    >
      {visual && <div className="mb-4">{visual}</div>}
      <div className="space-y-2 mt-auto">
        <div className="flex items-center gap-2 text-ink">
          <span className="flex h-7 w-7 items-center justify-center border border-border-strong bg-canvas">
            {icon}
          </span>
          {eyebrow && <span className="qa-eyebrow">{eyebrow}</span>}
        </div>
        <h3 className="text-md font-normal tracking-[-0.02em] text-ink">
          {title}
        </h3>
        <p className="text-sm leading-relaxed text-ink-muted">{description}</p>
      </div>
    </div>
  );
}
