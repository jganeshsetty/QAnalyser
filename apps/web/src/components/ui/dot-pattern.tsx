import * as React from "react";
import { cn } from "../../lib/utils";

export interface DotPatternProps extends React.SVGProps<SVGSVGElement> {
  width?: number;
  height?: number;
  cx?: number;
  cy?: number;
  cr?: number;
}

/**
 * Quiet architectural dot grid backdrop inspired by Magic UI DotPattern.
 */
export function DotPattern({
  width = 22,
  height = 22,
  cx = 1.2,
  cy = 1.2,
  cr = 1.1,
  className,
  ...props
}: DotPatternProps) {
  const id = React.useId();
  return (
    <svg
      aria-hidden="true"
      className={cn(
        "pointer-events-none absolute inset-0 h-full w-full fill-[var(--dot-ink)] no-print",
        className,
      )}
      {...props}
    >
      <defs>
        <pattern
          id={id}
          width={width}
          height={height}
          patternUnits="userSpaceOnUse"
          patternContentUnits="userSpaceOnUse"
        >
          <circle cx={cx} cy={cy} r={cr} />
        </pattern>
      </defs>
      <rect width="100%" height="100%" strokeWidth={0} fill={`url(#${id})`} />
    </svg>
  );
}
