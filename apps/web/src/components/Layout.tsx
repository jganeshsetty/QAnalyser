import * as React from "react";
import { BookOpen, History, Menu, Moon, Sun } from "lucide-react";
import type { ThemePreference } from "../lib/theme";
import type { HealthResponse } from "../lib/api";
import { Button } from "./ui/button";
import { RollButton } from "./ui/roll-button";
import { Sheet } from "./ui/sheet";
import { cn } from "../lib/utils";

export interface LayoutProps {
  theme: ThemePreference;
  onToggleTheme: () => void;
  historyCount: number;
  onOpenHistory: () => void;
  onGoHome: () => void;
  health: HealthResponse | null;
  healthError: string | null;
  isLanding?: boolean;
  onOpenWorkspace?: () => void;
  studyOpen?: boolean;
  onToggleStudy?: () => void;
  children: React.ReactNode;
}

const LANDING_ANCHORS: ReadonlyArray<{ label: string; href: string }> = [
  { label: "How it works", href: "#how-it-works" },
  { label: "Fixes", href: "#features" },
  { label: "Formats", href: "#formats" },
  { label: "Privacy", href: "#privacy" },
  { label: "Sizes", href: "#sizes" },
  { label: "FAQ", href: "#faq" },
];

/**
 * Exact vector recreation of the uploaded QAnalysis brand mark ("Q quick. | Analysis").
 * Razor-sharp at every DPI and adapts cleanly to both Light and Dark glassy monochrome themes.
 */
