import * as React from "react";
import { RotateCcw, Sparkles } from "lucide-react";
import { CORE_FIX_CARDS, type CoreFixCard } from "./landingData";
import { RollButton } from "../ui/roll-button";
import { cn } from "../../lib/utils";

export interface WhatItFixesSectionProps {
  onOpenWorkspace: () => void;
}

export function WhatItFixesSection({
  onOpenWorkspace,
}: WhatItFixesSectionProps) {
  const [selectedId, setSelectedId] =
    React.useState<CoreFixCard["id"]>("missing");
  const [showCleaned, setShowCleaned] = React.useState(true);

  const selected =
    CORE_FIX_CARDS.find((c) => c.id === selectedId) ?? CORE_FIX_CARDS[0]!;

  return (
    <section
      id="features"
      className="scroll-mt-20 border-b border-border"
    >
      <div className="mx-auto max-w-[1440px] px-4 py-12 sm:px-6 sm:py-20 lg:px-10 lg:py-24">
        <div className="mb-8 sm:mb-10 flex flex-wrap items-end justify-between gap-4">
          <div className="max-w-xl space-y-3">
            <p className="qa-eyebrow">What it fixes</p>
            <h2 className="text-[clamp(1.6rem,4.5vw,3.1rem)] font-light leading-[1.08] tracking-[-0.035em] text-ink">
              The four common problems QAnalysis cleans up
            </h2>
          </div>
          <p className="max-w-sm text-sm text-ink-muted">
            Select any card below to see a tiny before-and-after example.
          </p>
        </div>

        {/* 4 Interactive Glass Cards with hover lift & crisp border effect */}
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          {CORE_FIX_CARDS.map((card) => {
            const active = card.id === selectedId;
            return (
              <button
                key={card.id}
                type="button"
                onClick={() => {
                  setSelectedId(card.id);
                  setShowCleaned(true);
                }}
                aria-pressed={active}
                className={cn(
                  "glass-surface glass-card-hover group relative flex h-full flex-col justify-between p-6 text-left",
                  active && "border-ink bg-surface-solid ring-1 ring-inset ring-ink",
                )}
              >
                <span
                  aria-hidden="true"
                  className={cn(
                    "absolute inset-x-0 top-0 h-[2px] origin-left bg-ink transition-transform duration-200",
                    active ? "scale-x-100" : "scale-x-0 group-hover:scale-x-100",
                  )}
                />
                <div className="space-y-3">
                  <span className="font-mono text-[11px] font-medium text-ink-muted">
                    {card.number}
                  </span>
                  <h3 className="text-lg font-normal tracking-[-0.02em] text-ink">
                    {card.title}
                  </h3>
                  <p className="text-sm leading-relaxed text-ink-muted">
                    {card.summary}
                  </p>
                </div>
                <span className="mt-5 inline-flex font-mono text-[10px] uppercase tracking-[0.1em] text-ink">
                  {active ? "Showing example ↓" : "Preview example →"}
                </span>
              </button>
            );
          })}
        </div>

        {/* Clean generic before/after example table */}
        <div className="mt-6 glass-surface overflow-hidden">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border px-5 py-3.5 sm:px-6">
            <div className="flex flex-wrap items-center gap-2.5">
              <span className="border border-[var(--border-frame)] bg-canvas px-2 py-0.5 font-mono text-[10px] uppercase tracking-[0.08em] text-ink">
                Example
              </span>
              <span className="text-sm text-ink">{selected.exampleNote}</span>
            </div>

            <button
              type="button"
              onClick={() => setShowCleaned((v) => !v)}
              className="inline-flex min-h-10 sm:min-h-8 w-full sm:w-auto justify-center items-center gap-2 border border-[var(--border-frame)] bg-canvas px-3.5 font-mono text-[11px] uppercase tracking-[0.08em] text-ink transition-colors hover:bg-ink hover:text-canvas"
            >
              {showCleaned ? (
                <>
                  <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
                  Show messy input
                </>
              ) : (
                <>
                  <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
                  Show cleaned result
                </>
              )}
            </button>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full min-w-[480px] text-left text-sm">
              <thead className="border-b border-border bg-surface-muted font-mono text-[10px] uppercase tracking-[0.08em] text-ink-muted">
                <tr>
                  <th className="px-6 py-3">{selected.columns[0]}</th>
                  <th className="px-4 py-3">{selected.columns[1]}</th>
                  <th className="px-4 py-3">{selected.columns[2]}</th>
                  <th className="px-6 py-3 text-right">What happened</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border font-mono text-xs">
                {selected.rows.map((row, idx) => (
                  <tr
                    key={`${selected.id}-${idx}`}
                    className="transition-colors hover:bg-surface-muted"
                  >
                    <td className="px-6 py-3.5 text-ink">{row.a}</td>
                    <td className="px-4 py-3.5 text-ink-muted">{row.b}</td>
                    <td className="px-4 py-3.5">
                      <span
                        className={cn(
                          "inline-flex border px-2 py-0.5 transition-colors",
                          showCleaned
                            ? "border-ink bg-ink text-canvas"
                            : "border-dashed border-border-strong bg-canvas text-ink",
                        )}
                      >
                        {showCleaned ? row.clean : row.dirty}
                      </span>
                    </td>
                    <td className="px-6 py-3.5 text-right font-sans text-xs text-ink-muted">
                      {row.why}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        <div className="mt-6 flex justify-end">
          <RollButton variant="primary" size="lg" onClick={onOpenWorkspace}>
            Clean Your Own File
          </RollButton>
        </div>
      </div>
    </section>
  );
}
