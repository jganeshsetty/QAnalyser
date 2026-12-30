import * as React from "react";
import { MARQUEE_ROWS, type MarqueeItem } from "./landingData";
import { RollButton } from "../ui/roll-button";
import { cn } from "../../lib/utils";

export interface IntegrationsMarqueeSectionProps {
  onOpenWorkspace: () => void;
}

export function IntegrationsMarqueeSection({
  onOpenWorkspace,
}: IntegrationsMarqueeSectionProps) {
  const [selected, setSelected] = React.useState<MarqueeItem>(
    MARQUEE_ROWS[0]![0]!, // CSV default
  );

  return (
    <section
      id="formats"
      className="scroll-mt-20 overflow-x-clip border-b border-border"
    >
      <div className="mx-auto max-w-[1440px] px-4 py-12 sm:px-6 sm:py-20 lg:px-10 lg:py-24">
        <div className="mb-8 sm:mb-10 flex flex-wrap items-end justify-between gap-4">
          <div className="max-w-xl space-y-3">
            <p className="qa-eyebrow">Supported files &amp; features</p>
            <h2 className="text-[clamp(1.6rem,4.5vw,3.1rem)] font-light leading-[1.08] tracking-[-0.035em] text-ink">
              Works with the files you already use
            </h2>
            <p className="text-sm sm:text-base text-ink-muted">
              Click any item below — CSV and ZIP archives are prioritized for the fastest, highest-accuracy cleaning.
            </p>
          </div>
          <span className="glass-surface px-3 py-1.5 font-mono text-[11px] text-ink">
            8 file types included
          </span>
        </div>

        {/* 3-row alternating infinite horizontal marquee inside a glassy framed container */}
        <div className="qa-marquee-viewport glass-surface space-y-2.5 overflow-hidden py-5">
          {MARQUEE_ROWS.map((row, rowIdx) => {
            const reverse = rowIdx === 1;
            const doubled = [...row, ...row];
            return (
              <div key={rowIdx} className="overflow-hidden">
                <div
                  className={cn(
                    "qa-marquee-track flex w-max gap-2.5",
                    reverse ? "qa-marquee-track-right" : "qa-marquee-track-left",
                  )}
                >
                  {doubled.map((item, idx) => {
                    const isDuplicate = idx >= row.length;
                    const isSelected = selected.id === item.id;
                    return (
                      <button
                        key={`${item.id}-${idx}`}
                        type="button"
                        tabIndex={isDuplicate ? -1 : 0}
                        aria-hidden={isDuplicate ? true : undefined}
                        onClick={() => setSelected(item)}
                        className={cn(
                          "inline-flex min-h-10 items-center gap-2 whitespace-nowrap border px-4 font-mono text-[11px] transition-all duration-150 hover:-translate-y-0.5",
                          isSelected
                            ? "border-[var(--border-frame)] bg-ink text-canvas"
                            : "border-[var(--border-frame)] bg-canvas/85 text-ink hover:bg-surface-muted",
                        )}
                      >
                        <span
                          className={cn(
                            "text-[9px] uppercase tracking-[0.08em]",
                            isSelected ? "text-canvas/75" : "text-ink-muted",
                          )}
                        >
                          {item.category}
                        </span>
                        <span>{item.label}</span>
                      </button>
                    );
                  })}
                </div>
              </div>
            );
          })}
        </div>

        {/* Clean plain-English detail bar */}
        <div className="mt-4 glass-surface flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4 px-4 sm:px-5 py-4">
          <p className="text-sm leading-relaxed text-ink min-w-0 break-words">
            <span className="font-mono text-xs font-medium uppercase tracking-[0.08em]">
              {selected.label}
            </span>
            <span className="mx-2 text-ink-muted">—</span>
            <span className="text-ink-muted">{selected.description}</span>
          </p>
          <RollButton variant="secondary" size="sm" onClick={onOpenWorkspace} className="w-full sm:w-auto">
            Upload a File
          </RollButton>
        </div>
      </div>
    </section>
  );
}
