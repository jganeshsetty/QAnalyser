import { ArrowRight, Check } from "lucide-react";
import { PROCESS_OVERVIEW_ROWS, PROJECT_STEPS } from "./landingData";
import { RollButton } from "../ui/roll-button";

export interface HowItWorksSectionProps {
  onOpenWorkspace: () => void;
}

export function HowItWorksSection({ onOpenWorkspace }: HowItWorksSectionProps) {
  return (
    <section
      id="how-it-works"
      className="scroll-mt-20 border-b border-border"
    >
      <div className="mx-auto max-w-[1440px] px-4 py-12 sm:px-6 sm:py-20 lg:px-10 lg:py-24">
        <div className="grid gap-10 sm:gap-12 lg:grid-cols-[1.05fr_0.95fr] lg:items-start lg:gap-16">
          {/* Left: Plain-English explanation of the entire project */}
          <div className="space-y-6 sm:space-y-8 min-w-0">
            <div className="space-y-3">
              <p className="qa-eyebrow">How it works</p>
              <h2 className="text-[clamp(1.6rem,4.5vw,3.1rem)] font-light leading-[1.08] tracking-[-0.035em] text-ink">
                Turn messy files into clean, ready-to-use data in 3 steps
              </h2>
              <p className="max-w-xl text-sm sm:text-base leading-relaxed text-ink-muted">
                Best for CSV and Excel (.xlsx) datasets under 1 GB — pack multiple tables or large exports as a ZIP file. QAnalysis cleans blanks, typos, dates, and duplicate rows with &gt; 90% verified accuracy, without making you write code.
              </p>
            </div>

            <div className="space-y-3">
              {PROJECT_STEPS.map((step) => (
                <div
                  key={step.number}
                  className="glass-surface glass-card-hover group p-5 sm:p-6"
                >
                  <div className="flex items-start gap-4">
                    <span className="flex h-8 w-8 shrink-0 items-center justify-center border border-border-strong bg-canvas font-mono text-xs font-medium text-ink transition-colors duration-200 group-hover:bg-ink group-hover:text-canvas">
                      {step.number}
                    </span>
                    <div className="space-y-1.5 min-w-0">
                      <h3 className="text-base font-medium text-ink">
                        {step.title}
                      </h3>
                      <p className="text-sm leading-relaxed text-ink-muted">
                        {step.summary}
                      </p>
                      <p className="pt-0.5 font-mono text-[11px] text-ink">
                        {step.detail}
                      </p>
                    </div>
                  </div>
                </div>
              ))}
            </div>
          </div>

          {/* Right: Clean glassy pipeline checklist card */}
          <div className="glass-surface p-5 sm:p-8 space-y-6 lg:sticky lg:top-24 min-w-0">
            <div className="flex items-center justify-between gap-3 border-b border-border pb-4">
              <div>
                <p className="qa-eyebrow text-[10px]">What happens after upload</p>
                <h3 className="mt-1 text-lg font-normal text-ink">
                  Every step shown live
                </h3>
              </div>
              <span className="border border-ink bg-ink px-2 py-0.5 font-mono text-[10px] uppercase tracking-[0.08em] text-canvas shrink-0">
                4 stages
              </span>
            </div>

            <ol className="space-y-3">
              {PROCESS_OVERVIEW_ROWS.map((item) => (
                <li
                  key={item.step}
                  className="group flex items-start justify-between gap-4 border border-border bg-canvas/70 px-4 py-3.5 transition-all duration-200 hover:border-ink hover:translate-x-0.5"
                >
                  <div className="flex items-start gap-3 min-w-0">
                    <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center border border-border-strong font-mono text-[10px] text-ink transition-colors group-hover:bg-ink group-hover:text-canvas">
                      <Check className="h-3 w-3" aria-hidden="true" />
                    </span>
                    <div className="min-w-0">
                      <p className="text-sm font-medium text-ink">
                        {item.step}. {item.title}
                      </p>
                      <p className="text-xs leading-relaxed text-ink-muted">
                        {item.subtitle}
                      </p>
                    </div>
                  </div>
                </li>
              ))}
            </ol>

            <div className="border-t border-border pt-5 flex flex-wrap items-center justify-between gap-3">
              <p className="text-xs text-ink-muted">
                No technical setup required.
              </p>
              <RollButton variant="primary" size="sm" onClick={onOpenWorkspace}>
                Try It Now
              </RollButton>
            </div>
          </div>
        </div>

        {/* Simple takeaway strip */}
        <div className="mt-10 grid gap-3 sm:grid-cols-3">
          {[
            { label: "> 90% verified accuracy", text: "Automated checks and metadata-only AI review validate every fix." },
            { label: "Safe by default", text: "Original files stay untouched, valid decimals keep precision, and good IDs stay text." },
            { label: "ZIP-ready & 12h auto-delete", text: "Multi-table ZIPs clean per table and temporary files purge after 12 hours." },
          ].map((note) => (
            <div
              key={note.label}
              className="glass-surface glass-card-hover flex items-start gap-3 px-5 py-4"
            >
              <ArrowRight className="mt-0.5 h-3.5 w-3.5 shrink-0 text-ink" aria-hidden="true" />
              <div className="space-y-0.5">
                <p className="text-sm font-medium text-ink">{note.label}</p>
                <p className="text-xs text-ink-muted">{note.text}</p>
              </div>
            </div>
          ))}
        </div>
      </div>
    </section>
  );
}
