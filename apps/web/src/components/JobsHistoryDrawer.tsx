import * as React from "react";
import type { JobStatus, JobSummary } from "@qanalysis/contracts";
import { ArrowUpRight, RefreshCw, Trash2, X } from "lucide-react";
import type { StoredJobCredential } from "../lib/api";
import {
  formatBytes,
  formatRelativeTime,
  formatScore,
} from "../lib/format";
import { cn } from "../lib/utils";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";

export interface JobsHistoryDrawerProps {
  open: boolean;
  onClose: () => void;
  credentials: StoredJobCredential[];
  jobs: JobSummary[];
  loading: boolean;
  error: string | null;
  activeJobId: string | null;
  onRefresh: () => void;
  onSelectJob: (jobId: string) => void;
  onDeleteJob: (jobId: string) => void;
}

function getStatusVariant(
  status: JobStatus,
): "neutral" | "accent" | "success" | "warning" | "danger" {
  switch (status) {
    case "completed":
      return "success";
    case "awaiting_review":
      return "warning";
    case "failed":
      return "danger";
    case "cancelled":
    case "expired":
      return "neutral";
    default:
      return "accent";
  }
}

function formatStatusLabel(status: JobStatus): string {
  switch (status) {
    case "awaiting_review":
      return "Awaiting review";
    default:
      return status.charAt(0).toUpperCase() + status.slice(1);
  }
}

export function JobsHistoryDrawer({
  open,
  onClose,
  credentials,
  jobs,
  loading,
  error,
  activeJobId,
  onRefresh,
  onSelectJob,
  onDeleteJob,
}: JobsHistoryDrawerProps) {
  const closeButtonRef = React.useRef<HTMLButtonElement>(null);

  React.useEffect(() => {
    if (!open) return;
    closeButtonRef.current?.focus();
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  const jobMap = new Map<string, JobSummary>();
  for (const job of jobs) {
    jobMap.set(job.id, job);
  }

  return (
    <div
      className="no-print fixed inset-0 z-50 flex items-end justify-end sm:items-stretch"
      role="dialog"
      aria-modal="true"
      aria-label="Job history"
    >
      <button
        type="button"
        aria-label="Close history drawer"
        onClick={onClose}
        className="fixed inset-0 bg-[var(--backdrop-scrim)] backdrop-blur-[2px] transition-opacity"
      />

      <aside className="glass-surface-elevated relative z-10 flex max-h-[82svh] w-full flex-col rounded-none border-t border-[var(--border-frame)] sm:max-h-full sm:w-[400px] sm:border-t-0 sm:border-l">
        <div className="mx-auto mt-2 h-1 w-10 rounded-none bg-border-strong sm:hidden" />

        <div className="flex items-center justify-between gap-2 border-b border-[var(--border-frame)] px-5 py-4">
          <div className="min-w-0">
            <h2 className="text-md font-medium text-ink">Job History</h2>
            <p className="text-xs text-ink-muted">
              Credentials stay locally in this browser
            </p>
          </div>
          <div className="flex items-center gap-1">
            <Button
              variant="ghost"
              size="icon"
              onClick={onRefresh}
              disabled={loading || credentials.length === 0}
              aria-label="Refresh job history"
            >
              <RefreshCw
                className={cn("h-4 w-4", loading && "animate-spin")}
                aria-hidden="true"
              />
            </Button>
            <Button
              ref={closeButtonRef}
              variant="ghost"
              size="icon"
              onClick={onClose}
              aria-label="Close job history"
            >
              <X className="h-4 w-4" aria-hidden="true" />
            </Button>
          </div>
        </div>

        <div className="flex-1 overflow-y-auto px-3 py-3">
          {error && (
            <div className="mx-2 mb-3 rounded-none border border-ink bg-ink px-3 py-2 text-xs text-canvas">
              {error}
            </div>
          )}

          {credentials.length === 0 ? (
            <div className="flex flex-col items-center justify-center px-4 py-12 text-center">
              <p className="text-sm font-medium text-ink">No saved jobs yet</p>
              <p className="mt-1 text-xs text-ink-muted max-w-[240px]">
                Uploaded datasets appear here so you can reopen reports until their
                12-hour expiration.
              </p>
            </div>
          ) : (
            <ul className="space-y-1.5">
              {credentials.map((cred) => {
                const hydrated = jobMap.get(cred.jobId);
                const isActive = cred.jobId === activeJobId;

                return (
                  <li
                    key={cred.jobId}
                    className={cn(
                      "rounded-none border p-3 transition-colors",
                      isActive
                        ? "border-ink bg-surface-muted"
                        : "border-border bg-surface-solid/60 hover:bg-surface-muted/60",
                    )}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <button
                        type="button"
                        onClick={() => onSelectJob(cred.jobId)}
                        className="min-h-11 flex-1 min-w-0 text-left"
                      >
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="truncate text-sm font-medium text-ink max-w-[210px]">
                            {hydrated?.datasetName ?? cred.datasetName}
                          </span>
                          {hydrated ? (
                            <Badge variant={getStatusVariant(hydrated.status)}>
                              {formatStatusLabel(hydrated.status)}
                            </Badge>
                          ) : (
                            <Badge variant="neutral">
                              {loading ? "Loading" : "Unavailable"}
                            </Badge>
                          )}
                        </div>
                        <div className="mt-1 flex flex-wrap items-center gap-x-2.5 gap-y-0.5 text-xs text-ink-muted tabular-nums">
                          <span>{formatRelativeTime(cred.createdAt)}</span>
                          {hydrated && (
                            <>
                              <span>·</span>
                              <span>{formatBytes(hydrated.totalBytes)}</span>
                              {hydrated.qualityScoreAfter !== null && (
                                <>
                                  <span>·</span>
                                  <span className="text-ink font-medium">
                                    Score {formatScore(hydrated.qualityScoreAfter)}
                                  </span>
                                </>
                              )}
                            </>
                          )}
                        </div>
                        <span className="mt-1 inline-flex items-center gap-1 text-xs font-medium text-ink">
                          Open workspace
                          <ArrowUpRight className="h-3 w-3" aria-hidden="true" />
                        </span>
                      </button>

                      <Button
                        variant="ghost"
                        size="icon"
                        onClick={() => onDeleteJob(cred.jobId)}
                        aria-label={`Delete and purge ${cred.datasetName}`}
                        title="Cancel & purge from cloud and browser history"
                        className="h-10 w-10 sm:h-8 sm:w-8 shrink-0 text-ink-muted hover:text-ink"
                      >
                        <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                      </Button>
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      </aside>
    </div>
  );
}
