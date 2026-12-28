import * as React from "react";
import {
  BarChart3,
  Brain,
  Check,
  Columns3,
  Cpu,
  Edit3,
  ShieldCheck,
  Sparkles,
  Zap,
} from "lucide-react";
import type { BrowserFilePreview } from "../lib/browserPreview";
import { suggestSnakeHeader } from "../lib/browserPreview";
import {
  isValidSafeColumnName,
  type AnalysisGoal,
  type OutlierPreference,
  type PreflightPreferences,
} from "../lib/preflightPresets";
import { formatBytes, formatCount } from "../lib/format";
import { cn } from "../lib/utils";
import { Badge } from "./ui/badge";
import { Card } from "./ui/card";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "./ui/collapsible";

export interface PreflightIntakePanelProps {
  previews: BrowserFilePreview[];
  preferences: PreflightPreferences;
  onChangePreferences: (next: PreflightPreferences) => void;
  reviewMode: boolean;
  compact?: boolean;
}

const GOAL_CARDS: ReadonlyArray<{
  id: AnalysisGoal;
  title: string;
  desc: string;
  icon: React.ReactNode;
}> = [
  {
    id: "bi_dashboard",
    title: "BI & Dashboards",
    desc: "Keep raw units & flag outliers. ML scaling stays off.",
    icon: <BarChart3 className="h-4 w-4" aria-hidden="true" />,
  },
  {
    id: "ml_modeling",
    title: "ML Modeling",
    desc: "Enable scaling, binning & one-hot encoding rules.",
    icon: <Brain className="h-4 w-4" aria-hidden="true" />,
  },
  {
    id: "strict_privacy",
    title: "Strict Privacy",
    desc: "Force salted SHA-256 PII hashing & keep stats unguessed.",
    icon: <ShieldCheck className="h-4 w-4" aria-hidden="true" />,
  },
  {
    id: "quick_hygiene",
    title: "Quick Hygiene",
    desc: "Headers, nulls, types & dedup — minimal fills.",
    icon: <Zap className="h-4 w-4" aria-hidden="true" />,
  },
];

