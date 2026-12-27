import * as React from "react";
import {
  AlertTriangle,
  BookOpen,
  Check,
  ChevronRight,
  Loader2,
  Pause,
} from "lucide-react";
import type { RoadmapNode } from "../lib/roadmapBuilder";
import { cn } from "../lib/utils";
import { Badge } from "./ui/badge";
import { BorderBeam } from "./ui/border-beam";

export interface CleaningRoadmapProps {
  nodes: RoadmapNode[];
  selectedNodeId: string | null;
  onSelectNode: (nodeId: string) => void;
  onStudyTopic: (topicId: string) => void;
}

export function CleaningRoadmap({
  nodes,
  selectedNodeId,
  onSelectNode,
  onStudyTopic,
}: CleaningRoadmapProps) {
  const selected =
    nodes.find((n) => n.id === selectedNodeId) ??
    nodes.find((n) => n.state === "active" || n.state === "paused") ??
    nodes[nodes.length - 1];

  return (
    <div className="space-y-4">
      {/* Desktop / Tablet connected 2x4 or 4x2 grid with hairline progress track */}
      <div className="hidden sm:grid sm:grid-cols-2 lg:grid-cols-4 gap-2.5">
        {nodes.map((node) => {
          const isSelected = selected?.id === node.id;
          return (
            <button
              key={node.id}
              type="button"
              onClick={() => onSelectNode(node.id)}
              aria-pressed={isSelected}
              className={cn(
                "group relative flex min-h-[88px] flex-col justify-between rounded-none border px-3.5 py-3 text-left transition-[border-color,background-color,box-shadow] duration-150",
                node.state === "done" &&
                  "border-border-strong bg-surface-solid/85 hover:border-border-strong",
                node.state === "active" &&
                  "border-ink bg-surface-muted",
                node.state === "paused" &&
                  "border-dashed border-border-strong bg-surface-muted",
                node.state === "failed" &&
                  "border-ink bg-ink text-canvas",
                node.state === "pending" &&
                  "border-border bg-surface-solid/45 opacity-80 hover:opacity-100",
                isSelected && "ring-2 ring-ink ring-offset-0",
              )}
            >
              <BorderBeam active={node.state === "active"} />
              <div className="flex items-start justify-between gap-2">
                <div className="flex items-center gap-2 min-w-0">
                  <span
                    className={cn(
                      "flex h-5 w-5 shrink-0 items-center justify-center rounded-none font-mono text-[10px] font-medium",
                      node.state === "done" && "border border-border-strong bg-canvas text-ink",
                      node.state === "active" && "bg-ink text-canvas",
                      node.state === "paused" && "border border-dashed border-border-strong bg-canvas text-ink",
                      node.state === "failed" && "border border-canvas/40 bg-canvas text-ink",
                      node.state === "pending" && "bg-surface-muted text-ink-muted",
                    )}
                  >
                    {node.state === "done" ? (
                      <Check className="h-3 w-3" aria-hidden="true" />
                    ) : node.state === "active" ? (
                      <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />
                    ) : node.state === "paused" ? (
                      <Pause className="h-2.5 w-2.5" aria-hidden="true" />
                    ) : node.state === "failed" ? (
                      <AlertTriangle className="h-2.5 w-2.5" aria-hidden="true" />
                    ) : (
                      node.stepNumber
                    )}
                  </span>
                  <span
                    className={cn(
                      "truncate text-sm font-medium",
                      node.state === "failed" ? "text-canvas" : "text-ink",
                    )}
                  >
                    {node.title}
                  </span>
                </div>
                <ChevronRight
                  className={cn(
                    "h-3.5 w-3.5 shrink-0 transition-transform",
                    node.state === "failed" ? "text-canvas/80" : "text-ink-muted",
                    isSelected && (node.state === "failed" ? "rotate-90 text-canvas" : "rotate-90 text-ink"),
                  )}
                  aria-hidden="true"
                />
              </div>

              <div className="mt-2 flex items-end justify-between gap-2">
                <span
                  className={cn(
                    "text-[11px] truncate",
                    node.state === "failed" ? "text-canvas/80" : "text-ink-muted",
                  )}
                >
                  {node.shortSubtitle}
                </span>
                {node.headlineMetric && (
                  <span
                    className={cn(
                      "font-mono text-[11px] font-medium tabular-nums shrink-0",
                      node.state === "failed" ? "text-canvas" : "text-ink",
                    )}
                  >
                    {node.headlineMetric}
                  </span>
                )}
              </div>
            </button>
          );
        })}
      </div>

      {/* Mobile vertical connected timeline (>=44px tap targets, zero horizontal scroll) */}
      <ol className="sm:hidden relative space-y-2 border-l border-border ml-3 pl-4">
        {nodes.map((node) => {
          const isSelected = selected?.id === node.id;
          return (
            <li key={node.id} className="relative">
              <span
                aria-hidden="true"
                className={cn(
                  "absolute -left-[25px] top-3.5 flex h-4 w-4 items-center justify-center rounded-none border-2 border-canvas",
                  node.state === "done" && "bg-ink",
                  node.state === "active" && "bg-ink",
                  node.state === "paused" && "bg-surface-muted border-ink",
                  node.state === "failed" && "bg-ink",
                  node.state === "pending" && "bg-border-strong",
                )}
              />
              <button
                type="button"
                onClick={() => onSelectNode(node.id)}
                className={cn(
                  "flex min-h-11 w-full items-center justify-between gap-2 rounded-none border px-3 py-2.5 text-left transition-colors",
                  isSelected
                    ? "border-ink bg-surface-muted"
                    : "border-border bg-surface-solid/75",
                )}
              >
                <div className="min-w-0">
                  <p className="text-sm font-medium text-ink truncate">
                    {node.stepNumber}. {node.title}
                  </p>
                  <p className="text-[11px] text-ink-muted truncate">
                    {node.shortSubtitle}
                  </p>
                </div>
                {node.headlineMetric && (
                  <span className="font-mono text-[11px] text-ink tabular-nums shrink-0">
                    {node.headlineMetric}
                  </span>
                )}
              </button>
            </li>
          );
        })}
      </ol>

      {/* Inline Clickable Operation Receipt Drawer */}
      {selected && (
        <div className="rounded-none border border-border bg-surface-solid/90 p-4">
          <div className="flex flex-wrap items-center justify-between gap-2 pb-3 border-b border-[var(--divider-soft)]">
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-mono text-[11px] uppercase tracking-[0.05em] text-ink-muted">
                  Stage {selected.stepNumber}/8 receipts
                </span>
                <h3 className="text-sm font-medium text-ink">{selected.title}</h3>
              </div>
              <p className="text-xs text-ink-muted">{selected.shortSubtitle}</p>
            </div>
            <button
              type="button"
              onClick={() => onStudyTopic(selected.learnTopicId)}
              className="no-print inline-flex min-h-10 sm:min-h-8 items-center gap-1.5 rounded-none border border-ink bg-surface-muted px-3 text-xs font-medium text-ink transition-colors hover:border-ink"
            >
              <BookOpen className="h-3.5 w-3.5" aria-hidden="true" />
              Learn how this works
            </button>
          </div>

          {selected.receipts.length === 0 ? (
            <p className="pt-3 text-xs text-ink-muted">
              Waiting for stage telemetry from the cloud engine — zero raw cell values are ever exposed.
            </p>
          ) : (
            <ul className="divide-y divide-border/60 pt-1 max-h-60 overflow-y-auto">
              {selected.receipts.slice(0, 20).map((rec) => (
                <li
                  key={rec.id}
                  className="flex flex-wrap items-start justify-between gap-2 py-2.5 text-xs"
                >
                  <div className="min-w-0 flex-1 space-y-0.5">
                    <p className="font-mono font-medium text-ink break-words">
                      {rec.label}
                    </p>
                    <p className="text-ink-muted leading-snug">{rec.detail}</p>
                  </div>
                  <div className="flex items-center gap-1.5 shrink-0">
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
                        className="tabular-nums text-[10px]"
                      >
                        {rec.rowsLabel}
                      </Badge>
                    )}
                    <button
                      type="button"
                      onClick={() => onStudyTopic(rec.learnTopicId)}
                      title="Study this technique"
                      aria-label={`Study ${rec.label}`}
                      className="no-print inline-flex h-8 w-8 sm:h-7 sm:w-7 items-center justify-center rounded-none border border-border bg-canvas text-ink-muted hover:border-border-strong hover:text-ink"
                    >
                      <BookOpen className="h-3 w-3" aria-hidden="true" />
                    </button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
