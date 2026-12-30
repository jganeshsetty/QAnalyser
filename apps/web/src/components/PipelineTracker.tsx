import * as React from "react";
import type {
  CleaningRule,
  ComplianceAuditReport,
  DatasetFingerprint,
  JobEvent,
  JobStatus,
  JobSummary,
} from "@qanalysis/contracts";
import {
  AlertTriangle,
  ArrowRight,
  Check,
  ChevronDown,
  Copy,
  Loader2,
  Pause,
  ShieldCheck,
  Trash2,
} from "lucide-react";
import {
  formatBytes,
  formatCount,
  formatDuration,
  formatRatio,
  formatRelativeTime,
  formatScore,
  formatTimestamp,
  truncateHash,
} from "../lib/format";
import {
  buildCleaningRoadmap,
  buildSimpleFourStageSummary,
  extractLoopRewindAlerts,
  extractUncompressedSavings,
} from "../lib/roadmapBuilder";
import { cn } from "../lib/utils";
import { CleaningRoadmap } from "./CleaningRoadmap";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Card } from "./ui/card";
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "./ui/collapsible";
import { NumberTicker } from "./ui/number-ticker";
import { Progress } from "./ui/progress";
import { RollButton } from "./ui/roll-button";
import { Switch } from "./ui/switch";
import { Terminal } from "./ui/terminal";
import { Tooltip } from "./ui/tooltip";

export interface PipelineTrackerProps {
  job: JobSummary;
  events: JobEvent[];
  fingerprint?: DatasetFingerprint | null;
  rules?: CleaningRule[] | null;
  audit?: ComplianceAuditReport | null;
  llmProvider?: string | null;
  isPolling: boolean;
  onCancelJob: () => void;
  cancelling: boolean;
  onOpenReviewTab?: () => void;
}

function levelBadgeVariant(
  level: JobEvent["level"],
): "neutral" | "accent" | "warning" | "danger" {
  switch (level) {
    case "warning":
      return "warning";
    case "error":
      return "danger";
    case "metric":
      return "accent";
    default:
      return "neutral";
  }
}

function isTerminalStatus(status: JobStatus): boolean {
  return (
    status === "completed" ||
    status === "failed" ||
    status === "cancelled" ||
    status === "expired"
  );
}

function friendlyStatusLabel(status: JobStatus): string {
  switch (status) {
    case "created":
    case "uploading":
      return "Uploading";
    case "profiling":
      return "Checking file";
    case "planning":
      return "Planning fixes";
    case "awaiting_review":
      return "Ready for review";
    case "cleaning":
      return "Cleaning";
    case "verifying":
      return "Final checks";
    case "completed":
      return "Complete";
    case "failed":
      return "Failed";
    case "cancelled":
      return "Cancelled";
    case "expired":
      return "Expired";
  }
}

