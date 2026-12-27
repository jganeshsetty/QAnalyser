import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "../../lib/utils";

const rollButtonVariants = cva(
  "group/roll inline-flex max-w-full items-center justify-center gap-2 sm:gap-2.5 whitespace-nowrap rounded-none border font-mono text-[11px] font-medium uppercase tracking-[0.09em] sm:tracking-[0.11em] transition-[background-color,border-color,color,transform,box-shadow] duration-180 ease-out hover:-translate-y-0.5 active:translate-y-0 active:scale-[0.985] disabled:pointer-events-none disabled:opacity-45 select-none shrink-0",
  {
    variants: {
      variant: {
        primary:
          "border-[var(--border-frame)] bg-ink text-canvas hover:bg-accent-hover hover:shadow-[3px_3px_0_0_var(--border-frame)]",
        secondary:
          "border-[var(--border-frame)] bg-surface text-ink backdrop-blur-md hover:bg-canvas hover:shadow-[3px_3px_0_0_var(--border-frame)]",
        outline:
          "border-[var(--border-frame)] bg-transparent text-ink hover:bg-ink hover:text-canvas",
        ghost:
          "border-transparent bg-transparent text-ink-muted hover:text-ink hover:bg-surface-muted",
      },
      size: {
        sm: "min-h-10 sm:min-h-8 px-3.5 py-1.5 text-[10px]",
        default: "min-h-11 sm:min-h-9 px-4 py-2 text-[11px]",
        lg: "min-h-12 sm:min-h-11 px-5 py-2.5 text-[11px]",
      },
    },
    defaultVariants: {
      variant: "primary",
      size: "default",
    },
  },
);

export function TripleChevron({ className }: { className?: string }) {
  return (
    <span
      aria-hidden="true"
      data-roll-chevrons="true"
      className={cn("inline-flex items-center -space-x-[3px]", className)}
    >
      {[0, 1, 2].map((idx) => (
        <svg
          key={idx}
          width="7"
          height="9"
          viewBox="0 0 7 9"
          fill="none"
          className="transition-transform duration-200 ease-out group-hover/roll:translate-x-[2px]"
          style={{ transitionDelay: `${idx * 30}ms` }}
        >
          <path
            d="M1.25 1L5.25 4.5L1.25 8"
            stroke="currentColor"
            strokeWidth="1.4"
            strokeLinecap="square"
            strokeLinejoin="miter"
          />
        </svg>
      ))}
    </span>
  );
}

export interface RollButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof rollButtonVariants> {
  showChevrons?: boolean;
}

/**
 * Signature sharp-cornered CTA button with vertical slot-machine hover roll
 * and right-aligned triple chevrons (>>>).
 */
export const RollButton = React.forwardRef<HTMLButtonElement, RollButtonProps>(
  (
    {
      className,
      variant,
      size,
      type = "button",
      showChevrons = true,
      children,
      ...props
    },
    ref,
  ) => {
    return (
      <button
        ref={ref}
        type={type}
        data-roll-button="true"
        className={cn(rollButtonVariants({ variant, size }), className)}
        {...props}
      >
        <span className="relative inline-grid overflow-hidden leading-[1.2]">
          <span className="col-start-1 row-start-1 block transition-transform duration-200 ease-out group-hover/roll:-translate-y-full group-focus-visible/roll:-translate-y-full">
            {children}
          </span>
          <span
            aria-hidden="true"
            data-slot-clone="true"
            className="col-start-1 row-start-1 block translate-y-full transition-transform duration-200 ease-out group-hover/roll:translate-y-0 group-focus-visible/roll:translate-y-0"
          >
            {children}
          </span>
        </span>
        {showChevrons && <TripleChevron />}
      </button>
    );
  },
);
RollButton.displayName = "RollButton";

export { rollButtonVariants };
