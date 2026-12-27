import {
  AlertTriangle,
  CheckCircle2,
  Loader2,
  MemoryStick,
  RotateCcw,
  X,
} from "lucide-react";
import type { UploadPoolSnapshot, UploadQueueItem } from "../lib/uploader";
import {
  formatBytes,
  formatCount,
  formatPercent,
  formatThroughput,
} from "../lib/format";
import { Card } from "./ui/card";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Progress } from "./ui/progress";

export interface UploadQueueProps {
  datasetName: string;
  snapshot: UploadPoolSnapshot;
  onRetryFile: (fileId: string) => void;
  onCancelFile: (fileId: string) => void;
  onCancelAll: () => void;
}

function statusBadge(status: UploadQueueItem["status"]) {
  switch (status) {
    case "completed":
      return (
        <Badge variant="success">
          <CheckCircle2 className="h-3 w-3" aria-hidden="true" />
          Uploaded
        </Badge>
      );
    case "uploading":
    case "initializing":
    case "completing":
      return (
        <Badge variant="accent">
          <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />
          {status === "initializing"
            ? "Preparing"
            : status === "completing"
              ? "Finalizing"
              : "Uploading"}
        </Badge>
      );
    case "failed":
      return (
        <Badge variant="danger">
          <AlertTriangle className="h-3 w-3" aria-hidden="true" />
          Failed
        </Badge>
      );
    case "cancelled":
      return <Badge variant="neutral">Cancelled</Badge>;
    default:
      return <Badge variant="neutral">Queued</Badge>;
  }
}

export function UploadQueue({
  datasetName,
  snapshot,
  onRetryFile,
  onCancelFile,
  onCancelAll,
}: UploadQueueProps) {
  const overallRatio =
    snapshot.totalBytes > 0 ? snapshot.uploadedBytes / snapshot.totalBytes : 0;

  return (
    <Card className="overflow-hidden">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-border p-5 sm:p-6">
        <div className="space-y-1 min-w-0">
          <h2 className="text-lg font-medium tracking-tight text-ink truncate">
            Uploading {datasetName}
          </h2>
          <p className="text-sm text-ink-muted tabular-nums">
            {formatCount(snapshot.completedFiles)} / {formatCount(snapshot.totalFiles)} files ·{" "}
            {formatBytes(snapshot.uploadedBytes)} of {formatBytes(snapshot.totalBytes)} (
            {formatPercent(overallRatio, 0)})
            {snapshot.aggregateBytesPerSecond > 0
              ? ` · ${formatThroughput(snapshot.aggregateBytesPerSecond)}`
              : ""}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          <div
            className="inline-flex items-center gap-2 rounded-none border border-border bg-surface-muted/60 px-3 py-1.5 text-xs"
            title="Actual bytes of sliced File chunks currently held in browser RAM during multipart upload."
          >
            <MemoryStick className="h-3.5 w-3.5 text-ink" aria-hidden="true" />
            <span className="text-ink-muted">Active browser buffer</span>
            <span className="font-medium text-ink tabular-nums">
              {formatBytes(snapshot.activeChunkBytesInMemory)}
            </span>
            {snapshot.peakChunkBytesInMemory > 0 && (
              <span className="text-ink-muted tabular-nums hidden sm:inline">
                (peak {formatBytes(snapshot.peakChunkBytesInMemory)})
              </span>
            )}
          </div>

          {snapshot.isRunning && (
            <Button variant="destructive" size="sm" onClick={onCancelAll}>
              Cancel all
            </Button>
          )}
        </div>
      </div>

      <div className="px-5 pt-4 pb-3 sm:px-6">
        <Progress
          value={overallRatio * 100}
          label="Overall upload progress"
          tone={snapshot.hasFailures ? "warning" : "accent"}
        />
      </div>

      <ul className="divide-y divide-border/70">
        {snapshot.items.map((item) => {
          const fileRatio =
            item.sizeBytes > 0
              ? item.uploadedBytes / item.sizeBytes
              : item.status === "completed"
                ? 1
                : 0;
          const canCancel =
            item.status === "pending" ||
            item.status === "initializing" ||
            item.status === "uploading";
          const canRetry = item.status === "failed" || item.status === "cancelled";

          return (
            <li key={item.fileId} className="px-5 py-3.5 sm:px-6 space-y-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="truncate font-mono text-xs text-ink max-w-full sm:max-w-[360px]">
                      {item.relativePath}
                    </span>
                    {statusBadge(item.status)}
                  </div>
                  <p className="mt-0.5 text-xs text-ink-muted tabular-nums">
                    {formatCount(item.completedParts)} / {formatCount(item.totalParts)} parts ·{" "}
                    {formatBytes(item.uploadedBytes)} / {formatBytes(item.sizeBytes)}
                    {item.status === "uploading" && item.bytesPerSecond > 0
                      ? ` · ${formatThroughput(item.bytesPerSecond)}`
                      : ""}
                  </p>
                </div>

                <div className="flex items-center gap-1.5">
                  {canRetry && (
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() => onRetryFile(item.fileId)}
                    >
                      <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
                      Retry
                    </Button>
                  )}
                  {canCancel && (
                    <Button
                      variant="ghost"
                      size="icon"
                      onClick={() => onCancelFile(item.fileId)}
                      aria-label={`Cancel upload for ${item.relativePath}`}
                      className="h-9 w-9 sm:h-8 sm:w-8"
                    >
                      <X className="h-4 w-4" aria-hidden="true" />
                    </Button>
                  )}
                </div>
              </div>

              <Progress
                value={fileRatio * 100}
                size="sm"
                label={`Upload progress for ${item.fileName}`}
                tone={
                  item.status === "completed"
                    ? "success"
                    : item.status === "failed"
                      ? "danger"
                      : "accent"
                }
              />

              {item.errorMessage && (
                <p className="border border-ink bg-ink px-2.5 py-1.5 font-mono text-xs text-canvas">
                  {item.errorMessage}
                </p>
              )}
            </li>
          );
        })}
      </ul>
    </Card>
  );
}
