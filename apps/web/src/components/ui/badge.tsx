import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "../../lib/utils";

const badgeVariants = cva(
  "inline-flex items-center gap-1.5 rounded-none border px-2 py-0.5 font-mono text-[10px] font-medium uppercase tracking-[0.06em] whitespace-nowrap transition-colors",
  {
    variants: {
      variant: {
        neutral: "border-[var(--border-subtle)] bg-surface-muted text-ink",
        accent: "border-[var(--border-frame)] bg-ink text-canvas",
        success: "border-[var(--border-frame)] bg-canvas text-ink",
        warning: "border-dashed border-[var(--border-frame)] bg-surface-muted text-ink",
        danger: "border-[var(--border-frame)] bg-ink text-canvas font-semibold",
        outline: "border-[var(--border-frame)] bg-transparent text-ink",
      },
    },
    defaultVariants: {
      variant: "neutral",
    },
  },
);

export interface BadgeProps
  extends React.HTMLAttributes<HTMLSpanElement>,
    VariantProps<typeof badgeVariants> {}

export function Badge({ className, variant, ...props }: BadgeProps) {
  return (
    <span className={cn(badgeVariants({ variant }), className)} {...props} />
  );
}