export function PipelineTracker({
  job,
  events,
  fingerprint = null,
  rules = null,
  audit = null,
  llmProvider = null,
  isPolling,
  onCancelJob,
  cancelling,
  onOpenReviewTab,
}: PipelineTrackerProps) {
  const [autoScroll, setAutoScroll] = React.useState(true);
  const [detailsOpen, setDetailsOpen] = React.useState(false);
  const [selectedNodeId, setSelectedNodeId] = React.useState<string | null>(null);
  const [idCopied, setIdCopied] = React.useState(false);
  const logRef = React.useRef<HTMLDivElement>(null);

  React.useEffect(() => {
    if (autoScroll && detailsOpen && logRef.current) {
      logRef.current.scrollTop = logRef.current.scrollHeight;
    }
  }, [events.length, autoScroll, detailsOpen]);

  const roadmapNodes = React.useMemo(
    () =>
      buildCleaningRoadmap({
        job,
        events,
        fingerprint,
        rules,
        audit,
      }),
    [job, events, fingerprint, rules, audit],
  );

  const fourStage = React.useMemo(() => buildSimpleFourStageSummary(job), [job]);
  const uncompressed = React.useMemo(
    () =>
      audit
        ? extractUncompressedSavings(
            events,
            audit.metrics.bytesOutputParquet,
            audit.metrics.bytesInput,
          )
        : null,
    [audit, events],
  );

  const stageRewinds = audit?.criticSummary?.stageRewinds ?? [];
  const liveLoopAlerts = React.useMemo(
    () => extractLoopRewindAlerts(events),
    [events],
  );
  const totalTokens = job.llmPromptTokens + job.llmCompletionTokens;
  const criticActive =
    audit?.criticSummary?.provider === "gemini" ||
    (llmProvider != null && llmProvider !== "none");
  const isTerminal = isTerminalStatus(job.status);
  const isCompleted = job.status === "completed";

  const copyJobId = async () => {
    try {
      await navigator.clipboard.writeText(job.id);
      setIdCopied(true);
      window.setTimeout(() => setIdCopied(false), 1500);
    } catch {
      // Clipboard unavailable.
    }
  };

  const retentionPct =
    audit && audit.metrics.rowsInput > 0
      ? (audit.metrics.rowsOutput / audit.metrics.rowsInput) * 100
      : null;

  return (
    <Card className="no-print overflow-hidden">
      <div className="p-6 sm:p-8 space-y-7">
        {/* Row 1: Calm, Spacious Job Header */}
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="space-y-2 min-w-0">
            <div className="flex flex-wrap items-center gap-3">
              <h1 className="text-2xl sm:text-3xl font-light tracking-[-0.03em] text-ink truncate">
                {job.datasetName}
              </h1>
              <Badge
                variant={
                  isCompleted
                    ? "success"
                    : job.status === "awaiting_review"
                      ? "warning"
                      : job.status === "failed"
                        ? "danger"
                        : "accent"
                }
              >
                {!isTerminal && job.status !== "awaiting_review" && isPolling && (
                  <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />
                )}
                {friendlyStatusLabel(job.status)}
              </Badge>
            </div>

            <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 text-xs text-ink-muted tabular-nums">
              <span>
                {formatCount(job.totalFiles)}{" "}
                {job.totalFiles === 1 ? "file" : "files"}
              </span>
              <span aria-hidden="true">·</span>
              <span>{formatBytes(job.totalBytes)}</span>
              <span aria-hidden="true">·</span>
              <Tooltip content="Files are deleted after 12 hours, backed by a 24-hour cloud cleanup rule.">
                <span className="cursor-help">
                  Auto-deletes {formatRelativeTime(job.expiresAt)}
                </span>
              </Tooltip>
              <span aria-hidden="true">·</span>
              <button
                type="button"
                onClick={copyJobId}
                className="inline-flex items-center gap-1 font-mono text-[11px] text-ink-muted hover:text-ink transition-colors"
                title={`Copy full ID: ${job.id}`}
              >
                <span>ID {truncateHash(job.id, 4, 4)}</span>
                {idCopied ? (
                  <Check className="h-3 w-3 text-ink" aria-hidden="true" />
                ) : (
                  <Copy className="h-3 w-3" aria-hidden="true" />
                )}
              </button>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2.5 shrink-0">
            <Tooltip
              content={
                criticActive
                  ? "Metadata-only AI Critic reviews schemas & quality gates · 0 raw dataset rows sent."
                  : `Zero raw rows sent to AI · ${formatCount(totalTokens)} LLM tokens used.`
              }
            >
              <span className="inline-flex items-center gap-1.5 border border-[var(--border-frame)] bg-surface-muted px-3 py-1.5 font-mono text-[10px] uppercase tracking-[0.08em] text-ink">
                <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
                {criticActive ? "Metadata-only AI · 0 Raw Rows" : "Private · No AI"}
              </span>
            </Tooltip>

            {!isTerminal && (
              <Button
                variant="outline"
                size="sm"
                onClick={onCancelJob}
                disabled={cancelling}
                className="no-print"
              >
                <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                {cancelling ? "Deleting…" : "Cancel & delete"}
              </Button>
            )}
          </div>
        </div>

        {/* Row 2: Adaptive Progress (slim 1-line ribbon when completed, calm 4-step strip when active) */}
        {isCompleted ? (
          <div className="flex flex-wrap items-center justify-between gap-3 border-y border-[var(--divider-soft)] py-3.5 text-sm">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-ink">
              <span className="inline-flex h-5 w-5 items-center justify-center bg-ink text-canvas shrink-0">
                <Check className="h-3.5 w-3.5" aria-hidden="true" />
              </span>
              <span>
                Uploaded · Checked · Cleaned · Ready
                {audit && (
                  <span className="text-ink-muted">
                    {" "}
                    in {formatDuration(audit.execution.durationMs)}
                  </span>
                )}
              </span>
            </div>
            <span className="font-mono text-[11px] text-ink-muted">
              Your downloads and summary are right below
            </span>
          </div>
        ) : (
          <div className="space-y-4 border-y border-[var(--divider-soft)] py-6">
            <ol className="grid grid-cols-2 gap-4 sm:grid-cols-4">
              {fourStage.stages.map((st) => (
                <li
                  key={st.id}
                  onClick={() => {
                    if (st.id === "clean") {
                      onOpenReviewTab?.();
                    } else {
                      document.getElementById("job-detail-tabs")?.scrollIntoView({ behavior: "smooth", block: "start" });
                    }
                  }}
                  className="flex items-start gap-3 min-w-0 cursor-pointer hover:opacity-80 transition-opacity"
                  title="Click to jump to this section"
                >
                  <span
                    className={cn(
                      "mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center font-mono text-[10px] font-medium",
                      st.state === "done" &&
                        "border border-[var(--border-frame)] bg-canvas text-ink",
                      st.state === "active" && "bg-ink text-canvas",
                      st.state === "paused" &&
                        "border border-dashed border-[var(--border-frame)] bg-surface-muted text-ink",
                      st.state === "failed" && "bg-ink text-canvas",
                      st.state === "pending" &&
                        "border border-[var(--divider-soft)] text-ink-muted",
                    )}
                  >
                    {st.state === "done" ? (
                      <Check className="h-3.5 w-3.5" aria-hidden="true" />
                    ) : st.state === "active" ? (
                      <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />
                    ) : st.state === "paused" ? (
                      <Pause className="h-3 w-3" aria-hidden="true" />
                    ) : st.state === "failed" ? (
                      <AlertTriangle className="h-3 w-3" aria-hidden="true" />
                    ) : (
                      st.stepNumber
                    )}
                  </span>
                  <div className="min-w-0">
                    <p
                      className={cn(
                        "text-sm truncate",
                        st.state === "pending"
                          ? "text-ink-muted"
                          : "font-medium text-ink",
                      )}
                    >
                      {st.title}
                    </p>
                    <p className="text-xs text-ink-muted truncate">
                      {st.state === "pending" ? "Waiting" : st.subtitle}
                    </p>
                  </div>
                </li>
              ))}
            </ol>

            <div className="flex items-center gap-3 pt-1">
              <Progress
                value={job.stageProgress}
                size="sm"
                label="Cleaning progress"
                tone={
                  job.status === "failed"
                    ? "danger"
                    : job.status === "awaiting_review"
                      ? "warning"
                      : "accent"
                }
                className="flex-1"
              />
              <span className="font-mono text-xs text-ink-muted tabular-nums w-10 text-right">
                {job.stageProgress}%
              </span>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-3">
              <p className="text-sm text-ink-muted">{fourStage.statusSentence}</p>
              {job.status === "awaiting_review" && onOpenReviewTab && (
                <RollButton
                  variant="primary"
                  size="sm"
                  onClick={onOpenReviewTab}
                >
                  Review Rules
                </RollButton>
              )}
            </div>
          </div>
        )}

        {/* Error banner */}
        {job.status === "failed" && (
          <div
            role="alert"
            className="flex items-start gap-3 border border-ink bg-ink px-5 py-4 text-sm text-canvas"
          >
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
            <div className="space-y-1">
              <p className="font-medium">
                Processing stopped
                {job.errorCode ? (
                  <span className="ml-2 font-mono text-xs opacity-80">
                    ({job.errorCode})
                  </span>
                ) : null}
              </p>
              <p className="text-xs leading-relaxed opacity-90">
                {job.errorMessage ?? "An unexpected error occurred on the server."}
              </p>
            </div>
          </div>
        )}

        {/* Live Critic Stage-Rewind Banner (Metadata-only Self-Correction) */}
        {(stageRewinds.length > 0 || liveLoopAlerts.length > 0) && (
          <div className="border border-[var(--border-frame)] bg-surface-muted px-4 py-3.5 space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-mono text-[10px] uppercase tracking-[0.08em] text-ink">
                Self-Correction Rewind · Metadata-Only
              </span>
              <Badge variant="accent">
                {stageRewinds.length > 0
                  ? `${stageRewinds.length} stage revision(s)`
                  : "Re-running from raw input"}
              </Badge>
            </div>
            {stageRewinds.length > 0 ? (
              <ul className="space-y-1.5 text-xs text-ink-muted">
                {stageRewinds.map((rw, idx) => (
                  <li key={`rw-live-${idx}`} className="flex flex-wrap items-center gap-2">
                    <Badge variant="neutral" className="font-mono text-[10px]">
                      {rw.stageLabel}
                    </Badge>
                    <span className="text-ink">{rw.mistake}</span>
                    {rw.columns.length > 0 && (
                      <span className="font-mono text-[11px] text-ink-muted">
                        ({rw.columns.slice(0, 4).join(", ")})
                      </span>
                    )}
                  </li>
                ))}
              </ul>
            ) : (
              <ul className="space-y-1 text-xs text-ink-muted">
                {liveLoopAlerts.slice(-3).map((ev) => (
                  <li key={`loop-ev-${ev.id}`} className="text-ink">
                    {ev.message}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}

        {/* Row 3: ONE Single Spacious 4-Tile KPI Strip (zero duplicate rows below) */}
        <div className="grid grid-cols-2 gap-4 sm:grid-cols-4 sm:gap-6">
          {isCompleted && audit ? (
            <>
              <div className="space-y-1">
                <p className="qa-eyebrow text-[10px]">Rows Kept</p>
                <p className="text-2xl font-light tracking-[-0.03em] text-ink tabular-nums">
                  {retentionPct !== null ? `${retentionPct.toFixed(1)}%` : "—"}
                </p>
                <p className="text-xs text-ink-muted tabular-nums">
                  {formatCount(audit.metrics.rowsOutput)} /{" "}
                  {formatCount(audit.metrics.rowsInput)}
                  {audit.metrics.rowsDeduplicated > 0
                    ? ` (${formatCount(audit.metrics.rowsDeduplicated)} dupes removed)`
                    : ""}
                </p>
              </div>
              <div className="space-y-1">
                <p className="qa-eyebrow text-[10px]">Space Saved</p>
                <p className="text-2xl font-light tracking-[-0.03em] text-ink tabular-nums">
                  {uncompressed
                    ? `~${uncompressed.ratioVsRaw.toFixed(1)}×`
                    : formatRatio(audit.metrics.compressionRatio)}
                </p>
                <p className="text-xs text-ink-muted tabular-nums">
                  {formatBytes(audit.metrics.bytesOutputParquet)} compact Parquet
                </p>
              </div>
            </>
          ) : (
            <>
              <div className="space-y-1">
                <p className="qa-eyebrow text-[10px]">Files</p>
                <p className="text-2xl font-light tracking-[-0.03em] text-ink tabular-nums">
                  <NumberTicker value={job.uploadedFiles} />
                  <span className="text-sm text-ink-muted">
                    {" "}
                    / {formatCount(job.totalFiles)}
                  </span>
                </p>
              </div>
              <div className="space-y-1">
                <p className="qa-eyebrow text-[10px]">Issues Found</p>
                <p className="text-2xl font-light tracking-[-0.03em] text-ink tabular-nums">
                  <NumberTicker value={job.anomaliesCaught} />
                </p>
              </div>
            </>
          )}

          <div className="space-y-1">
            <p className="qa-eyebrow text-[10px]">Private Fields</p>
            <p className="text-2xl font-light tracking-[-0.03em] text-ink tabular-nums">
              <NumberTicker value={job.piiValuesMasked} />
            </p>
            <p className="text-xs text-ink-muted tabular-nums">
              {formatCount(job.piiFieldsDetected)} detected
            </p>
          </div>

          <div className="space-y-1">
            <p className="qa-eyebrow text-[10px]">Quality Score</p>
            <div className="flex items-baseline gap-1.5 text-2xl font-light tracking-[-0.03em] text-ink tabular-nums">
              {job.qualityScoreBefore !== null ? (
                <>
                  <span className={job.qualityScoreAfter !== null ? "text-lg text-ink-muted" : ""}>
                    <NumberTicker value={job.qualityScoreBefore} decimals={1} />
                  </span>
                  {job.qualityScoreAfter !== null && (
                    <>
                      <ArrowRight
                        className="h-3.5 w-3.5 text-ink-muted shrink-0 self-center"
                        aria-hidden="true"
                      />
                      <span>{formatScore(job.qualityScoreAfter)}</span>
                    </>
                  )}
                </>
              ) : (
                <span className="text-ink-muted">—</span>
              )}
            </div>
            {audit && (
              <p className="text-xs text-ink-muted tabular-nums">
                {audit.metrics.qualityDelta >= 0 ? "+" : ""}
                {audit.metrics.qualityDelta.toFixed(1)} pts
              </p>
            )}
          </div>
        </div>

        {/* Row 4: Collapsed-by-default detailed steps & activity log */}
        <div className="no-print border-t border-[var(--divider-soft)] pt-4">
          <Collapsible open={detailsOpen} onOpenChange={setDetailsOpen}>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <CollapsibleTrigger className="inline-flex min-h-9 items-center gap-2 text-xs font-medium text-ink-muted transition-colors hover:text-ink">
                <ChevronDown
                  className={cn(
                    "h-3.5 w-3.5 transition-transform",
                    !detailsOpen && "-rotate-90",
                  )}
                  aria-hidden="true"
                />
                <span>
                  {detailsOpen
                    ? "Hide detailed steps & activity log"
                    : `Show detailed steps & activity log (${formatCount(events.length)} events)`}
                </span>
              </CollapsibleTrigger>

              {detailsOpen && (
                <div className="flex items-center gap-2">
                  <label
                    htmlFor="log-autoscroll"
                    className="text-xs text-ink-muted cursor-pointer"
                  >
                    Auto-scroll
                  </label>
                  <Switch
                    id="log-autoscroll"
                    checked={autoScroll}
                    onCheckedChange={setAutoScroll}
                    aria-label="Toggle automatic log scrolling"
                  />
                </div>
              )}
            </div>

            <CollapsibleContent className="pt-5 space-y-6">
              <CleaningRoadmap
                nodes={roadmapNodes}
                selectedNodeId={selectedNodeId}
                onSelectNode={(id) =>
                  setSelectedNodeId((prev) => (prev === id ? null : id))
                }
              />

              <Terminal title="activity.log">
                <div
                  ref={logRef}
                  className="max-h-56 overflow-y-auto px-4 py-2"
                  aria-live="polite"
                >
                  {events.length === 0 ? (
                    <p className="py-3 font-sans text-xs text-ink-muted">
                      Waiting for updates from the server…
                    </p>
                  ) : (
                    <ul className="divide-y divide-[var(--divider-soft)]">
                      {events.map((ev) => (
                        <li
                          key={ev.id}
                          className="flex flex-wrap items-baseline gap-x-2.5 gap-y-0.5 py-2"
                        >
                          <span className="tabular-nums text-ink-muted shrink-0">
                            {formatTimestamp(ev.createdAt)}
                          </span>
                          <Badge
                            variant={levelBadgeVariant(ev.level)}
                            className="font-sans px-2 py-0 text-[10px]"
                          >
                            {ev.stage}
                          </Badge>
                          <span className="font-sans text-xs text-ink break-words flex-1 min-w-0">
                            {ev.message}
                          </span>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              </Terminal>
            </CollapsibleContent>
          </Collapsible>
        </div>
      </div>
    </Card>
  );
}
