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
  ChevronDown,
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
import { buildCleaningRoadmap } from "../lib/roadmapBuilder";
import { cn } from "../lib/utils";
import { CleaningRoadmap } from "./CleaningRoadmap";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Card } from "./ui/card";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "./ui/collapsible";
import { NumberTicker } from "./ui/number-ticker";
import { Progress } from "./ui/progress";
import { Switch } from "./ui/switch";
import { Terminal } from "./ui/terminal";

export interface PipelineTrackerProps {
  job: JobSummary;
  events: JobEvent[];
  fingerprint?: DatasetFingerprint | null;
  rules?: CleaningRule[] | null;
  audit?: ComplianceAuditReport | null;
  isPolling: boolean;
  onCancelJob: () => void;
  cancelling: boolean;
  onStudyTopic: (topicId: string) => void;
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

export function PipelineTracker({
  job,
  events,
  fingerprint = null,
  rules = null,
  audit = null,
  isPolling,
  onCancelJob,
  cancelling,
  onStudyTopic,
}: PipelineTrackerProps) {
  const [autoScroll, setAutoScroll] = React.useState(true);
  const [logOpen, setLogOpen] = React.useState(() => !isTerminalStatus(job.status));
  const [selectedNodeId, setSelectedNodeId] = React.useState<string | null>(null);
  const logRef = React.useRef<HTMLDivElement>(null);

  React.useEffect(() => {
    if (autoScroll && logOpen && logRef.current) {
      logRef.current.scrollTop = logRef.current.scrollHeight;
    }
  }, [events.length, autoScroll, logOpen]);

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

  const totalTokens = job.llmPromptTokens + job.llmCompletionTokens;
  const isTerminal = isTerminalStatus(job.status);
  const latestEvent = events[events.length - 1];

  return (
    <Card className="overflow-hidden">
      <div className="flex flex-wrap items-start justify-between gap-4 border-b border-border p-5 sm:p-6">
        <div className="space-y-1 min-w-0">
          <div className="flex flex-wrap items-center gap-2.5">
            <h1 className="text-xl font-medium tracking-tight text-ink truncate">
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
            {formatBytes(job.totalBytes)} · Purges{" "}
            {formatRelativeTime(job.expiresAt)} (24h S3 failsafe)
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          <div
            className="inline-flex items-center gap-1.5 rounded-none border border-ink bg-surface-muted px-3 py-1 text-xs font-medium text-ink tabular-nums"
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

      {/* Interactive 8-Stage Visual Cleaning Roadmap */}
      <div className="border-b border-border bg-surface-muted/30 p-4 sm:p-5">
        <CleaningRoadmap
          nodes={roadmapNodes}
          selectedNodeId={selectedNodeId}
          onSelectNode={(id) =>
            setSelectedNodeId((prev) => (prev === id ? null : id))
          }
          onStudyTopic={onStudyTopic}
        />
      </div>

      {/* Live Telemetry Metrics Row */}
      <div className="grid grid-cols-2 gap-y-4 divide-x divide-border/70 border-b border-border py-4 sm:grid-cols-4">
        <div className="px-5 sm:px-6">
          <p className="text-xs text-ink-muted">Files uploaded</p>
          <p className="mt-1 text-xl font-medium text-ink tabular-nums">
            <NumberTicker value={job.uploadedFiles} />
            <span className="text-sm font-normal text-ink-muted">
              {" "}
              / {formatCount(job.totalFiles)}
            </span>
          </p>
        </div>

        <div className="px-5 sm:px-6">
          <p className="text-xs text-ink-muted">Anomalies caught</p>
          <p className="mt-1 text-xl font-medium text-ink tabular-nums">
            <NumberTicker value={job.anomaliesCaught} />
          </p>
        </div>

        <div className="px-5 sm:px-6 border-l-0 sm:border-l">
          <p className="text-xs text-ink-muted">PII fields / masked</p>
          <p className="mt-1 text-xl font-medium text-ink tabular-nums">
            <NumberTicker value={job.piiFieldsDetected} />
            <span className="text-sm font-normal text-ink-muted">
              {" "}
              / <NumberTicker value={job.piiValuesMasked} />
            </span>
          </p>
        </div>

        <div className="px-5 sm:px-6">
          <p className="text-xs text-ink-muted">Quality score</p>
          <div className="mt-1 flex items-center gap-1.5 text-xl font-medium text-ink tabular-nums">
            {job.qualityScoreBefore !== null ? (
              <>
                <NumberTicker value={job.qualityScoreBefore} decimals={1} />
                {job.qualityScoreAfter !== null && (
                  <>
                    <ArrowRight
                      className="h-4 w-4 text-ink-muted shrink-0"
                      aria-hidden="true"
                    />
                    <span className="text-ink">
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
      <div className="px-5 py-3 sm:px-6 border-b border-[var(--divider-soft)] flex items-center gap-3">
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
          className="flex items-start gap-2.5 border-b border-ink bg-ink px-5 py-3.5 text-sm text-canvas sm:px-6"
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

      {/* Magic UI Terminal-framed Execution Log (collapsible when done) */}
      <div className="no-print p-4 sm:p-5">
        <Collapsible open={logOpen} onOpenChange={setLogOpen}>
          <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
            <CollapsibleTrigger className="inline-flex min-h-9 sm:min-h-8 items-center gap-2 rounded-none px-2 text-xs font-medium text-ink hover:bg-surface-muted/70">
              <ChevronDown
                className={cn(
                  "h-3.5 w-3.5 text-ink-muted transition-transform",
                  !logOpen && "-rotate-90",
                )}
                aria-hidden="true"
              />
              Execution log ({formatCount(events.length)}{" "}
              {events.length === 1 ? "event" : "events"})
              {!logOpen && latestEvent && (
                <span className="hidden sm:inline truncate max-w-[380px] font-normal text-ink-muted">
                  · Latest: {latestEvent.message}
                </span>
              )}
            </CollapsibleTrigger>
            {logOpen && (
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

          <CollapsibleContent>
            <Terminal title="qengine · live-stream">
              <div
                ref={logRef}
                className="max-h-52 overflow-y-auto px-4 py-2"
                aria-live="polite"
              >
                {events.length === 0 ? (
                  <p className="py-3 font-sans text-xs text-ink-muted">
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
            </Terminal>
          </CollapsibleContent>
        </Collapsible>
      </div>
    </Card>
  );
}
