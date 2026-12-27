import * as React from "react";
import type {
  AppliedRuleAudit,
  ColumnDiffSummary,
  ColumnProfile,
  DatasetFingerprint,
  SchemaDriftEvent,
} from "@qanalysis/contracts";
import { partitionColumnOperations } from "../lib/roadmapBuilder";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "./ui/collapsible";
import {
  ChevronDown,
  ChevronRight,
  Search,
  ShieldAlert,
} from "lucide-react";
import {
  formatCount,
  formatNumberCompact,
  formatPercent,
} from "../lib/format";
import { cn } from "../lib/utils";
import { Badge } from "./ui/badge";
import { Card } from "./ui/card";
import { Progress } from "./ui/progress";

export interface ColumnHealthPanelProps {
  fingerprint: DatasetFingerprint;
  columnDiffs?: ColumnDiffSummary[];
  appliedRules?: AppliedRuleAudit[];
}

type ColumnFilter = "all" | "high_risk" | "pii" | "drift";

function riskBadgeVariant(
  risk: ColumnProfile["riskLevel"],
): "neutral" | "warning" | "danger" {
  switch (risk) {
    case "critical":
    case "high":
      return "danger";
    case "medium":
      return "warning";
    default:
      return "neutral";
  }
}

function driftBadgeVariant(
  severity: SchemaDriftEvent["severity"],
): "neutral" | "warning" | "danger" {
  switch (severity) {
    case "high":
      return "danger";
    case "warning":
      return "warning";
    default:
      return "neutral";
  }
}

function formatDriftKind(kind: SchemaDriftEvent["kind"]): string {
  switch (kind) {
    case "missing_column":
      return "Missing column";
    case "extra_column":
      return "Extra column";
    case "type_mismatch":
      return "Type mismatch";
  }
}

