import * as React from "react";
import {
  AlertTriangle,
  Check,
  ChevronRight,
  Loader2,
  Pause,
} from "lucide-react";
import {
  partitionAndSortReceipts,
  type RoadmapNode,
} from "../lib/roadmapBuilder";
import { cn } from "../lib/utils";
import { Badge } from "./ui/badge";

export interface CleaningRoadmapProps {
  nodes: RoadmapNode[];
  selectedNodeId: string | null;
  onSelectNode: (nodeId: string) => void;
}

function statusText(node: RoadmapNode): string {
  if (node.headlineMetric) return node.headlineMetric;
  switch (node.state) {
    case "done":
      return "Done";
    case "active":
      return "Running…";
    case "paused":
      return "Review";
    case "failed":
      return "Stopped";
    default:
      return "Waiting";
  }
}

export function CleaningRoadmap({
  nodes,
  selectedNodeId,
  onSelectNode,
}: CleaningRoadmapProps) {
  const [showSkipped, setShowSkipped] = React.useState(false);

  const selected =
    nodes.find((n) => n.id === selectedNodeId) ??
    nodes.find((n) => n.state === "active" || n.state === "paused") ??
    nodes[0];

  const { primary: primaryReceipts, skipped: skippedReceipts } = React.useMemo(
    () => partitionAndSortReceipts(selected?.receipts ?? []),
    [selected?.receipts],
  );

  // Reset skipped filter when changing stages so each step opens cleanly.
  React.useEffect(() => {
    setShowSkipped(false);
  }, [selected?.id]);

  const visibleReceipts = showSkipped
    ? [...primaryReceipts, ...skippedReceipts]
    : primaryReceipts;

  return (
    <div className="space-y-5">
      {/* Airy list of 8 internal steps (flat rows, zero heavy box nesting) */}
      <div className="grid gap-2 sm:grid-cols-2">
        {nodes.map((node) => {
          const isSelected = selected?.id === node.id;
          return (
            <button
              key={node.id}
              type="button"
              onClick={() => onSelectNode(node.id)}
              aria-pressed={isSelected}
              className={cn(
                "flex min-h-[58px] items-center justify-between gap-3 border px-4 py-3 text-left transition-colors",
                isSelected
                  ? "border-[var(--border-frame)] bg-surface-muted"
                  : "border-[var(--divider-soft)] bg-canvas/70 hover:border-[var(--border-frame)]",
                node.state === "pending" && !isSelected && "opacity-70",
              )}
            >
              <div className="flex items-center gap-3 min-w-0">
                <span
                  className={cn(
                    "flex h-6 w-6 shrink-0 items-center justify-center font-mono text-[10px] font-medium",
                    node.state === "done" && "border border-[var(--border-frame)] bg-canvas text-ink",
                    node.state === "active" && "bg-ink text-canvas",
                    node.state === "paused" && "border border-dashed border-[var(--border-frame)] bg-surface-muted text-ink",
                    node.state === "failed" && "bg-ink text-canvas",
                    node.state === "pending" && "bg-surface-muted text-ink-muted",
                  )}
                >
                  {node.state === "done" ? (
                    <Check className="h-3.5 w-3.5" aria-hidden="true" />
                  ) : node.state === "active" ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                  ) : node.state === "paused" ? (
                    <Pause className="h-3 w-3" aria-hidden="true" />
                  ) : node.state === "failed" ? (
                    <AlertTriangle className="h-3 w-3" aria-hidden="true" />
                  ) : (
                    node.stepNumber
                  )}
                </span>
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <p className="text-sm font-medium text-ink truncate">
                      {node.title}
                    </p>
                    {node.revised && (
                      <Badge variant="accent" className="text-[10px] px-1.5 py-0">
                        Revised
                      </Badge>
                    )}
                  </div>
                  <p className="text-xs text-ink-muted truncate">
                    {node.shortSubtitle}
                  </p>
                </div>
              </div>

              <div className="flex items-center gap-2 shrink-0">
                <span
                  className={cn(
                    "font-mono text-[11px] tabular-nums",
                    node.state === "pending" ? "text-ink-muted" : "text-ink",
                  )}
                >
                  {statusText(node)}
                </span>
                <ChevronRight
                  className={cn(
                    "h-3.5 w-3.5 text-ink-muted transition-transform",
                    isSelected && "rotate-90 text-ink",
                  )}
                  aria-hidden="true"
                />
              </div>
            </button>
          );
        })}
      </div>

      {/* Selected Step Details (APPLIED first, SKIPPED hidden behind toggle) */}
      {selected && (
        <div className="border-t border-[var(--divider-soft)] pt-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="min-w-0">
              <p className="text-sm font-medium text-ink">
                Step {selected.stepNumber}: {selected.title}
              </p>
              <p className="text-xs text-ink-muted">{selected.shortSubtitle}</p>
            </div>

            <div className="flex flex-wrap items-center gap-3">
              {skippedReceipts.length > 0 && (
                <button
                  type="button"
                  onClick={() => setShowSkipped((v) => !v)}
                  className="font-mono text-[11px] text-ink-muted underline underline-offset-4 hover:text-ink"
                >
                  {showSkipped
                    ? `Hide skipped (${skippedReceipts.length})`
                    : `Show skipped (${skippedReceipts.length})`}
                </button>
              )}
            </div>
          </div>

          {visibleReceipts.length === 0 ? (
            <p className="text-xs text-ink-muted py-1">
              {selected.state === "pending"
                ? "This step has not started yet."
                : skippedReceipts.length > 0
                  ? `No changes were needed here (${skippedReceipts.length} skipped).`
                  : "Waiting for updates from the server…"}
            </p>
          ) : (
            <ul className="divide-y divide-[var(--divider-soft)] max-h-60 overflow-y-auto">
              {visibleReceipts.slice(0, 20).map((rec) => (
                <li
                  key={rec.id}
                  className="flex flex-wrap items-start justify-between gap-3 py-2.5 text-xs"
                >
                  <div className="min-w-0 flex-1 space-y-0.5">
                    <p className="font-mono text-ink break-words">{rec.label}</p>
                    <p className="text-ink-muted leading-snug">{rec.detail}</p>
                  </div>
                  {rec.rowsLabel && (
                    <Badge
                      variant={
                        rec.tone === "success"
                          ? "success"
                          : rec.tone === "warning"
                            ? "warning"
                            : rec.tone === "accent"
                              ? "accent"
                              : "neutral"
                      }
                      className="tabular-nums text-[10px] shrink-0"
                    >
                      {rec.rowsLabel}
                    </Badge>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
