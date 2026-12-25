import { cn } from "../../lib/utils";

export interface BorderBeamProps {
  active?: boolean;
  durationSec?: number;
  className?: string;
}

/**
 * Subtle hairline moving beam used solely on the active running pipeline stage container.
 */
export function BorderBeam({
  active = false,
  durationSec = 3.2,
  className,
}: BorderBeamProps) {
  if (!active) return null;

  return (
    <div
      aria-hidden="true"
      className={cn(
        "pointer-events-none absolute inset-0 rounded-[inherit] border border-transparent no-print",
        "[mask-clip:padding-box,border-box] [mask-composite:intersect] [mask-image:linear-gradient(transparent,transparent),linear-gradient(#000,#000)]",
        className,
      )}
    >
      <div
        className="absolute aspect-square w-20 bg-gradient-to-l from-[var(--beam-color)] via-[var(--beam-tail)] to-transparent"
        style={{
          offsetPath: "rect(0 auto auto 0 round 14px)",
          offsetRotate: "auto",
          animation: `border-beam-travel ${durationSec}s linear infinite`,
        }}
      />
    </div>
  );
}