export function BrandMark({
  height = 28,
  className,
}: {
  height?: number;
  className?: string;
}) {
  const width = Math.round((height * 212) / 52);
  return (
    <svg
      width={width}
      height={height}
      viewBox="0 0 212 52"
      fill="none"
      role="img"
      aria-label="Q quick. Analysis"
      className={cn("shrink-0", className)}
    >
      {/* Outer sharp frame (crisp black in light, crisp white in dark) */}
      <rect
        x="1"
        y="1"
        width="210"
        height="50"
        className="fill-white stroke-[#09090B] dark:stroke-white"
        strokeWidth="2"
      />
      {/* Left black square block holding Q + quick. */}
      <rect x="1" y="1" width="60" height="50" fill="#09090B" />
      <text
        x="27"
        y="36"
        textAnchor="middle"
        fill="#FFFFFF"
        fontFamily="Inter, ui-sans-serif, system-ui, -apple-system, Segoe UI, sans-serif"
        fontWeight="800"
        fontSize="36"
        letterSpacing="-1"
      >
        Q
      </text>
      <text
        x="56"
        y="46"
        textAnchor="end"
        fill="#FFFFFF"
        fontFamily="Inter, ui-sans-serif, system-ui, -apple-system, Segoe UI, sans-serif"
        fontWeight="700"
        fontSize="9.5"
        letterSpacing="-0.2"
      >
        quick.
      </text>
      {/* Thin vertical divider */}
      <line x1="68" y1="9" x2="68" y2="43" stroke="#09090B" strokeWidth="1.5" />
      {/* Bold Analysis wordmark on crisp white panel */}
      <text
        x="77"
        y="36"
        fill="#09090B"
        fontFamily="Inter, ui-sans-serif, system-ui, -apple-system, Segoe UI, sans-serif"
        fontWeight="700"
        fontSize="31"
        letterSpacing="-0.9"
      >
        Analysis
      </text>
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
  isLanding = false,
  onOpenWorkspace,
  studyOpen = false,
  onToggleStudy,
  children,
}: LayoutProps) {
  const [mobileMenuOpen, setMobileMenuOpen] = React.useState(false);

  return (
    <div id="top" className="flex min-h-[100svh] flex-col text-ink">
      <header className="no-print sticky top-0 z-30 border-b border-[var(--border-frame)] bg-[var(--surface-elevated)] backdrop-blur-xl">
        <div
          className={cn(
            "mx-auto flex h-16 items-center justify-between gap-3 px-4 sm:px-6",
            isLanding ? "max-w-[1440px]" : "max-w-[1320px]",
          )}
        >
          {/* Left: Uploaded QAnalysis brand logo */}
          <button
            type="button"
            onClick={onGoHome}
            className="flex min-h-11 sm:min-h-9 items-center pr-1 text-left transition-transform duration-150 hover:scale-[1.015] shrink-0"
            aria-label="QAnalysis home"
          >
            <BrandMark height={30} className="hidden lg:block" />
            <BrandMark height={25} className="hidden sm:block lg:hidden" />
            <BrandMark height={22} className="sm:hidden" />
          </button>

          {/* Center: Visible right on the top bar from md (768px+) with zero overflow */}
          {isLanding && (
            <nav
              aria-label="Page sections"
              className="hidden md:flex items-center gap-3 lg:gap-5 xl:gap-6 min-w-0"
            >
              {LANDING_ANCHORS.map((item) => (
                <a
                  key={item.href}
                  href={item.href}
                  className="group relative whitespace-nowrap py-1 text-[12px] lg:text-[13px] font-normal text-ink-muted transition-colors hover:text-ink"
                >
                  {item.label}
                  <span
                    aria-hidden="true"
                    className="absolute inset-x-0 bottom-0 h-px origin-left scale-x-0 bg-ink transition-transform duration-200 ease-out group-hover:scale-x-100"
                  />
                </a>
              ))}
            </nav>
          )}

          {/* Right: Theme toggle + History + CTA */}
          <div className="flex items-center gap-1.5 sm:gap-2 shrink-0">
            <Button
              variant="outline"
              size="icon"
              onClick={onToggleTheme}
              aria-label={
                theme === "dark" ? "Switch to light mode" : "Switch to dark mode"
              }
              title={theme === "dark" ? "Light mode" : "Dark mode"}
              className="h-10 w-10 sm:h-9 sm:w-9 border-[var(--border-frame)] bg-surface hover:bg-ink hover:text-canvas"
            >
              {theme === "dark" ? (
                <Sun className="h-4 w-4" aria-hidden="true" />
              ) : (
                <Moon className="h-4 w-4" aria-hidden="true" />
              )}
            </Button>

            {isLanding ? (
              <>
                <Button
                  variant="outline"
                  size="sm"
                  onClick={onOpenHistory}
                  aria-label={`Open saved history (${historyCount})`}
                  className="hidden lg:inline-flex gap-1.5 border-border bg-surface hover:border-ink"
                >
                  <History className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>History</span>
                  {historyCount > 0 && (
                    <span className="tabular-nums border border-border-strong px-1 text-[10px] text-ink">
                      {historyCount}
                    </span>
                  )}
                </Button>
                {onOpenWorkspace && (
                  <RollButton
                    variant="primary"
                    size="sm"
                    onClick={onOpenWorkspace}
                    className="hidden sm:inline-flex"
                  >
                    Start Cleaning
                  </RollButton>
                )}
                {/* Hamburger appears ONLY on narrow phones (< 768px) */}
                <Button
                  variant="outline"
                  size="icon"
                  onClick={() => setMobileMenuOpen(true)}
                  aria-label="Open navigation menu"
                  className="md:hidden h-10 w-10 border-border bg-surface"
                >
                  <Menu className="h-4 w-4" aria-hidden="true" />
                </Button>
              </>
            ) : (
              <>
                <span
                  className="hidden lg:inline-flex items-center gap-1.5 border border-[var(--border-frame)] bg-surface px-2.5 py-1 font-mono text-[10px] uppercase tracking-[0.08em] text-ink"
                  title="Files are automatically deleted after 12 hours. Your data rows are never sent to AI."
                >
                  <span className="h-1.5 w-1.5 bg-ink" aria-hidden="true" />
                  Auto-deleted in 12h
                </span>
                {onToggleStudy && (
                  <Button
                    variant={studyOpen ? "default" : "outline"}
                    size="sm"
                    onClick={onToggleStudy}
                    aria-pressed={studyOpen}
                    className="gap-1.5 border-border hover:border-ink"
                  >
                    <BookOpen className="h-3.5 w-3.5" aria-hidden="true" />
                    <span className="hidden sm:inline">Learn Guide</span>
                  </Button>
                )}
                <Button
                  variant="outline"
                  size="sm"
                  onClick={onOpenHistory}
                  aria-label={`Open saved history (${historyCount})`}
                  className="gap-1.5 border-border bg-surface hover:border-ink"
                >
                  <History className="h-3.5 w-3.5" aria-hidden="true" />
                  <span className="hidden sm:inline">History</span>
                  {historyCount > 0 && (
                    <span className="tabular-nums border border-border-strong px-1 text-[10px] text-ink">
                      {historyCount}
                    </span>
                  )}
                </Button>
                {onOpenWorkspace && (
                  <RollButton
                    variant="primary"
                    size="sm"
                    onClick={onOpenWorkspace}
                    className="hidden md:inline-flex"
                  >
                    Upload File
                  </RollButton>
                )}
              </>
            )}
          </div>
        </div>
      </header>

      {/* Mobile navigation sheet (phones only) */}
      {isLanding && (
        <Sheet
          open={mobileMenuOpen}
          onClose={() => setMobileMenuOpen(false)}
          title="Menu"
          description="Jump to any section or start cleaning a file."
          side="right"
        >
          <div className="flex flex-col gap-1">
            {LANDING_ANCHORS.map((item) => (
              <a
                key={item.href}
                href={item.href}
                onClick={() => setMobileMenuOpen(false)}
                className="flex min-h-11 items-center justify-between border-b border-border px-1 text-sm text-ink hover:bg-surface-muted"
              >
                <span>{item.label}</span>
                <span aria-hidden="true" className="text-ink-muted">
                  →
                </span>
              </a>
            ))}
            <button
              type="button"
              onClick={() => {
                setMobileMenuOpen(false);
                onOpenHistory();
              }}
              className="flex min-h-11 items-center justify-between border-b border-border px-1 text-sm text-ink hover:bg-surface-muted text-left"
            >
              <span>Saved jobs ({historyCount})</span>
              <History className="h-4 w-4 text-ink-muted" aria-hidden="true" />
            </button>
            {onOpenWorkspace && (
              <div className="mt-5">
                <RollButton
                  variant="primary"
                  size="lg"
                  onClick={() => {
                    setMobileMenuOpen(false);
                    onOpenWorkspace();
                  }}
                  className="w-full"
                >
                  Start Cleaning
                </RollButton>
              </div>
            )}
          </div>
        </Sheet>
      )}

      <div className="print-only mb-4 border-b border-border pb-3 px-6 pt-4">
        <div className="flex items-center justify-between">
          <BrandMark height={24} />
          <span className="font-mono text-[10px] uppercase tracking-[0.08em] text-ink-muted">
            Cleaning Summary Report
          </span>
        </div>
      </div>

      {isLanding ? (
        <main className="w-full flex-1">{children}</main>
      ) : (
        <main className="mx-auto w-full max-w-[1320px] flex-1 px-4 py-6 sm:px-6 sm:py-8">
          {healthError && (
            <div
              role="status"
              className="no-print mb-5 flex flex-wrap items-center justify-between gap-2 border border-dashed border-border-strong bg-surface px-4 py-2.5 text-sm text-ink"
            >
              <span>{healthError}</span>
            </div>
          )}
          {children}
        </main>
      )}

      {!isLanding && (
        <footer className="no-print border-t border-[var(--border-frame)] bg-[var(--surface)] backdrop-blur-md">
          <div className="mx-auto flex max-w-[1320px] flex-wrap items-center justify-between gap-x-6 gap-y-2 px-4 py-4 font-mono text-[11px] text-ink-muted sm:px-6">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
              <span>Safe, automatic data cleaning</span>
              <span aria-hidden="true">·</span>
              <span>
                Files deleted after {health?.freeTierPolicy.activeExpiryHours ?? 12}h
              </span>
            </div>
            {health && (
              <div className="flex items-center gap-2 tabular-nums">
                <span className="border border-border bg-surface px-2 py-0.5 text-ink">
                  {health.storageMode === "s3" ? "Cloud Storage" : "Local Mode"}
                </span>
              </div>
            )}
          </div>
        </footer>
      )}
    </div>
  );
}
