import * as React from "react";
import type { JobEvent, JobStatus, JobSummary } from "@qanalysis/contracts";
import {
  AlertTriangle,
  ArrowRight,
  Check,
  Loader2,
  ShieldCheck,
  Trash2,
} from "lucide-react";
import {
  formatBytes,
  formatCount,
  formatRelativeTime,
  formatScore,
  formatTimestamp,
} from "../lib/format";
import { cn } from "../lib/utils";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Card } from "./ui/card";
import { Progress } from "./ui/progress";
import { Switch } from "./ui/switch";
import { NumberTicker } from "./ui/number-ticker";
import { BorderBeam } from "./ui/border-beam";

export interface PipelineTrackerProps {
  job: JobSummary;
  events: JobEvent[];
  isPolling: boolean;
  onCancelJob: () => void;
  cancelling: boolean;
}

interface StageDef {
  id: string;
  label: string;
  detail: string;
  statuses: JobStatus[];
}

const STAGES: StageDef[] = [
  {
    id: "profile",
    label: "Pass 1: Profile",
    detail: "Metadata & PII regex scan",
    statuses: ["profiling"],
  },
  {
    id: "plan",
    label: "Pass 2: Plan",
    detail: "Whitelisted recipe synthesis",
    statuses: ["planning", "awaiting_review"],
  },
  {
    id: "clean",
    label: "Pass 3: Clean",
    detail: "Out-of-core DuckDB execution",
    statuses: ["cleaning"],
  },
  {
    id: "verify",
    label: "Pass 4: Verify",
    detail: "Quality gates & SHA-256 lineage",
    statuses: ["verifying"],
  },
];

