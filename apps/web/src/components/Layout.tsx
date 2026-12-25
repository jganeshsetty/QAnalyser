import * as React from "react";
import { History, Moon, ShieldCheck, Sun } from "lucide-react";
import type { ThemePreference } from "../lib/theme";
import type { HealthResponse } from "../lib/api";
import { Button } from "./ui/button";
import { Badge } from "./ui/badge";

export interface LayoutProps {
  theme: ThemePreference;
  onToggleTheme: () => void;
  historyCount: number;
  onOpenHistory: () => void;
  onGoHome: () => void;
  health: HealthResponse | null;
  healthError: string | null;
  children: React.ReactNode;
}

function BrandMark() {
  return (
    <svg
      width="28"
      height="28"
      viewBox="0 0 32 32"
      fill="none"
      aria-hidden="true"
      className="shrink-0"
    >
      <rect width="32" height="32" rx="8" className="fill-accent" />
      <path
        d="M8 11.5L16 7l8 4.5L16 16l-8-4.5Z"
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinejoin="round"
        className="text-accent-ink"
      />
      <path
        d="M8 16.5l8 4.5 8-4.5"
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinecap="round"
        strokeLinejoin="round"
        className="text-accent-ink opacity-80"
      />
      <path
        d="M8 21.5l8 4.5 8-4.5"
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinecap="round"
        strokeLinejoin="round"
        className="text-accent-ink opacity-55"
      />
    </svg>
  );
}

export function Layout({
  theme,
  onToggleTheme,
  historyCount,
  onOpenHistory,
  onGoHome,
  health,
  healthError,
  children,
}: LayoutProps) {
  return (
    <div className="flex min-h-[100svh] flex-col">
      <header className="no-print sticky top-0 z-30 border-b border-border bg-canvas/85 backdrop-blur-md">
        <div className="mx-auto flex max-w-6xl items-center justify-between gap-3 px-4 py-3 sm:px-6">
          <button
            type="button"
            onClick={onGoHome}
            className="flex min-h-11 sm:min-h-9 items-center gap-2.5 rounded-lg pr-2 text-left transition-opacity hover:opacity-85"
            aria-label="QAnalysis home"
          >
            <BrandMark />
            <span className="text-md font-semibold tracking-[-0.02em] text-ink">
              QAnalysis
            </span>
          </button>

          <div className="flex items-center gap-2 sm:gap-2.5">
            <Badge
              variant="accent"
              className="hidden md:inline-flex py-1"
              title="Active cleanup purges temporary files after 12 hours (24-hour R2 lifecycle fallback). Raw rows are never sent to LLMs."
            >
              <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
              12h Auto-Delete · Zero Raw Rows
            </Badge>

            <Button
              variant="ghost"
              size="sm"
              onClick={onOpenHistory}
              aria-label={`Open job history (${historyCount} saved)`}
              className="gap-1.5"
            >
              <History className="h-4 w-4" aria-hidden="true" />
              <span className="hidden sm:inline">History</span>
              {historyCount > 0 && (
                <span className="tabular-nums rounded-full bg-surface-muted px-1.5 py-0.5 text-xs font-medium text-ink">
                  {historyCount}
                </span>
              )}
            </Button>

            <Button
              variant="ghost"
              size="icon"
              onClick={onToggleTheme}
              aria-label={
                theme === "dark" ? "Switch to light mode" : "Switch to dark mode"
              }
              title={theme === "dark" ? "Light mode" : "Dark mode"}
            >
              {theme === "dark" ? (
                <Sun className="h-4 w-4" aria-hidden="true" />
              ) : (
                <Moon className="h-4 w-4" aria-hidden="true" />
              )}
            </Button>
          </div>
        </div>
      </header>

      <div className="print-only mb-4 border-b border-border pb-3">
        <div className="flex items-center justify-between">
          <span className="text-lg font-semibold tracking-tight text-ink">
            QAnalysis Compliance &amp; Lineage Report
          </span>
          <span className="text-xs text-ink-muted">
            12h Auto-Delete · Zero Raw Rows Sent to LLM
          </span>
        </div>
      </div>

      <main className="mx-auto w-full max-w-6xl flex-1 px-4 py-6 sm:px-6 sm:py-8">
        {healthError && (
          <div
            role="status"
            className="no-print mb-5 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-warning/30 bg-warning-soft px-4 py-2.5 text-sm text-warning-text"
          >
            <span>{healthError}</span>
          </div>
        )}
        {children}
      </main>

      <footer className="no-print border-t border-border/80 bg-canvas/60">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-x-6 gap-y-2 px-4 py-4 text-xs text-ink-muted sm:px-6">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
            <span>All-cloud out-of-core execution</span>
            <span aria-hidden="true">·</span>
            <span>Whitelisted operations only</span>
            <span aria-hidden="true">·</span>
            <span>
              R2 {health?.freeTierPolicy.r2StorageClass ?? "Standard"} ·{" "}
              {health?.freeTierPolicy.activeExpiryHours ?? 12}h purge (
              {health?.freeTierPolicy.autoDeleteHours ?? 24}h fallback) · $
              {health?.freeTierPolicy.egressCostUsd ?? 0} egress
            </span>
          </div>
          {health && (
            <div className="flex items-center gap-2 tabular-nums">
              <span className="rounded-md border border-border bg-surface-solid px-2 py-0.5 text-ink">
                Storage: {health.storageMode === "r2" ? "Cloudflare R2" : "Local Dev"}
              </span>
              <span className="rounded-md border border-border bg-surface-solid px-2 py-0.5 text-ink">
                Planner: {health.llmProvider === "none" ? "Deterministic" : health.llmProvider}
              </span>
            </div>
          )}
        </div>
      </footer>
    </div>
  );
}
