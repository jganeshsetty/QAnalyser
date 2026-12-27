import * as React from "react";
import { ArrowUp, Minus, Plus, Search } from "lucide-react";
import type { HealthResponse } from "../../lib/api";
import { BrandMark } from "../Layout";
import {
  FAQ_CATEGORIES,
  FAQ_ITEMS,
  FOOTER_COLUMNS,
  filterFaqItems,
  type FaqCategory,
} from "./landingData";
import { RollButton } from "../ui/roll-button";
import { cn } from "../../lib/utils";

export interface FaqAndFooterSectionProps {
  health: HealthResponse | null;
  healthError: string | null;
  onOpenWorkspace: () => void;
  onOpenHistory: () => void;
}

export function FaqAndFooterSection({
  health,
  healthError,
  onOpenWorkspace,
  onOpenHistory,
}: FaqAndFooterSectionProps) {
  const [query, setQuery] = React.useState("");
  const [category, setCategory] = React.useState<FaqCategory>("All");
  const [openId, setOpenId] = React.useState<string | null>(FAQ_ITEMS[0]!.id);

  const visible = filterFaqItems(FAQ_ITEMS, category, query);
  const edgeHealthy = Boolean(health && health.status === "ok" && !healthError);

  const scrollToTop = () => {
    window.scrollTo({ top: 0, behavior: "smooth" });
  };

  return (
    <>
      {/* FAQ */}
      <section id="faq" className="scroll-mt-20 border-b border-border">
        <div className="mx-auto max-w-[1440px] px-4 py-12 sm:px-6 sm:py-20 lg:px-10 lg:py-24">
          <div className="mb-8 sm:mb-10 flex flex-wrap items-end justify-between gap-4">
            <div className="space-y-3">
              <p className="qa-eyebrow">FAQ</p>
              <h2 className="text-[clamp(1.6rem,4.5vw,3.1rem)] font-light leading-[1.08] tracking-[-0.035em] text-ink">
                Common questions, simple answers
              </h2>
            </div>
            <span className="font-mono text-[11px] uppercase tracking-[0.1em] text-ink-muted tabular-nums">
              {visible.length} {visible.length === 1 ? "question" : "questions"}
            </span>
          </div>

          <div className="mb-6 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <label className="relative w-full sm:max-w-md">
              <span className="sr-only">Search questions</span>
              <Search
                className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-muted"
                aria-hidden="true"
              />
              <input
                type="text"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Search questions…"
                className="glass-surface min-h-11 sm:min-h-10 w-full pl-9 pr-3 text-sm text-ink placeholder:text-ink-muted focus:border-ink focus:outline-none"
              />
            </label>

            <div className="flex flex-wrap gap-1.5" role="group" aria-label="FAQ categories">
              {FAQ_CATEGORIES.map((cat) => {
                const active = cat === category;
                return (
                  <button
                    key={cat}
                    type="button"
                    aria-pressed={active}
                    onClick={() => setCategory(cat)}
                    className={cn(
                      "min-h-10 sm:min-h-8 border px-3 font-mono text-[10px] uppercase tracking-[0.08em] transition-colors",
                      active
                        ? "border-[var(--border-frame)] bg-ink text-canvas"
                        : "border-[var(--border-frame)] bg-surface text-ink hover:bg-surface-muted",
                    )}
                  >
                    {cat}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="space-y-2.5">
            {visible.map((item) => {
              const isOpen = openId === item.id;
              return (
                <div
                  key={item.id}
                  className={cn(
                    "glass-surface transition-colors duration-150",
                    isOpen ? "border-ink bg-surface-solid" : "hover:border-border-strong",
                  )}
                >
                  <button
                    type="button"
                    aria-expanded={isOpen}
                    onClick={() => setOpenId(isOpen ? null : item.id)}
                    className="flex min-h-14 w-full items-center justify-between gap-4 px-5 py-4 text-left"
                  >
                    <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 min-w-0">
                      <span className="font-mono text-[10px] uppercase tracking-[0.1em] text-ink-muted">
                        {item.category}
                      </span>
                      <span className="text-sm sm:text-base font-normal text-ink">
                        {item.question}
                      </span>
                    </div>
                    {isOpen ? (
                      <Minus className="h-4 w-4 shrink-0 text-ink" aria-hidden="true" />
                    ) : (
                      <Plus className="h-4 w-4 shrink-0 text-ink-muted" aria-hidden="true" />
                    )}
                  </button>
                  {isOpen && (
                    <div className="border-t border-border px-5 py-4 text-sm leading-relaxed text-ink-muted max-w-3xl">
                      {item.answer}
                    </div>
                  )}
                </div>
              );
            })}
            {visible.length === 0 && (
              <p className="glass-surface py-8 text-center text-sm text-ink-muted">
                No questions match “{query}”.
              </p>
            )}
          </div>
        </div>
      </section>

      {/* Pre-Footer Callout */}
      <section className="border-b border-border bg-surface">
        <div className="mx-auto flex max-w-[1440px] flex-col items-start justify-between gap-6 sm:gap-8 px-4 py-12 sm:px-6 sm:py-16 lg:flex-row lg:items-end lg:px-10 lg:py-20">
          <div className="max-w-2xl space-y-3">
            <p className="qa-eyebrow">Ready to try it?</p>
            <h2 className="text-[clamp(1.65rem,4.5vw,3.2rem)] font-light leading-[1.06] tracking-[-0.035em] text-ink">
              Upload your file and get clean data in minutes.
            </h2>
          </div>
          <RollButton
            variant="primary"
            size="lg"
            onClick={onOpenWorkspace}
            className="w-full sm:w-auto"
          >
            Start Cleaning
          </RollButton>
        </div>
      </section>

      {/* Streamlined Project-Only Footer */}
      <footer className="overflow-hidden bg-[var(--canvas-bg)]">
        <div className="mx-auto max-w-[1440px] px-4 pt-10 sm:px-6 sm:pt-12 lg:px-10">
          <div className="grid grid-cols-2 gap-x-6 gap-y-8 pb-10 sm:pb-12 md:grid-cols-[1.4fr_1fr_1fr_1fr_1fr]">
            <div className="col-span-2 md:col-span-1 space-y-3">
              <BrandMark height={30} />
              <p className="max-w-xs text-xs leading-relaxed text-ink-muted">
                Simple, private, automatic data cleaning. Upload messy files, see
                every fix clearly, and download ready-to-use outputs.
              </p>
            </div>

            {FOOTER_COLUMNS.map((col) => (
              <div key={col.heading} className="space-y-3">
                <p className="qa-eyebrow text-[10px] text-ink">{col.heading}</p>
                <ul className="space-y-2 text-sm text-ink-muted">
                  {col.links.map((link) => (
                    <li key={link.label}>
                      {link.action === "workspace" ? (
                        <button
                          type="button"
                          onClick={onOpenWorkspace}
                          className="transition-colors hover:text-ink"
                        >
                          {link.label}
                        </button>
                      ) : link.action === "history" ? (
                        <button
                          type="button"
                          onClick={onOpenHistory}
                          className="transition-colors hover:text-ink"
                        >
                          {link.label}
                        </button>
                      ) : (
                        <a
                          href={link.href}
                          target={link.external ? "_blank" : undefined}
                          rel={link.external ? "noopener noreferrer" : undefined}
                          className="transition-colors hover:text-ink"
                        >
                          {link.label}
                        </a>
                      )}
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </div>

          <div className="flex flex-wrap items-center justify-between gap-4 border-t border-border py-5 font-mono text-[11px] text-ink-muted">
            <div className="flex flex-wrap items-center gap-x-5 gap-y-2">
              <span>© {new Date().getFullYear()} QAnalysis</span>
              <span className="inline-flex items-center gap-2 text-ink">
                <span
                  className={cn(
                    "h-1.5 w-1.5",
                    edgeHealthy
                      ? "bg-ink"
                      : "border border-ink-muted bg-transparent",
                  )}
                  aria-hidden="true"
                />
                {edgeHealthy
                  ? "Service online"
                  : healthError
                    ? "Service unreachable"
                    : "Checking status…"}
              </span>
            </div>

            <button
              type="button"
              onClick={scrollToTop}
              className="glass-surface inline-flex min-h-9 items-center gap-1.5 px-3 text-ink transition-colors hover:border-ink hover:bg-ink hover:text-canvas"
            >
              Back to top
              <ArrowUp className="h-3.5 w-3.5" aria-hidden="true" />
            </button>
          </div>
        </div>

        {/* Oversized clean brand wordmark */}
        <div
          aria-hidden="true"
          className="w-full overflow-hidden border-t border-border px-2 pt-2 pb-1.5 select-none"
        >
          <p className="w-full text-center font-sans text-[clamp(2.45rem,17.2vw,17.5rem)] font-medium leading-[0.86] tracking-[-0.06em] text-ink">
            QAnalysis
          </p>
        </div>
      </footer>
    </>
  );
}