export function ColumnHealthPanel({
  fingerprint,
  columnDiffs = [],
  appliedRules = [],
}: ColumnHealthPanelProps) {
  const [query, setQuery] = React.useState("");
  const [filter, setFilter] = React.useState<ColumnFilter>("all");
  const [expanded, setExpanded] = React.useState<Set<string>>(() => new Set());
  const [diffOpen, setDiffOpen] = React.useState(false);

  const driftColumnSet = React.useMemo(() => {
    const s = new Set<string>();
    for (const d of fingerprint.schemaDrift) s.add(d.column);
    return s;
  }, [fingerprint.schemaDrift]);

  const counts = React.useMemo(() => {
    let highRisk = 0;
    let pii = 0;
    let drift = 0;
    for (const col of fingerprint.columns) {
      if (col.riskLevel === "high" || col.riskLevel === "critical") highRisk++;
      if (col.piiSignals.length > 0) pii++;
      if (driftColumnSet.has(col.name) || col.presentInFiles < col.totalFiles) drift++;
    }
    return { all: fingerprint.columns.length, highRisk, pii, drift };
  }, [fingerprint.columns, driftColumnSet]);

  const filteredColumns = React.useMemo(() => {
    const q = query.trim().toLowerCase();
    return fingerprint.columns.filter((col) => {
      if (q && !col.name.toLowerCase().includes(q) && !col.inferredType.toLowerCase().includes(q)) {
        return false;
      }
      if (filter === "high_risk") {
        return col.riskLevel === "high" || col.riskLevel === "critical";
      }
      if (filter === "pii") {
        return col.piiSignals.length > 0;
      }
      if (filter === "drift") {
        return driftColumnSet.has(col.name) || col.presentInFiles < col.totalFiles;
      }
      return true;
    });
  }, [fingerprint.columns, query, filter, driftColumnSet]);

  const toggleExpand = (name: string) => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(name)) next.delete(name);
      else next.add(name);
      return next;
    });
  };

  return (
    <div className="space-y-5">
      {/* Cross-file schema drift section */}
      {fingerprint.schemaDrift.length > 0 && (
        <Card className="overflow-hidden">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-5 py-4 sm:px-6">
            <div>
              <h2 className="text-md font-medium text-ink">
                Cross-file schema drift
              </h2>
              <p className="text-xs text-ink-muted">
                {formatCount(fingerprint.schemaDrift.length)} structural{" "}
                {fingerprint.schemaDrift.length === 1
                  ? "difference"
                  : "differences"}{" "}
                detected across {formatCount(fingerprint.totalFiles)} files
              </p>
            </div>
          </div>
          <ul className="divide-y divide-border/70">
            {fingerprint.schemaDrift.map((ev, idx) => (
              <li
                key={`${ev.column}-${ev.kind}-${idx}`}
                className="flex flex-wrap items-start justify-between gap-3 px-5 py-3.5 sm:px-6"
              >
                <div className="min-w-0 space-y-1 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-xs font-medium text-ink">
                      {ev.column}
                    </span>
                    <Badge variant={driftBadgeVariant(ev.severity)}>
                      {formatDriftKind(ev.kind)}
                    </Badge>
                    {ev.observedTypes.length > 0 && (
                      <span className="font-mono text-[11px] text-ink-muted">
                        {ev.observedTypes.join(" → ")}
                      </span>
                    )}
                  </div>
                  <p className="text-xs text-ink-muted leading-relaxed">
                    {ev.description}
                  </p>
                  {ev.sampleFileLabels.length > 0 && (
                    <p className="font-mono text-[11px] text-ink-muted truncate max-w-2xl">
                      Files: {ev.sampleFileLabels.join(", ")}
                    </p>
                  )}
                </div>
                <span className="text-xs text-ink-muted tabular-nums whitespace-nowrap">
                  {formatCount(ev.affectedFilesCount)}{" "}
                  {ev.affectedFilesCount === 1 ? "file" : "files"}
                </span>
              </li>
            ))}
          </ul>
        </Card>
      )}

      {/* Column Health Overview */}
      <Card className="overflow-hidden">
        <div className="space-y-4 border-b border-border px-5 py-4 sm:px-6">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h2 className="text-lg font-medium tracking-tight text-ink">
                Column health profile
              </h2>
              <p className="text-xs text-ink-muted tabular-nums">
                {formatCount(fingerprint.unifiedRowCount)} unified rows ·{" "}
                {formatCount(fingerprint.unifiedColumnCount)} columns ·{" "}
                {formatCount(fingerprint.emptyRowCount ?? 0)} blank rows ·{" "}
                {formatCount(fingerprint.exactDuplicateRowCount)} exact duplicates (
                {formatPercent(fingerprint.exactDuplicateRate)})
                {fingerprint.isSampled ? " · sampled (250k rows)" : ""}
              </p>
            </div>
            <Badge variant="accent">Zero sample values exposed</Badge>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="relative flex-1 min-w-[200px] max-w-sm">
              <Search
                className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-muted"
                aria-hidden="true"
              />
              <input
                type="search"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Filter columns by name or type…"
                aria-label="Filter columns"
                className="min-h-11 sm:min-h-9 w-full rounded-none border border-border-strong bg-surface-solid pl-9 pr-3 text-sm text-ink placeholder:text-ink-muted/75 focus:border-accent focus:outline-none"
              />
            </div>

            <div
              className="flex flex-wrap items-center gap-1.5"
              role="group"
              aria-label="Filter columns by risk category"
            >
              {(
                [
                  ["all", "All", counts.all],
                  ["high_risk", "Critical / High", counts.highRisk],
                  ["pii", "PII", counts.pii],
                  ["drift", "Drift", counts.drift],
                ] as const
              ).map(([key, label, count]) => {
                const active = filter === key;
                return (
                  <button
                    key={key}
                    type="button"
                    aria-pressed={active}
                    onClick={() => setFilter(key)}
                    className={cn(
                      "inline-flex min-h-10 sm:min-h-8 items-center gap-1.5 rounded-none border px-3 text-xs font-medium transition-colors",
                      active
                        ? "border-accent bg-surface-muted text-ink"
                        : "border-border bg-surface-solid/60 text-ink-muted hover:text-ink hover:bg-surface-muted",
                    )}
                  >
                    {label}
                    <span className="tabular-nums opacity-80">{count}</span>
                  </button>
                );
              })}
            </div>
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full min-w-[700px] text-left text-sm">
            <thead className="border-b border-border bg-surface-muted/40 text-xs font-medium text-ink-muted">
              <tr>
                <th className="w-9 px-3 py-2.5">
                  <span className="sr-only">Expand</span>
                </th>
                <th className="px-3 py-2.5">Column</th>
                <th className="px-3 py-2.5">Type</th>
                <th className="px-3 py-2.5 text-right">Null rate</th>
                <th className="px-3 py-2.5 text-right">Disguised nulls</th>
                <th className="px-3 py-2.5 text-right">
                  <span
                    className="inline-flex items-center justify-end gap-1"
                    title={
                      fingerprint.isSampled
                        ? "Estimated from a 250k-row Bernoulli sample using HyperLogLog."
                        : "Computed by the cloud engine using HyperLogLog cardinality sketches (may drift slightly on small columns)."
                    }
                  >
                    {fingerprint.isSampled ? "Distinct (sampled)" : "Distinct (est.)"}
                  </span>
                </th>
                <th className="px-3 py-2.5">PII</th>
                <th className="px-4 py-2.5 text-right">Risk</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border/70">
              {filteredColumns.length === 0 ? (
                <tr>
                  <td
                    colSpan={8}
                    className="px-6 py-10 text-center text-sm text-ink-muted"
                  >
                    No columns match the current filter.
                  </td>
                </tr>
              ) : (
                filteredColumns.map((col) => {
                  const isOpen = expanded.has(col.name);
                  const hasPii = col.piiSignals.length > 0;
                  const totalDisguised = col.disguisedNullCount;

                  return (
                    <React.Fragment key={col.name}>
                      <tr
                        className={cn(
                          "transition-colors hover:bg-surface-muted/40",
                          isOpen && "bg-surface-muted/35",
                        )}
                      >
                        <td className="px-3 py-2.5">
                          <button
                            type="button"
                            onClick={() => toggleExpand(col.name)}
                            aria-expanded={isOpen}
                            aria-label={`${isOpen ? "Collapse" : "Expand"} details for ${col.name}`}
                            className="flex h-9 w-9 sm:h-7 sm:w-7 items-center justify-center rounded-none text-ink-muted hover:bg-surface-muted hover:text-ink"
                          >
                            {isOpen ? (
                              <ChevronDown className="h-4 w-4" aria-hidden="true" />
                            ) : (
                              <ChevronRight className="h-4 w-4" aria-hidden="true" />
                            )}
                          </button>
                        </td>
                        <td className="px-3 py-2.5">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <button
                              type="button"
                              onClick={() => toggleExpand(col.name)}
                              className="text-left group"
                            >
                              <span className="font-mono text-xs font-medium text-ink group-hover:text-ink">
                                {col.name}
                              </span>
                              {col.presentInFiles < col.totalFiles && (
                                <span className="ml-2 text-[11px] text-ink tabular-nums">
                                  {col.presentInFiles}/{col.totalFiles} files
                                </span>
                              )}
                            </button>
                            {col.isKeyCandidate && (
                              <Badge variant="accent">PK</Badge>
                            )}
                            {col.isEmptyOrJunk && (
                              <Badge variant="warning">Junk</Badge>
                            )}
                            {(col.domainInvalidCount ?? 0) > 0 && (
                              <Badge variant="danger">
                                {formatCount(col.domainInvalidCount)} invalid
                              </Badge>
                            )}
                            {(col.clusterableVariantCount ?? 0) > 0 && (
                              <Badge variant="warning">
                                {formatCount(col.clusterableVariantCount)} variants
                              </Badge>
                            )}
                            {col.dominantValueShare !== null &&
                              col.dominantValueShare !== undefined &&
                              col.dominantValueShare >= 0.85 && (
                                <Badge variant="warning">
                                  Bias {formatPercent(col.dominantValueShare)}
                                </Badge>
                              )}
                          </div>
                        </td>
                        <td className="px-3 py-2.5 font-mono text-xs text-ink-muted">
                          {col.inferredType}
                          {col.suggestedType &&
                            col.suggestedType !== col.inferredType && (
                              <span className="text-ink">
                                {" "}
                                → {col.suggestedType}
                              </span>
                            )}
                        </td>
                        <td className="px-3 py-2.5 text-right tabular-nums text-xs">
                          <span
                            className={cn(
                              col.nullRate >= 0.25
                                ? "border border-ink bg-ink text-canvas px-1.5 py-0.5 font-medium"
                                : col.nullRate >= 0.05
                                  ? "text-ink"
                                  : "text-ink",
                            )}
                          >
                            {formatPercent(col.nullRate)}
                          </span>
                        </td>
                        <td className="px-3 py-2.5 text-right tabular-nums text-xs text-ink">
                          {totalDisguised > 0 ? formatCount(totalDisguised) : "—"}
                        </td>
                        <td className="px-3 py-2.5 text-right tabular-nums text-xs text-ink">
                          {formatCount(col.approxDistinct)}
                        </td>
                        <td className="px-3 py-2.5">
                          {hasPii ? (
                            <Badge variant="danger">
                              <ShieldAlert className="h-3 w-3" aria-hidden="true" />
                              {col.piiSignals
                                .map((p) => p.piiType.replace(/_/g, " "))
                                .join(", ")}
                            </Badge>
                          ) : (
                            <span className="text-xs text-ink-muted">—</span>
                          )}
                        </td>
                        <td className="px-4 py-2.5 text-right">
                          <Badge variant={riskBadgeVariant(col.riskLevel)}>
                            {col.riskLevel}
                          </Badge>
                        </td>
                      </tr>

                      {isOpen && (
                        <tr className="bg-surface-muted/25">
                          <td colSpan={8} className="px-6 py-4 sm:px-10">
                            <div className="grid gap-5 md:grid-cols-2 lg:grid-cols-3 text-xs">
                              {/* Hygiene & Risk Signals */}
                              <div className="space-y-2">
                                <p className="font-medium text-ink">
                                  Hygiene &amp; flags
                                </p>
                                <dl className="grid grid-cols-2 gap-y-1.5 text-ink-muted">
                                  <dt>Null count</dt>
                                  <dd className="text-right text-ink tabular-nums">
                                    {formatCount(col.nullCount)}
                                  </dd>
                                  <dt>Cardinality ratio</dt>
                                  <dd className="text-right text-ink tabular-nums">
                                    {formatPercent(col.cardinalityRatio)}
                                  </dd>
                                  <dt>Whitespace issues</dt>
                                  <dd className="text-right text-ink tabular-nums">
                                    {formatCount(col.whitespaceIssueCount)}
                                  </dd>
                                  <dt>Mixed case likely</dt>
                                  <dd className="text-right text-ink">
                                    {col.mixedCaseLikelihood ? "Yes" : "No"}
                                  </dd>
                                  <dt>String length</dt>
                                  <dd className="text-right text-ink tabular-nums">
                                    {col.minLength !== null && col.maxLength !== null
                                      ? `${col.minLength} – ${col.maxLength}`
                                      : "—"}
                                  </dd>
                                  <dt>Domain-invalid values</dt>
                                  <dd className={cn("text-right tabular-nums", (col.domainInvalidCount ?? 0) > 0 ? "text-ink underline font-medium" : "text-ink")}>
                                    {formatCount(col.domainInvalidCount ?? 0)}
                                  </dd>
                                  <dt>Clusterable typo variants</dt>
                                  <dd className={cn("text-right tabular-nums", (col.clusterableVariantCount ?? 0) > 0 ? "text-ink font-medium" : "text-ink")}>
                                    {formatCount(col.clusterableVariantCount ?? 0)}
                                  </dd>
                                  <dt>Dominant value share</dt>
                                  <dd className={cn("text-right tabular-nums", (col.dominantValueShare ?? 0) >= 0.85 ? "text-ink font-medium" : "text-ink")}>
                                    {col.dominantValueShare !== null && col.dominantValueShare !== undefined
                                      ? formatPercent(col.dominantValueShare)
                                      : "—"}
                                  </dd>
                                  <dt>Key / junk flags</dt>
                                  <dd className="text-right text-ink">
                                    {col.isKeyCandidate
                                      ? "PK candidate"
                                      : col.isEmptyOrJunk
                                        ? "Empty / junk"
                                        : "Standard"}
                                  </dd>
                                </dl>
                                {col.riskReasons.length > 0 && (
                                  <ul className="pt-1 space-y-1 text-ink-muted list-disc pl-4">
                                    {col.riskReasons.map((reason, i) => (
                                      <li key={i}>{reason}</li>
                                    ))}
                                  </ul>
                                )}
                              </div>

                              {/* Disguised nulls breakdown */}
                              <div className="space-y-2">
                                <p className="font-medium text-ink">
                                  Disguised null tokens
                                </p>
                                {col.disguisedNullTokens.length === 0 ? (
                                  <p className="text-ink-muted">
                                    No disguised null literals detected.
                                  </p>
                                ) : (
                                  <ul className="space-y-2">
                                    {col.disguisedNullTokens.map((tok) => {
                                      const maxCount = Math.max(
                                        ...col.disguisedNullTokens.map((t) => t.count),
                                        1,
                                      );
                                      return (
                                        <li
                                          key={tok.token || "__empty"}
                                          className="space-y-1"
                                        >
                                          <div className="flex items-center justify-between gap-2">
                                            <span className="font-mono text-ink">
                                              {tok.token === ""
                                                ? '"" (empty)'
                                                : tok.token === " "
                                                  ? '" " (space)'
                                                  : `"${tok.token}"`}
                                            </span>
                                            <span className="tabular-nums text-ink-muted">
                                              {formatCount(tok.count)}
                                            </span>
                                          </div>
                                          <Progress
                                            value={(tok.count / maxCount) * 100}
                                            size="sm"
                                            tone="warning"
                                            label={`Disguised null count for ${tok.token || "empty string"}`}
                                          />
                                        </li>
                                      );
                                    })}
                                  </ul>
                                )}

                                {col.piiSignals.length > 0 && (
                                  <div className="pt-2 space-y-1.5 border-t border-[var(--divider-soft)]">
                                    <p className="font-medium text-ink">
                                      PII regex counts (no sample values)
                                    </p>
                                    {col.piiSignals.map((sig) => (
                                      <div
                                        key={sig.piiType}
                                        className="flex items-center justify-between gap-2"
                                      >
                                        <span className="text-ink">
                                          {sig.piiType.replace(/_/g, " ")}{" "}
                                          <span className="text-ink-muted">
                                            ({sig.confidence} · {sig.detectedBy.replace(/_/g, " ")})
                                          </span>
                                        </span>
                                        <span className="tabular-nums text-ink font-medium underline">
                                          {formatCount(sig.matchCount)} (
                                          {formatPercent(sig.matchRate)})
                                        </span>
                                      </div>
                                    ))}
                                  </div>
                                )}
                              </div>

                              {/* Numeric Quantiles & Outliers */}
                              <div className="space-y-2">
                                <p className="font-medium text-ink">
                                  Distribution &amp; outliers
                                </p>
                                {col.numericStats ? (
                                  <>
                                  <dl className="grid grid-cols-2 gap-y-1.5 text-ink-muted tabular-nums">
                                    <dt>min</dt>
                                    <dd className="text-right text-ink">
                                      {formatNumberCompact(col.numericStats.min)}
                                    </dd>
                                    <dt>p25 / p50 / p75</dt>
                                    <dd className="text-right text-ink">
                                      {formatNumberCompact(col.numericStats.p25)} /{" "}
                                      {formatNumberCompact(col.numericStats.p50)} /{" "}
                                      {formatNumberCompact(col.numericStats.p75)}
                                    </dd>
                                    <dt>p99 / max</dt>
                                    <dd className="text-right text-ink">
                                      {formatNumberCompact(col.numericStats.p99)} /{" "}
                                      {formatNumberCompact(col.numericStats.max)}
                                    </dd>
                                    <dt>mean / stddev</dt>
                                    <dd className="text-right text-ink">
                                      {formatNumberCompact(col.numericStats.mean)} /{" "}
                                      {formatNumberCompact(col.numericStats.stddev)}
                                    </dd>
                                    <dt>skewness</dt>
                                    <dd className="text-right text-ink">
                                      {col.numericStats.skewness !== null
                                        ? col.numericStats.skewness.toFixed(2)
                                        : "—"}
                                    </dd>
                                    <dt>IQR outliers</dt>
                                    <dd className="text-right text-ink font-medium">
                                      {formatCount(col.numericStats.iqrOutlierCount)}{" "}
                                      ({formatPercent(col.numericStats.iqrOutlierRate)})
                                    </dd>
                                  </dl>
                                  {col.histogramBins && col.histogramBins.length > 0 && (
                                    <div className="pt-2 space-y-1.5">
                                      <p className="text-[11px] text-ink-muted">
                                        Value distribution (count-only bins)
                                      </p>
                                      {(() => {
                                        const bins = col.histogramBins;
                                        const maxBinCount = Math.max(...bins.map((b) => b.count), 1);
                                        return (
                                          <svg
                                            viewBox={`0 0 ${bins.length * 16} 40`}
                                            role="img"
                                            aria-label={`Histogram of ${col.name} across ${bins.length} bins`}
                                            className="h-12 w-full rounded-none border border-[var(--divider-soft)] bg-surface-solid/60 p-1"
                                          >
                                            {bins.map((bin, idx) => {
                                              const barH = Math.max(2, (bin.count / maxBinCount) * 32);
                                              return (
                                                <rect
                                                  key={idx}
                                                  x={idx * 16 + 2}
                                                  y={36 - barH}
                                                  width={12}
                                                  height={barH}
                                                  rx={2}
                                                  className="fill-accent/80"
                                                >
                                                  <title>
                                                    {`${formatNumberCompact(bin.lower)} – ${formatNumberCompact(bin.upper)}: ${formatCount(bin.count)} rows`}
                                                  </title>
                                                </rect>
                                              );
                                            })}
                                          </svg>
                                        );
                                      })()}
                                    </div>
                                  )}
                                  </>
                                ) : (
                                  <p className="text-ink-muted">
                                    Non-numeric column; quantile statistics not applicable.
                                  </p>
                                )}
                              </div>
                            </div>
                          </td>
                        </tr>
                      )}
                    </React.Fragment>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </Card>

      {/* Consolidated Before vs After Column Diff (collapsed by default) */}
      {columnDiffs.length > 0 && (
        <Card className="overflow-hidden print-avoid-break">
          <Collapsible open={diffOpen} onOpenChange={setDiffOpen}>
            <CollapsibleTrigger className="flex min-h-14 w-full items-center justify-between gap-4 px-5 py-4 text-left transition-colors hover:bg-surface-muted sm:px-6">
              <div className="flex items-center gap-2.5">
                <ChevronDown
                  className={cn(
                    "h-4 w-4 shrink-0 text-ink-muted transition-transform",
                    !diffOpen && "-rotate-90",
                  )}
                  aria-hidden="true"
                />
                <span className="text-sm font-medium text-ink">
                  Before vs. after column changes ({formatCount(columnDiffs.length)})
                </span>
              </div>
              <span className="hidden sm:inline text-xs text-ink-muted">
                Types, empty cells, and actions per column
              </span>
            </CollapsibleTrigger>

            <CollapsibleContent className="border-t border-[var(--divider-soft)]">
              <div className="overflow-x-auto">
                <table className="w-full min-w-[660px] text-left text-sm">
                  <thead className="border-b border-[var(--divider-soft)] bg-surface-muted text-[11px] font-mono uppercase tracking-[0.06em] text-ink-muted">
                    <tr>
                      <th className="px-5 py-2.5 sm:px-6">Column</th>
                      <th className="px-3 py-2.5">Type</th>
                      <th className="px-3 py-2.5 text-right">Empty</th>
                      <th className="px-3 py-2.5 text-right">Errors</th>
                      <th className="px-5 py-2.5 sm:px-6">Changes made</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--divider-soft)]">
                    {columnDiffs.map((diff) => {
                      const { activeOps } = partitionColumnOperations(
                        diff,
                        appliedRules,
                      );
                      return (
                        <tr key={diff.column}>
                          <td className="px-5 py-2.5 sm:px-6 font-mono text-xs text-ink">
                            {diff.column}
                          </td>
                          <td className="px-3 py-2.5 font-mono text-xs text-ink-muted whitespace-nowrap">
                            {diff.typeBefore === diff.typeAfter
                              ? diff.typeAfter
                              : `${diff.typeBefore} → ${diff.typeAfter}`}
                          </td>
                          <td className="px-3 py-2.5 text-right font-mono text-xs tabular-nums whitespace-nowrap text-ink">
                            {formatCount(diff.nullsBefore)} → {formatCount(diff.nullsAfter)}
                          </td>
                          <td className="px-3 py-2.5 text-right font-mono text-xs tabular-nums whitespace-nowrap text-ink">
                            {formatCount(diff.disguisedNullsBefore)} →{" "}
                            {formatCount(diff.disguisedNullsAfter)}
                          </td>
                          <td className="px-5 py-2.5 sm:px-6">
                            {activeOps.length === 0 ? (
                              <span className="text-xs text-ink-muted">No changes</span>
                            ) : (
                              <div className="flex flex-wrap gap-1.5">
                                {activeOps.map((op) => (
                                  <span
                                    key={op}
                                    className="border border-[var(--divider-soft)] bg-surface-muted px-1.5 py-0.5 font-mono text-[10px] text-ink"
                                  >
                                    {op}
                                  </span>
                                ))}
                              </div>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </CollapsibleContent>
          </Collapsible>
        </Card>
      )}
    </div>
  );
}
