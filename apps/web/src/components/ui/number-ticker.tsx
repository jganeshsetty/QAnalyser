import * as React from "react";
import { cn } from "../../lib/utils";

export interface NumberTickerProps {
  value: number;
  decimals?: number;
  durationMs?: number;
  prefix?: string;
  suffix?: string;
  className?: string;
}

export function NumberTicker({
  value,
  decimals = 0,
  durationMs = 420,
  prefix = "",
  suffix = "",
  className,
}: NumberTickerProps) {
  const safeTarget = Number.isFinite(value) ? value : 0;
  const [display, setDisplay] = React.useState<number>(safeTarget);
  const previousRef = React.useRef<number>(safeTarget);

  React.useEffect(() => {
    const prefersReduced =
      typeof window !== "undefined" &&
      window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

    if (prefersReduced || previousRef.current === safeTarget) {
      previousRef.current = safeTarget;
      setDisplay(safeTarget);
      return;
    }

    const from = previousRef.current;
    const delta = safeTarget - from;
    const start = performance.now();
    let rafId = 0;

    const tick = (now: number) => {
      const elapsed = now - start;
      const t = Math.min(1, elapsed / durationMs);
      const eased = 1 - Math.pow(1 - t, 3);
      const next = from + delta * eased;
      setDisplay(next);
      if (t < 1) {
        rafId = window.requestAnimationFrame(tick);
      } else {
        previousRef.current = safeTarget;
      }
    };

    rafId = window.requestAnimationFrame(tick);
    return () => {
      window.cancelAnimationFrame(rafId);
      previousRef.current = safeTarget;
    };
  }, [safeTarget, durationMs]);

  const formatted =
    decimals > 0
      ? display.toLocaleString("en-US", {
          minimumFractionDigits: decimals,
          maximumFractionDigits: decimals,
        })
      : Math.round(display).toLocaleString("en-US");

  return (
    <span className={cn("tabular-nums", className)}>
      {prefix}
      {formatted}
      {suffix}
    </span>
  );
}