function getStageState(
  stageIndex: number,
  status: JobStatus,
): "done" | "active" | "paused" | "pending" | "failed" {
  const order: Record<JobStatus, number> = {
    created: -1,
    uploading: -1,
    profiling: 0,
    planning: 1,
    awaiting_review: 1,
    cleaning: 2,
    verifying: 3,
    completed: 4,
    failed: -2,
    cancelled: -2,
    expired: -2,
  };
  const current = order[status];
  if (current === 4) return "done";
  if (current === -2) return "pending";
  if (stageIndex < current) return "done";
  if (stageIndex === current) {
    return status === "awaiting_review" ? "paused" : "active";
  }
  return "pending";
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

export function PipelineTracker({
  job,
  events,
  isPolling,
  onCancelJob,
  cancelling,
}: PipelineTrackerProps) {
  const [autoScroll, setAutoScroll] = React.useState(true);
  const logRef = React.useRef<HTMLDivElement>(null);

  React.useEffect(() => {
    if (autoScroll && logRef.current) {
      logRef.current.scrollTop = logRef.current.scrollHeight;
    }
  }, [events.length, autoScroll]);

  const totalTokens = job.llmPromptTokens + job.llmCompletionTokens;
  const isTerminal =
    job.status === "completed" ||
    job.status === "failed" ||
    job.status === "cancelled" ||
    job.status === "expired";

  return (
    <Card className="overflow-hidden">
      <div className="flex flex-wrap items-start justify-between gap-4 border-b border-border p-5 sm:p-6">
        <div className="space-y-1 min-w-0">
          <div className="flex flex-wrap items-center gap-2.5">
            <h1 className="text-xl font-semibold tracking-tight text-ink truncate">
              {job.datasetName}
            </h1>
            <Badge
              variant={
                job.status === "completed"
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
              {job.status === "awaiting_review"
                ? "Awaiting review"
                : job.status.charAt(0).toUpperCase() + job.status.slice(1)}
            </Badge>
          </div>
          <p className="text-xs text-ink-muted tabular-nums">
            <span className="font-mono">{job.id}</span> ·{" "}
            {formatCount(job.totalFiles)}{" "}
            {job.totalFiles === 1 ? "file" : "files"} ·{" "}
            {formatBytes(job.totalBytes)} · Expires{" "}
            {formatRelativeTime(job.expiresAt)}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          <div
            className="inline-flex items-center gap-1.5 rounded-full border border-accent/20 bg-accent-soft px-3 py-1 text-xs font-medium text-accent-text tabular-nums"
            title="Zero raw dataset rows are forwarded to any LLM API. Only statistical metadata fingerprints are used."
          >
            <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
            0 raw rows sent · {formatCount(totalTokens)} LLM tokens
          </div>

          {!isTerminal && (
            <Button
              variant="outline"
              size="sm"
              onClick={onCancelJob}
              disabled={cancelling}
              className="no-print"
            >
              <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
              {cancelling ? "Purging…" : "Cancel & Purge"}
            </Button>
          )}
        </div>
      </div>

      {/* 4-Pass Pipeline Stage Strip */}
      <div className="grid gap-2.5 border-b border-border bg-surface-muted/35 p-4 sm:grid-cols-2 lg:grid-cols-4 sm:p-5">
        {STAGES.map((stage, idx) => {
          const state = getStageState(idx, job.status);
          return (
            <div
              key={stage.id}
              className={cn(
                "relative rounded-[14px] border px-3.5 py-3 transition-colors",
                state === "active" &&
                  "border-accent/35 bg-surface-solid text-ink",
                state === "paused" &&
                  "border-warning/35 bg-warning-soft/70 text-ink",
                state === "done" &&
                  "border-success/25 bg-surface-solid/80 text-ink",
                state === "pending" &&
                  "border-border bg-surface-solid/40 text-ink-muted",
              )}
            >
              <BorderBeam active={state === "active"} />
              <div className="flex items-center justify-between gap-2">
                <span className="text-sm font-semibold">{stage.label}</span>
                {state === "done" && (
                  <span className="flex h-5 w-5 items-center justify-center rounded-full bg-success-soft text-success-text">
                    <Check className="h-3 w-3" aria-hidden="true" />
                  </span>
                )}
                {state === "active" && (
                  <Loader2
                    className="h-3.5 w-3.5 animate-spin text-accent-text"
                    aria-hidden="true"
                  />
                )}
                {state === "paused" && (
                  <span className="rounded-full bg-warning-soft px-2 py-0.5 text-[11px] font-medium text-warning-text">
                    Paused
                  </span>
                )}
              </div>
              <p className="mt-1 text-xs text-ink-muted">{stage.detail}</p>
            </div>
          );
        })}
      </div>

      {/* Live Telemetry Metrics Row */}
      <div className="grid grid-cols-2 gap-y-4 divide-x divide-border/70 border-b border-border py-4 sm:grid-cols-4">
        <div className="px-5 sm:px-6">
          <p className="text-xs text-ink-muted">Files uploaded</p>
          <p className="mt-1 text-xl font-semibold text-ink tabular-nums">
            <NumberTicker value={job.uploadedFiles} />
            <span className="text-sm font-normal text-ink-muted">
              {" "}
              / {formatCount(job.totalFiles)}
            </span>
          </p>
        </div>

        <div className="px-5 sm:px-6">
          <p className="text-xs text-ink-muted">Anomalies caught</p>
          <p className="mt-1 text-xl font-semibold text-ink tabular-nums">
            <NumberTicker value={job.anomaliesCaught} />
          </p>
        </div>

        <div className="px-5 sm:px-6 border-l-0 sm:border-l">
          <p className="text-xs text-ink-muted">PII fields / masked</p>
          <p className="mt-1 text-xl font-semibold text-ink tabular-nums">
            <NumberTicker value={job.piiFieldsDetected} />
            <span className="text-sm font-normal text-ink-muted">
              {" "}
              / <NumberTicker value={job.piiValuesMasked} />
            </span>
          </p>
        </div>

        <div className="px-5 sm:px-6">
          <p className="text-xs text-ink-muted">Quality score</p>
          <div className="mt-1 flex items-center gap-1.5 text-xl font-semibold text-ink tabular-nums">
            {job.qualityScoreBefore !== null ? (
              <>
                <NumberTicker value={job.qualityScoreBefore} decimals={1} />
                {job.qualityScoreAfter !== null && (
                  <>
                    <ArrowRight
                      className="h-4 w-4 text-ink-muted shrink-0"
                      aria-hidden="true"
                    />
                    <span className="text-success-text">
                      {formatScore(job.qualityScoreAfter)}
                    </span>
                  </>
                )}
              </>
            ) : (
              <span className="text-ink-muted">—</span>
            )}
          </div>
        </div>
      </div>

      {/* Progress bar */}
      <div className="px-5 py-3 sm:px-6 border-b border-border/70 flex items-center gap-3">
        <Progress
          value={job.stageProgress}
          size="sm"
          label="Pipeline progress"
          tone={
            job.status === "failed"
              ? "danger"
              : job.status === "completed"
                ? "success"
                : job.status === "awaiting_review"
                  ? "warning"
                  : "accent"
          }
          className="flex-1"
        />
        <span className="text-xs font-medium text-ink-muted tabular-nums w-10 text-right">
          {job.stageProgress}%
        </span>
      </div>

      {/* Error banner */}
      {job.status === "failed" && (
        <div
          role="alert"
          className="flex items-start gap-2.5 border-b border-danger/20 bg-danger-soft px-5 py-3.5 text-sm text-danger-text sm:px-6"
        >
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <div className="space-y-0.5">
            <p className="font-medium">
              Pipeline failed
              {job.errorCode ? (
                <span className="ml-2 font-mono text-xs opacity-80">
                  ({job.errorCode})
                </span>
              ) : null}
            </p>
            <p className="text-xs leading-relaxed">
              {job.errorMessage ?? "An unexpected error occurred in the analytical container."}
            </p>
          </div>
        </div>
      )}

      {/* Event Stream */}
      <div className="no-print">
        <div className="flex flex-wrap items-center justify-between gap-2 px-5 py-2.5 sm:px-6 border-b border-border/60 bg-surface-muted/35">
          <span className="text-xs font-medium text-ink-muted">
            Execution log ({formatCount(events.length)}{" "}
            {events.length === 1 ? "event" : "events"})
          </span>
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
        </div>

        <div
          ref={logRef}
          className="max-h-52 overflow-y-auto px-5 py-2 sm:px-6 font-mono text-xs"
          aria-live="polite"
        >
          {events.length === 0 ? (
            <p className="py-4 font-sans text-xs text-ink-muted">
              Waiting for pipeline events from cloud engine…
            </p>
          ) : (
            <ul className="divide-y divide-border/50">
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
                    className="font-sans px-2 py-0 text-[11px]"
                  >
                    {ev.stage}
                  </Badge>
                  <span className="font-sans text-xs text-ink break-words flex-1 min-w-[200px]">
                    {ev.message}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </Card>
  );
}
