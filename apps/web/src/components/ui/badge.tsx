import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "../../lib/utils";

const badgeVariants = cva(
  "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium whitespace-nowrap transition-colors",
  {
    variants: {
      variant: {
        neutral: "border-border bg-surface-muted text-ink-muted",
        accent: "border-accent/20 bg-accent-soft text-accent-text",
        success: "border-success/20 bg-success-soft text-success-text",
        warning: "border-warning/25 bg-warning-soft text-warning-text",
        danger: "border-danger/25 bg-danger-soft text-danger-text",
        outline: "border-border-strong bg-transparent text-ink",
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
