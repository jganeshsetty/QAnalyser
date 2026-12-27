import * as React from "react";
import { AnimatePresence, motion } from "motion/react";
import { X } from "lucide-react";
import { cn } from "../../lib/utils";

export interface SheetProps {
  open: boolean;
  onClose: () => void;
  title: string;
  description?: string;
  side?: "right" | "bottom";
  children: React.ReactNode;
  className?: string;
}

/**
 * Accessible sharp monochrome Sheet (side drawer / mobile bottom sheet).
 */
export function Sheet({
  open,
  onClose,
  title,
  description,
  side = "bottom",
  children,
  className,
}: SheetProps) {
  React.useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  const isBottom = side === "bottom";

  return (
    <AnimatePresence>
      {open && (
        <div
          className="fixed inset-0 z-50 no-print"
          role="dialog"
          aria-modal="true"
          aria-label={title}
        >
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.16 }}
            onClick={onClose}
            className="absolute inset-0 bg-[var(--backdrop-scrim)] backdrop-blur-[2px]"
          />
          <motion.div
            initial={isBottom ? { y: "100%" } : { x: "100%" }}
            animate={isBottom ? { y: 0 } : { x: 0 }}
            exit={isBottom ? { y: "100%" } : { x: "100%" }}
            transition={{ duration: 0.22, ease: [0.22, 1, 0.36, 1] }}
            className={cn(
              "glass-surface-elevated absolute flex flex-col rounded-none",
              isBottom
                ? "inset-x-0 bottom-0 max-h-[85svh] border-b-0 border-x-0 border-t border-border-strong"
                : "inset-y-0 right-0 w-full max-w-md border-r-0 border-y-0 border-l border-border-strong",
              className,
            )}
          >
            <div className="flex items-start justify-between gap-3 border-b border-border px-5 py-4">
              <div className="min-w-0">
                <h2 className="text-base font-medium tracking-[-0.02em] text-ink truncate">
                  {title}
                </h2>
                {description && (
                  <p className="mt-0.5 text-xs text-ink-muted">{description}</p>
                )}
              </div>
              <button
                type="button"
                onClick={onClose}
                aria-label="Close panel"
                className="inline-flex h-11 w-11 sm:h-8 sm:w-8 shrink-0 items-center justify-center rounded-none border border-border bg-surface-solid text-ink-muted transition-colors hover:border-ink hover:text-ink"
              >
                <X className="h-4 w-4" aria-hidden="true" />
              </button>
            </div>
            <div className="flex-1 overflow-y-auto px-5 py-4">{children}</div>
          </motion.div>
        </div>
      )}
    </AnimatePresence>
  );
}
