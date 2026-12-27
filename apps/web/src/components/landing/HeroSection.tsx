import { ArrowRight } from "lucide-react";
import type { ThemePreference } from "../../lib/theme";
import { DotWaveCanvas } from "../ui/dot-wave-canvas";
import { RollButton } from "../ui/roll-button";

export interface HeroSectionProps {
  theme: ThemePreference;
  onOpenWorkspace: () => void;
  onJumpToHowItWorks: () => void;
  hasSavedJobs: boolean;
  onOpenHistory: () => void;
}

export function HeroSection({
  theme,
  onOpenWorkspace,
  onJumpToHowItWorks,
  hasSavedJobs,
  onOpenHistory,
}: HeroSectionProps) {
  return (
    <section
      aria-label="QAnalysis introduction"
      className="relative flex min-h-[calc(100svh-64px)] max-h-[880px] w-full flex-col justify-end overflow-hidden border-b border-border"
    >
      {/* Dramatic rising 3D dot-matrix wave peak */}
      <div className="absolute inset-0 z-0">
        <DotWaveCanvas key={theme} theme={theme} />
      </div>

      {/* Crisp bottom-left hero stack */}
      <div className="relative z-10 mx-auto w-full max-w-[1440px] px-4 pb-10 pt-24 sm:px-8 sm:pb-14 lg:px-10 lg:pb-16">
        <div className="max-w-2xl space-y-6">
          <a
            href="#how-it-works"
            className="glass-surface glass-card-hover group inline-flex max-w-full items-center gap-2.5 px-2.5 py-1.5"
          >
            <span className="shrink-0 bg-ink px-1.5 py-0.5 font-mono text-[10px] font-semibold uppercase tracking-[0.1em] text-canvas">
              FREE
            </span>
            <span className="truncate text-xs text-ink">
              Clean messy spreadsheets &amp; folders — no account needed
            </span>
            <ArrowRight
              className="h-3.5 w-3.5 shrink-0 text-ink-muted transition-transform duration-150 group-hover:translate-x-1 group-hover:text-ink"
              aria-hidden="true"
            />
          </a>

          <h1 className="text-[clamp(2.4rem,6vw,4.75rem)] font-light leading-[1.03] tracking-[-0.04em] text-ink">
            Clean messy data.
            <br />
            Understand every fix.
          </h1>

          <p className="max-w-xl text-base sm:text-[17px] leading-[1.6] font-normal text-ink-muted">
            Upload a CSV, Excel sheet, or ZIP folder. QAnalysis fixes blanks,
            error text, dates, duplicates, and private details — then gives you
            clean files and an easy-to-read report.
          </p>

          <div className="flex flex-wrap items-center gap-3 pt-1">
            <RollButton
              variant="primary"
              size="lg"
              onClick={onOpenWorkspace}
              className="w-full sm:w-auto"
            >
              Start Cleaning
            </RollButton>
            <RollButton
              variant="secondary"
              size="lg"
              onClick={onJumpToHowItWorks}
              className="w-full sm:w-auto"
            >
              How It Works
            </RollButton>
            {hasSavedJobs && (
              <button
                type="button"
                onClick={onOpenHistory}
                className="min-h-11 sm:min-h-9 px-2 font-mono text-[11px] uppercase tracking-[0.1em] text-ink-muted underline underline-offset-4 transition-colors hover:text-ink"
              >
                Open saved job
              </button>
            )}
          </div>
        </div>
      </div>
    </section>
  );
}
