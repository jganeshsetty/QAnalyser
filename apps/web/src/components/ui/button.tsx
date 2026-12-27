import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "../../lib/utils";

const buttonVariants = cva(
  "inline-flex items-center justify-center gap-2 whitespace-nowrap rounded-none border text-xs font-mono uppercase tracking-[0.06em] transition-[background-color,border-color,color,transform] duration-150 ease-out active:scale-[0.985] disabled:pointer-events-none disabled:opacity-45 select-none shrink-0",
  {
    variants: {
      variant: {
        default:
          "border-ink bg-ink text-canvas hover:bg-accent-hover hover:border-accent-hover",
        secondary:
          "border-[var(--border-frame)] bg-surface text-ink backdrop-blur-md hover:bg-canvas hover:shadow-[2px_2px_0_0_var(--border-frame)]",
        outline:
          "border-[var(--border-frame)] bg-transparent text-ink hover:bg-ink hover:text-canvas",
        ghost:
          "border-transparent bg-transparent text-ink-muted hover:text-ink hover:border-[var(--border-subtle)] hover:bg-surface-muted",
        soft:
          "border-[var(--border-subtle)] bg-surface-muted text-ink hover:border-[var(--border-frame)]",
        destructive:
          "border-[var(--border-frame)] bg-canvas text-ink hover:bg-ink hover:text-canvas",
      },
      size: {
        default: "min-h-11 sm:min-h-9 px-4 py-2",
        sm: "min-h-10 sm:min-h-8 px-3 py-1.5 text-[11px]",
        lg: "min-h-11 px-5 py-2.5 text-xs",
        icon: "h-11 w-11 sm:h-9 sm:w-9",
      },
    },
    defaultVariants: {
      variant: "default",
      size: "default",
    },
  },
);

export interface ButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {}

export const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant, size, type = "button", ...props }, ref) => {
    return (
      <button
        ref={ref}
        type={type}
        className={cn(buttonVariants({ variant, size }), className)}
        {...props}
      />
    );
  },
);
Button.displayName = "Button";

export { buttonVariants };
