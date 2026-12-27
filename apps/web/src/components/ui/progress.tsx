import { cn } from "../../lib/utils";

export interface ProgressProps {
  value: number;
  max?: number;
  label?: string;
  tone?: "accent" | "success" | "warning" | "danger";
  size?: "sm" | "md";
  className?: string;
}

const TONE_CLASS: Record<NonNullable<ProgressProps["tone"]>, string> = {
  accent: "bg-ink",
  success: "bg-ink",
  warning: "bg-ink-muted",
  danger: "bg-ink",
};

export function Progress({
  value,
  max = 100,
  label,
  tone = "accent",
  size = "md",
  className,
}: ProgressProps) {
  const safeMax = max > 0 ? max : 100;
  const pct = Math.max(0, Math.min(100, (value / safeMax) * 100));

  return (
    <div
      role="progressbar"
      aria-valuenow={Math.round(pct)}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-label={label}
      className={cn(
        "relative w-full overflow-hidden rounded-none border border-[var(--border-frame)] bg-surface-muted",
        size === "sm" ? "h-1.5" : "h-2",
        className,
      )}
    >
      <div
        className={cn(
          "h-full rounded-none transition-[width] duration-300 ease-out",
          TONE_CLASS[tone],
        )}
        style={{ width: `${pct}%` }}
      />
    </div>
  );
}