export function PreflightIntakePanel({
  previews,
  preferences,
  onChangePreferences,
  reviewMode,
  compact = false,
}: PreflightIntakePanelProps) {
  const [renamesOpen, setRenamesOpen] = React.useState(false);

  const primary = previews[0];
  const totalBytes = previews.reduce((acc, p) => acc + p.sizeBytes, 0);
  const estTotalRows = previews.every((p) => p.estimatedRows !== null)
    ? previews.reduce((acc, p) => acc + (p.estimatedRows ?? 0), 0)
    : null;
  const routesBatch = previews.some((p) => p.computeRoute === "batch_spot_r7gd");
  const allCols = primary?.columns ?? [];

  const setGoal = (goal: AnalysisGoal) => {
    onChangePreferences({
      ...preferences,
      goal,
      savedAt: new Date().toISOString(),
    });
  };

  const setOutlier = (outlierPolicy: OutlierPreference) => {
    onChangePreferences({
      ...preferences,
      outlierPolicy,
      savedAt: new Date().toISOString(),
    });
  };

  const setRename = (rawCol: string, value: string) => {
    const nextRenames = { ...preferences.columnRenames };
    if (!value.trim()) delete nextRenames[rawCol];
    else nextRenames[rawCol] = value;
    onChangePreferences({
      ...preferences,
      columnRenames: nextRenames,
      savedAt: new Date().toISOString(),
    });
  };

  return (
    <Card className="overflow-hidden no-print">
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-border bg-surface-muted/40 px-5 py-4 sm:px-6">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <Sparkles className="h-4 w-4 text-ink" aria-hidden="true" />
            <h2 className="text-md font-medium text-ink">
              Instant Pre-Flight Brief &amp; Cleaning Goal
            </h2>
            <Badge variant={routesBatch ? "accent" : "neutral"} className="font-mono text-[11px]">
              <Cpu className="h-3 w-3" aria-hidden="true" />
              {routesBatch ? "AWS Batch Spot (r7gd.2xlarge)" : "Local Engine (t4g.micro)"}
            </Badge>
          </div>
          <p className="text-xs text-ink-muted">
            {primary?.isTextSampled
              ? `Peeked first 256 KB in <15ms — zero full-file buffering in RAM.`
              : `Format metadata staged — full schema will be profiled in the cloud.`}
            {" "}
            {reviewMode
              ? "Your goal, outlier, and rename choices apply automatically when Recipe Review opens."
              : "Auto-apply runs with safe defaults; switch to Review mode to customize before cleaning."}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs tabular-nums">
          <span className="rounded-none border border-border bg-surface-solid px-2.5 py-1 text-ink">
            {formatBytes(totalBytes)}
          </span>
          {estTotalRows !== null && (
            <span className="rounded-none border border-border bg-surface-solid px-2.5 py-1 text-ink">
              ~{formatCount(estTotalRows)} rows
            </span>
          )}
          {primary?.columnCount !== null && primary?.columnCount !== undefined && (
            <span className="rounded-none border border-border bg-surface-solid px-2.5 py-1 text-ink">
              {formatCount(primary.columnCount)} cols
            </span>
          )}
        </div>
      </div>

      <div className={cn("space-y-5 p-5 sm:p-6", compact && "p-4 sm:p-5 space-y-4")}>
        {/* Detected columns preview chips */}
        {primary && (
          <div className="space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="inline-flex items-center gap-1.5 text-xs font-medium text-ink-muted">
                <Columns3 className="h-3.5 w-3.5" aria-hidden="true" />
                {allCols.length > 0
                  ? `Detected columns (${allCols.length})`
                  : primary.note}
              </span>
              {primary.disguisedNullHitsInSample > 0 && (
                <Badge variant="warning" className="text-[11px]">
                  {formatCount(primary.disguisedNullHitsInSample)} disguised null(s) in peek
                </Badge>
              )}
            </div>
            {allCols.length > 0 && (
              <div className="flex flex-wrap gap-1.5">
                {allCols.slice(0, 24).map((col) => (
                  <span
                    key={col.name}
                    className="inline-flex items-center gap-1.5 rounded-none border border-border bg-canvas px-2.5 py-1 font-mono text-[11px] text-ink"
                  >
                    <span className="truncate max-w-[160px]">{col.name}</span>
                    <span className="text-[10px] text-ink-muted">{col.roughKind}</span>
                  </span>
                ))}
                {allCols.length > 24 && (
                  <span className="rounded-none border border-dashed border-border px-2.5 py-1 text-[11px] text-ink-muted">
                    +{allCols.length - 24} more
                  </span>
                )}
              </div>
            )}
          </div>
        )}

        {/* Analysis Goal Selector */}
        <div className="space-y-2">
          <p className="text-xs font-medium text-ink">
            What is your analysis goal?
          </p>
          <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-4">
            {GOAL_CARDS.map((goal) => {
              const active = preferences.goal === goal.id;
              return (
                <button
                  key={goal.id}
                  type="button"
                  disabled={!reviewMode}
                  onClick={() => setGoal(goal.id)}
                  className={cn(
                    "relative flex min-h-11 flex-col items-start rounded-none border p-3.5 text-left transition-[border-color,background-color] duration-150",
                    active
                      ? "border-ink bg-surface-muted text-ink"
                      : "border-border bg-surface-solid text-ink hover:border-border-strong",
                    !reviewMode && "opacity-65 cursor-not-allowed",
                  )}
                >
                  <div className="flex w-full items-center justify-between gap-2">
                    <span className="text-ink">{goal.icon}</span>
                    {active && (
                      <span className="flex h-4 w-4 items-center justify-center rounded-none bg-accent text-accent-ink">
                        <Check className="h-2.5 w-2.5" aria-hidden="true" />
                      </span>
                    )}
                  </div>
                  <span className="mt-2 text-sm font-medium">{goal.title}</span>
                  <span className="mt-0.5 text-[11px] leading-snug text-ink-muted">
                    {goal.desc}
                  </span>
                </button>
              );
            })}
          </div>
        </div>

        {/* Outlier policy + optional quick renames */}
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-none border border-[var(--divider-soft)] bg-surface-muted/35 px-4 py-3">
          <div className="space-y-0.5">
            <p className="text-xs font-medium text-ink">Statistical outlier policy</p>
            <p className="text-[11px] text-ink-muted">
              Default flags extremes without changing real values.
            </p>
          </div>
          <div className="inline-flex rounded-none border border-border bg-surface-solid p-0.5">
            {(
              [
                { id: "flag_only", label: "Flag only" },
                { id: "clip_iqr", label: "Clip IQR" },
              ] as const
            ).map((opt) => (
              <button
                key={opt.id}
                type="button"
                disabled={!reviewMode}
                onClick={() => setOutlier(opt.id)}
                className={cn(
                  "min-h-9 sm:min-h-7 rounded-none px-3 text-xs font-medium transition-colors",
                  preferences.outlierPolicy === opt.id
                    ? "bg-accent text-accent-ink"
                    : "text-ink-muted hover:text-ink",
                  !reviewMode && "opacity-65 cursor-not-allowed",
                )}
              >
                {opt.label}
              </button>
            ))}
          </div>
        </div>

        {allCols.length > 0 && reviewMode && (
          <Collapsible open={renamesOpen} onOpenChange={setRenamesOpen}>
            <CollapsibleTrigger className="inline-flex min-h-10 sm:min-h-8 items-center gap-1.5 rounded-none border border-border bg-surface-solid px-3 text-xs font-medium text-ink hover:border-border-strong">
              <Edit3 className="h-3.5 w-3.5 text-ink" aria-hidden="true" />
              {renamesOpen ? "Hide column options" : "Customize or exclude columns (optional)"}
              {(Object.keys(preferences.columnRenames).length > 0 || (preferences.excludedColumns?.length ?? 0) > 0) && (
                <Badge variant="accent" className="ml-1 px-1.5 py-0 text-[10px]">
                  {Object.keys(preferences.columnRenames).length + (preferences.excludedColumns?.length ?? 0)} set
                </Badge>
              )}
            </CollapsibleTrigger>
            <CollapsibleContent className="mt-3 grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
              {allCols.slice(0, 18).map((col, idx) => {
                const draft = preferences.columnRenames[col.name] ?? "";
                const invalid = draft.trim().length > 0 && !isValidSafeColumnName(draft);
                const excluded = (preferences.excludedColumns ?? []).includes(col.name);
                const toggleExclude = () => {
                  const prev = preferences.excludedColumns ?? [];
                  const next = excluded ? prev.filter((c) => c !== col.name) : [...prev, col.name];
                  onChangePreferences({
                    ...preferences,
                    excludedColumns: next,
                    savedAt: new Date().toISOString(),
                  });
                };
                return (
                  <div key={col.name} className={cn("space-y-1", excluded && "opacity-55")}>
                    <div className="flex items-center justify-between gap-2">
                      <label
                        htmlFor={`rename-${idx}`}
                        className={cn("block truncate font-mono text-[11px] text-ink-muted", excluded && "line-through")}
                      >
                        {col.name}
                      </label>
                      <label className="inline-flex items-center gap-1 text-[10px] font-mono text-ink-muted cursor-pointer">
                        <input
                          type="checkbox"
                          checked={!excluded}
                          onChange={toggleExclude}
                          aria-label={`Include ${col.name}`}
                          className="h-3 w-3 accent-accent"
                        />
                        Keep
                      </label>
                    </div>
                    <input
                      id={`rename-${idx}`}
                      type="text"
                      disabled={excluded}
                      value={draft}
                      onChange={(e) => setRename(col.name, e.target.value)}
                      placeholder={excluded ? "Excluded" : suggestSnakeHeader(col.name, idx)}
                      className={cn(
                        "min-h-10 sm:min-h-8 w-full rounded-none border bg-surface-solid px-2.5 font-mono text-xs text-ink placeholder:text-ink-muted/60 focus:outline-none",
                        invalid
                          ? "border-danger focus:border-danger"
                          : "border-border-strong focus:border-accent",
                      )}
                    />
                  </div>
                );
              })}
            </CollapsibleContent>
          </Collapsible>
        )}
      </div>
    </Card>
  );
}
