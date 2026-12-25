import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "../../lib/utils";

const buttonVariants = cva(
  "inline-flex items-center justify-center gap-2 whitespace-nowrap rounded-lg text-sm font-medium transition-[background-color,border-color,color,transform,box-shadow] duration-150 ease-out active:scale-[0.98] disabled:pointer-events-none disabled:opacity-50 select-none shrink-0",
  {
    variants: {
      variant: {
        default:
          "bg-accent text-accent-ink hover:bg-accent-hover shadow-[0_1px_2px_rgba(17,24,28,0.12)]",
        secondary:
          "bg-surface-solid text-ink border border-border hover:border-border-strong hover:bg-surface-muted",
        outline:
          "bg-transparent text-ink border border-border-strong hover:bg-surface-muted",
        ghost:
          "bg-transparent text-ink-muted hover:text-ink hover:bg-surface-muted",
        soft:
          "bg-accent-soft text-accent-text hover:brightness-95 dark:hover:brightness-110",
        destructive:
          "bg-danger-soft text-danger-text border border-danger/20 hover:bg-danger/15",
      },
      size: {
        default: "min-h-11 sm:min-h-9 px-4 py-2",
        sm: "min-h-10 sm:min-h-8 px-3 py-1.5 text-xs",
        lg: "min-h-11 px-5 py-2.5 text-base",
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
