import * as React from "react";
import { Check, Copy } from "lucide-react";
import { POLICY_YAML_LINES, PRIVACY_RULES } from "./landingData";
import { cn } from "../../lib/utils";

export function GuardrailsSection() {
  const [activeIdx, setActiveIdx] = React.useState(0);
  const [copied, setCopied] = React.useState(false);

  const activeItem = PRIVACY_RULES[activeIdx] ?? PRIVACY_RULES[0]!;
  const highlighted = new Set(activeItem.highlightLines);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(POLICY_YAML_LINES.join("\n"));
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    } catch {
      // Clipboard unavailable.
    }
  };

  return (
    <section id="privacy" className="scroll-mt-20 border-b border-border">
      <div className="mx-auto grid max-w-[1440px] gap-8 sm:gap-10 px-4 py-12 sm:px-6 sm:py-20 lg:grid-cols-[0.95fr_1.05fr] lg:gap-14 lg:px-10 lg:py-24">
        {/* Left: 4 simple privacy promises */}
        <div className="space-y-6 sm:space-y-8 min-w-0">
          <div className="space-y-3">
            <p className="qa-eyebrow">Privacy &amp; Safety</p>
            <h2 className="text-[clamp(1.6rem,4.5vw,3.1rem)] font-light leading-[1.08] tracking-[-0.035em] text-ink">
              Your data stays private and accurate
            </h2>
            <p className="text-sm sm:text-base text-ink-muted">
              Click each promise to see the exact rule enforced on every upload.
            </p>
          </div>

          <div className="space-y-2.5">
            {PRIVACY_RULES.map((item, idx) => {
              const active = idx === activeIdx;
              return (
                <button
                  key={item.number}
                  type="button"
                  onClick={() => setActiveIdx(idx)}
                  aria-expanded={active}
                  className={cn(
                    "glass-surface glass-card-hover block w-full px-5 py-4 text-left",
                    active && "border-ink bg-surface-solid ring-1 ring-inset ring-ink",
                  )}
                >
                  <div className="flex items-baseline justify-between gap-4">
                    <div className="flex items-baseline gap-3.5">
                      <span
                        className={cn(
                          "font-mono text-[11px]",
                          active ? "font-semibold text-ink" : "text-ink-muted",
                        )}
                      >
                        {item.number}
                      </span>
                      <span className="text-base font-normal text-ink">
                        {item.title}
                      </span>
                    </div>
                    <span className="font-mono text-[10px] text-ink-muted shrink-0">
                      L{item.highlightLines[0]}–{item.highlightLines[item.highlightLines.length - 1]}
                    </span>
                  </div>
                  {active && (
                    <p className="mt-2 pl-8 text-sm leading-relaxed text-ink-muted">
                      {item.summary}
                    </p>
                  )}
                </button>
              );
            })}
          </div>
        </div>

        {/* Right: Glassy YAML rules viewer */}
        <div className="glass-surface self-center overflow-hidden min-w-0">
          <div className="flex items-center justify-between gap-3 border-b border-border bg-canvas/70 px-4 py-3">
            <span className="font-mono text-[11px] text-ink">
              privacy-rules.yaml
            </span>
            <button
              type="button"
              onClick={handleCopy}
              className="inline-flex min-h-8 items-center gap-1.5 border border-[var(--border-frame)] bg-canvas px-2.5 font-mono text-[10px] uppercase tracking-[0.08em] text-ink transition-colors hover:bg-ink hover:text-canvas"
            >
              {copied ? (
                <>
                  <Check className="h-3 w-3" aria-hidden="true" />
                  <span>Copied</span>
                </>
              ) : (
                <>
                  <Copy className="h-3 w-3" aria-hidden="true" />
                  <span>Copy</span>
                </>
              )}
            </button>
          </div>

          <pre className="overflow-x-auto py-3 font-mono text-xs leading-[1.8]">
            <code>
              {POLICY_YAML_LINES.map((line, idx) => {
                const lineNum = idx + 1;
                const isLit = highlighted.has(lineNum);
                return (
                  <div
                    key={lineNum}
                    className={cn(
                      "flex gap-4 px-4 transition-colors duration-150",
                      isLit
                        ? "border-l-2 border-ink bg-surface-muted text-ink font-medium"
                        : "border-l-2 border-transparent text-ink-muted",
                    )}
                  >
                    <span
                      aria-hidden="true"
                      className="w-5 shrink-0 select-none text-right tabular-nums opacity-55"
                    >
                      {String(lineNum).padStart(2, "0")}
                    </span>
                    <span>{line}</span>
                  </div>
                );
              })}
            </code>
          </pre>
        </div>
      </div>
    </section>
  );
}
