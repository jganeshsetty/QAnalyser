import * as React from "react";
import type {
  ComplianceAuditReport,
  DownloadUrlsResponse,
  JobEvent,
} from "@qanalysis/contracts";
import {
  Check,
  CheckCircle2,
  ChevronDown,
  Copy,
  Download,
  FileJson,
  FileSpreadsheet,
  Printer,
  XCircle,
} from "lucide-react";
import { downloadArtifact, getDownloadUrls } from "../lib/api";
import {
  formatBytes,
  formatCount,
  formatDuration,
  truncateHash,
} from "../lib/format";
import {
  buildPlainEnglishBullets,
  cleanGateDetail,
  extractUncompressedSavings,
  extractZipInnerFileCount,
  humanizeGateName,
  partitionAndSortAppliedRules,
  partitionAppliedRulesByImpact,
} from "../lib/roadmapBuilder";
import { cn } from "../lib/utils";
import { PlainEnglishReport } from "./PlainEnglishReport";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Card } from "./ui/card";
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "./ui/collapsible";
import { RollButton } from "./ui/roll-button";
import { Tooltip } from "./ui/tooltip";

export interface AuditReportViewProps {
  audit: ComplianceAuditReport;
  jobToken: string;
  jobExpiresAt?: string;
  events?: JobEvent[];
}

function CopyHashButton({ label, value }: { label: string; value: string }) {
  const [copied, setCopied] = React.useState(false);

  const onCopy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    } catch {
      // Clipboard unavailable.
    }
  };

  return (
    <button
      type="button"
      onClick={onCopy}
      aria-label={`Copy ${label} SHA-256 hash`}
      className="no-print inline-flex min-h-9 sm:min-h-7 items-center gap-1 border border-[var(--border-frame)] bg-canvas px-2 font-mono text-[10px] uppercase tracking-[0.06em] text-ink transition-colors hover:bg-ink hover:text-canvas"
    >
      {copied ? (
        <>
          <Check className="h-3 w-3" aria-hidden="true" />
          <span>Copied</span>
        </>
      ) : (
        <>
          <Copy className="h-3 w-3" aria-hidden="true" />
          <span>Copy</span>
        </>
      )}
    </button>
  );
}

export function AuditReportView({
  audit,
  jobToken,
  events = [],
}: AuditReportViewProps) {
  const [downloads, setDownloads] = React.useState<DownloadUrlsResponse | null>(
    null,
  );
  const [loadingUrls, setLoadingUrls] = React.useState(false);
  const [downloadError, setDownloadError] = React.useState<string | null>(null);
  const [downloadingKey, setDownloadingKey] = React.useState<string | null>(null);

  // Heavy secondary sections start cleanly collapsed so Downloads + Summary sit above the fold.
  const [gatesOpen, setGatesOpen] = React.useState(false);
  const [rulesOpen, setRulesOpen] = React.useState(false);
  const [techOpen, setTechOpen] = React.useState(false);
  const [showSkippedRules, setShowSkippedRules] = React.useState(false);
  const [analystNotes, setAnalystNotes] = React.useState("");

  const ensureDownloadUrls = React.useCallback(async () => {
    if (downloads) return downloads;
    setLoadingUrls(true);
    setDownloadError(null);
    try {
      const res = await getDownloadUrls(audit.jobId, jobToken);
      setDownloads(res);
      return res;
    } catch (err) {
      setDownloadError(
        err instanceof Error ? err.message : "Failed to fetch download URLs",
      );
      return null;
    } finally {
      setLoadingUrls(false);
    }
  }, [audit.jobId, jobToken, downloads]);

  const handleDownloadBundle = async () => {
    setDownloadingKey("__bundle");
    setDownloadError(null);
    try {
      const res = await ensureDownloadUrls();
      if (!res?.bundleDownloadUrl || !audit.bundleFile) return;
      await downloadArtifact(
        res.bundleDownloadUrl,
        res.bundleFileName ?? audit.bundleFile.fileName,
        audit.jobId,
        jobToken,
      );
    } catch (err) {
      setDownloadError(
        err instanceof Error ? err.message : "ZIP bundle download failed",
      );
    } finally {
      setDownloadingKey(null);
    }
  };

  const handleDownloadCsv = async () => {
    setDownloadingKey("__csv");
    setDownloadError(null);
    try {
      const res = await ensureDownloadUrls();
      if (!res?.csvDownloadUrl || !audit.csvFile) return;
      await downloadArtifact(
        res.csvDownloadUrl,
        res.csvFileName ?? audit.csvFile.fileName,
        audit.jobId,
        jobToken,
      );
    } catch (err) {
      setDownloadError(
        err instanceof Error ? err.message : "CSV download failed",
      );
    } finally {
      setDownloadingKey(null);
    }
  };

  const handleDownloadParquet = async (
    downloadUrl: string,
    fileName: string,
    objectKey: string,
  ) => {
    setDownloadingKey(objectKey);
    setDownloadError(null);
    try {
      await downloadArtifact(downloadUrl, fileName, audit.jobId, jobToken);
    } catch (err) {
      setDownloadError(
        err instanceof Error ? err.message : "Parquet download failed",
      );
    } finally {
      setDownloadingKey(null);
    }
  };

  const handleDownloadFirstOrFetch = async () => {
    const res = await ensureDownloadUrls();
    if (!res) return;
    if (res.parquetFiles.length === 1 && res.parquetFiles[0]) {
      const first = res.parquetFiles[0];
      await handleDownloadParquet(first.downloadUrl, first.fileName, first.objectKey);
    } else if (res.parquetFiles.length > 1) {
      setTechOpen(true);
    }
  };

  const handleDownloadAuditJson = async () => {
    setDownloadingKey("__audit");
    setDownloadError(null);
    try {
      const res = await ensureDownloadUrls();
      if (res?.auditReportUrl) {
        await downloadArtifact(
          res.auditReportUrl,
          `${audit.datasetName}-audit-report.json`,
          audit.jobId,
          jobToken,
        );
      } else {
        const blob = new Blob([JSON.stringify(audit, null, 2)], {
          type: "application/json",
        });
        const href = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = href;
        a.download = `${audit.datasetName}-audit-report.json`;
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        window.setTimeout(() => URL.revokeObjectURL(href), 5000);
      }
    } catch (err) {
      setDownloadError(
        err instanceof Error ? err.message : "Audit JSON download failed",
      );
    } finally {
      setDownloadingKey(null);
    }
  };

  const gatesPassed = audit.qualityGates.filter((g) => g.passed).length;
  const allGatesPassed = gatesPassed === audit.qualityGates.length;
  const uncompressed = React.useMemo(
    () =>
      extractUncompressedSavings(
        events,
        audit.metrics.bytesOutputParquet,
        audit.metrics.bytesInput,
      ),
    [events, audit.metrics.bytesOutputParquet, audit.metrics.bytesInput],
  );

  const { applied: appliedRules, skipped: skippedRules } = React.useMemo(
    () => partitionAndSortAppliedRules(audit.appliedRules),
    [audit.appliedRules],
  );
  const {
    impactful: impactfulRules,
    zeroRow: zeroRowRules,
  } = React.useMemo(
    () => partitionAppliedRulesByImpact(audit.appliedRules),
    [audit.appliedRules],
  );
  const zipInnerFiles = React.useMemo(
    () => extractZipInnerFileCount(events),
    [events],
  );
  const plainBullets = React.useMemo(
    () => buildPlainEnglishBullets(audit, uncompressed),
    [audit, uncompressed],
  );
  const outlierCount = React.useMemo(
    () =>
      audit.appliedRules
        .filter((r) => r.applied && r.op === "flag_outliers_iqr")
        .reduce((acc, r) => acc + r.rowsAffected, 0),
    [audit.appliedRules],
  );
  const hasClippedOutliers = React.useMemo(
    () =>
      audit.appliedRules.some(
        (r) => r.applied && (r.op === "clip_outliers_iqr" || r.op === "filter_outlier_iqr"),
      ),
    [audit.appliedRules],
  );
  const retentionPct =
    audit.metrics.rowsInput > 0
      ? (audit.metrics.rowsOutput / audit.metrics.rowsInput) * 100
      : 100;
  const visibleRules = showSkippedRules
    ? [...appliedRules, ...skippedRules]
    : appliedRules;

  const lineageRows = [
    { label: "Input manifest", hash: audit.lineage.inputManifestSha256, note: null },
    { label: "Cleaning rules", hash: audit.lineage.recipeSha256, note: null },
    {
      label: "Output manifest",
      hash: audit.lineage.outputSha256,
      note: "Combined digest across all output files.",
    },
    { label: "Lineage chain", hash: audit.lineage.lineageChainSha256, note: null },
  ];

  return (
    <div className="space-y-6">
      {/* 1. Single Clean Primary Download Card (Above the Fold) */}
      <Card className="no-print overflow-hidden print-avoid-break">
        <div className="flex flex-col gap-5 p-6 sm:p-8 lg:flex-row lg:items-center lg:justify-between">
          <div className="space-y-1.5 min-w-0">
            <div className="flex flex-wrap items-center gap-2.5">
              <h2 className="text-xl font-light tracking-[-0.025em] text-ink">
                Your clean data is ready
              </h2>
              <Badge variant={allGatesPassed ? "success" : "warning"}>
                {allGatesPassed ? (
                  <CheckCircle2 className="h-3 w-3" aria-hidden="true" />
                ) : (
                  <XCircle className="h-3 w-3" aria-hidden="true" />
                )}
                {gatesPassed}/{audit.qualityGates.length} checks passed
              </Badge>
            </div>
            <p className="text-sm text-ink-muted">
              {audit.bundleFile
                ? `Complete ZIP (${formatBytes(audit.bundleFile.sizeBytes)}) includes cleaned CSV, fast Parquet, and your summary report.`
                : "Total output exceeds the 150 MB ZIP limit — download Parquet files directly."}
            </p>
          </div>

          <div className="no-print flex flex-wrap items-center gap-2 shrink-0">
            {audit.bundleFile !== null && (
              <RollButton
                variant="primary"
                size="default"
                onClick={handleDownloadBundle}
                disabled={loadingUrls || downloadingKey !== null}
                className="w-full sm:w-auto"
              >
                {downloadingKey === "__bundle"
                  ? "Downloading…"
                  : "Download Cleaned (.zip)"}
              </RollButton>
            )}
            {audit.csvFile !== null && (
              <Button
                variant={audit.bundleFile !== null ? "outline" : "default"}
                size="sm"
                onClick={handleDownloadCsv}
                disabled={loadingUrls || downloadingKey !== null}
              >
                <FileSpreadsheet className="h-3.5 w-3.5" aria-hidden="true" />
                {downloadingKey === "__csv" ? "Downloading…" : "CSV"}
              </Button>
            )}
            <Button
              variant={
                audit.bundleFile !== null || audit.csvFile !== null
                  ? "outline"
                  : "default"
              }
              size="sm"
              onClick={handleDownloadFirstOrFetch}
              disabled={loadingUrls || downloadingKey !== null}
            >
              <Download className="h-3.5 w-3.5" aria-hidden="true" />
              {loadingUrls ? "Preparing…" : "Parquet"}
            </Button>
            <Button
              variant="ghost"
              size="sm"
              onClick={handleDownloadAuditJson}
              disabled={downloadingKey !== null}
            >
              <FileJson className="h-3.5 w-3.5" aria-hidden="true" />
              JSON
            </Button>
            <Button variant="ghost" size="sm" onClick={() => window.print()}>
              <Printer className="h-3.5 w-3.5" aria-hidden="true" />
              PDF
            </Button>
          </div>
        </div>

        {downloadError && (
          <div
            role="alert"
            className="no-print border-t border-ink bg-ink px-6 py-2.5 text-xs text-canvas sm:px-8"
          >
            {downloadError}
          </div>
        )}
      </Card>

      {/* Interactive screen-only views (hidden when printing so PDF has zero duplicates) */}
      <div className="no-print space-y-6">
        <PlainEnglishReport
          audit={audit}
          uncompressed={uncompressed}
        />

      {/* 3. Collapsed Accordions for Heavy Secondary Audit Tables */}
      <div className="space-y-3">
        {/* Quality Checks */}
        <Card className="overflow-hidden print-avoid-break">
          <Collapsible open={gatesOpen} onOpenChange={setGatesOpen}>
            <CollapsibleTrigger className="flex min-h-14 w-full items-center justify-between gap-4 px-6 py-4 text-left transition-colors hover:bg-surface-muted sm:px-8">
              <div className="flex flex-wrap items-center gap-3 min-w-0">
                <ChevronDown
                  className={cn(
                    "h-4 w-4 shrink-0 text-ink-muted transition-transform",
                    !gatesOpen && "-rotate-90",
                  )}
                  aria-hidden="true"
                />
                <span className="text-sm font-medium text-ink">
                  Quality checks
                </span>
                <Badge variant={allGatesPassed ? "success" : "warning"}>
                  {gatesPassed}/{audit.qualityGates.length} passed
                </Badge>
              </div>
              <span className="hidden sm:inline text-xs text-ink-muted">
                Automated safety checks after cleaning
              </span>
            </CollapsibleTrigger>

            <CollapsibleContent className="border-t border-[var(--divider-soft)]">
              <div className="overflow-x-auto">
                <table className="w-full min-w-[580px] text-left text-sm">
                  <thead className="border-b border-[var(--divider-soft)] bg-surface-muted text-[11px] font-mono uppercase tracking-[0.06em] text-ink-muted">
                    <tr>
                      <th className="px-6 py-2.5 sm:px-8">Check</th>
                      <th className="px-3 py-2.5">Result</th>
                      <th className="px-3 py-2.5 text-right">After</th>
                      <th className="px-6 py-2.5 sm:px-8">Details</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--divider-soft)]">
                    {audit.qualityGates.map((gate) => (
                      <tr key={gate.gateName}>
                        <td className="px-6 py-3 sm:px-8 font-medium text-ink">
                          {humanizeGateName(gate.gateName)}
                        </td>
                        <td className="px-3 py-3">
                          {gate.passed ? (
                            <Badge variant="success">Passed</Badge>
                          ) : (
                            <Badge variant="danger">Check</Badge>
                          )}
                        </td>
                        <td className="px-3 py-3 text-right font-mono text-xs text-ink tabular-nums">
                          {gate.afterValue}
                        </td>
                        <td className="px-6 py-3 sm:px-8 text-xs text-ink-muted">
                          {cleanGateDetail(gate.detail)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </CollapsibleContent>
          </Collapsible>
        </Card>

        {/* Executed Rules Log (APPLIED first, SKIPPED hidden behind toggle) */}
        {audit.appliedRules.length > 0 && (
          <Card className="overflow-hidden print-avoid-break">
            <Collapsible open={rulesOpen} onOpenChange={setRulesOpen}>
              <div className="flex flex-wrap items-center justify-between gap-2 pr-6 sm:pr-8">
                <CollapsibleTrigger className="flex min-h-14 flex-1 items-center gap-3 px-6 py-4 text-left transition-colors hover:bg-surface-muted sm:px-8">
                  <ChevronDown
                    className={cn(
                      "h-4 w-4 shrink-0 text-ink-muted transition-transform",
                      !rulesOpen && "-rotate-90",
                    )}
                    aria-hidden="true"
                  />
                  <span className="text-sm font-medium text-ink">
                    Rules applied ({formatCount(appliedRules.length)})
                  </span>
                  {skippedRules.length > 0 && (
                    <span className="text-xs text-ink-muted">
                      · {formatCount(skippedRules.length)} skipped
                    </span>
                  )}
                </CollapsibleTrigger>

                {rulesOpen && skippedRules.length > 0 && (
                  <button
                    type="button"
                    onClick={() => setShowSkippedRules((v) => !v)}
                    className="no-print font-mono text-[11px] text-ink-muted underline underline-offset-4 hover:text-ink"
                  >
                    {showSkippedRules
                      ? `Hide skipped (${skippedRules.length})`
                      : `Show skipped (${skippedRules.length})`}
                  </button>
                )}
              </div>

              <CollapsibleContent className="border-t border-[var(--divider-soft)]">
                <div className="overflow-x-auto print-expand">
                  <table className="w-full min-w-[600px] text-left text-sm">
                    <thead className="border-b border-[var(--divider-soft)] bg-surface-muted text-[11px] font-mono uppercase tracking-[0.06em] text-ink-muted">
                      <tr>
                        <th className="px-6 py-2.5 sm:px-8">Action</th>
                        <th className="px-3 py-2.5">Column</th>
                        <th className="px-3 py-2.5">Status</th>
                        <th className="px-3 py-2.5 text-right">Rows</th>
                        <th className="px-6 py-2.5 sm:px-8">Note</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[var(--divider-soft)]">
                      {visibleRules.map((rule) => (
                        <tr key={rule.ruleId}>
                          <td className="px-6 py-2.5 sm:px-8 font-mono text-xs text-ink">
                            <span>{rule.op}</span>
                          </td>
                          <td className="px-3 py-2.5 font-mono text-xs text-ink-muted">
                            {rule.column ?? "—"}
                          </td>
                          <td className="px-3 py-2.5">
                            <Badge variant={rule.applied ? "success" : "neutral"}>
                              {rule.applied ? "Applied" : "Skipped"}
                            </Badge>
                          </td>
                          <td className="px-3 py-2.5 text-right tabular-nums text-xs text-ink">
                            {formatCount(rule.rowsAffected)}
                          </td>
                          <td className="px-6 py-2.5 sm:px-8 text-xs text-ink-muted">
                            {rule.skippedReason ?? rule.rationale}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </CollapsibleContent>
            </Collapsible>
          </Card>
        )}

        {/* Post-Cleaning Critic Review (metadata-only, zero raw rows) */}
        {audit.criticSummary && (
          <Card className="p-6 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="space-y-0.5">
                <h3 className="text-base font-medium text-ink">
                  Post-cleaning Critic audit
                </h3>
                <p className="text-xs text-ink-muted">
                  Metadata-only verification ({audit.criticSummary.provider}
                  {audit.criticSummary.model ? ` · ${audit.criticSummary.model}` : ""} ·{" "}
                  {audit.criticSummary.iterations} pass(es) · 0 raw rows sent).
                </p>
              </div>
              <Badge
                variant={
                  audit.criticSummary.status === "approved" ||
                  audit.criticSummary.status === "revised"
                    ? "success"
                    : "neutral"
                }
              >
                {audit.criticSummary.status.replace(/_/g, " ")}
              </Badge>
            </div>
            {audit.criticSummary.notes && (
              <p className="text-xs text-ink leading-relaxed">{audit.criticSummary.notes}</p>
            )}
            {audit.criticSummary.advisorStatus &&
              audit.criticSummary.advisorStatus !== "skipped_no_key" && (
                <div className="border-t border-[var(--divider-soft)] pt-2 space-y-1 text-xs text-ink-muted">
                  <p className="font-mono text-[10px] uppercase text-ink">
                    Pre-Execution Advisor · {audit.criticSummary.advisorStatus.replace(/_/g, " ")}
                  </p>
                  {audit.criticSummary.advisorNote && (
                    <p>{audit.criticSummary.advisorNote}</p>
                  )}
                  {(audit.criticSummary.advisorSuggestions ?? []).length > 0 && (
                    <ul className="list-disc pl-4 space-y-0.5">
                      {(audit.criticSummary.advisorSuggestions ?? []).map((sug, i) => (
                        <li key={`adv-sug-${i}`}>
                          <span className="font-mono text-ink">
                            [{sug.stageId}] {sug.action} {sug.op}
                            {sug.column ? ` on ${sug.column}` : ""}
                          </span>
                          {" — "}
                          {sug.rationale}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              )}
            {(audit.criticSummary.stageRewinds ?? []).length > 0 && (
              <div className="border-t border-[var(--divider-soft)] pt-2 space-y-1.5 text-xs">
                <p className="font-mono text-[10px] uppercase text-ink">
                  Stage-Targeted Rewind History
                </p>
                <ul className="space-y-1">
                  {(audit.criticSummary.stageRewinds ?? []).map((rw, i) => (
                    <li key={`cp-rw-${i}`} className="flex flex-wrap items-center gap-2 text-ink-muted">
                      <Badge variant="neutral" className="font-mono text-[10px]">
                        Iter {rw.iteration} · {rw.stageLabel}
                      </Badge>
                      <span className="text-ink">{rw.mistake}</span>
                      {rw.columns.length > 0 && (
                        <span className="font-mono text-[11px]">
                          ({rw.columns.slice(0, 5).join(", ")})
                        </span>
                      )}
                      <Badge
                        variant={rw.outcome === "applied_and_rerun" ? "success" : "warning"}
                        className="text-[10px]"
                      >
                        {rw.outcome.replace(/_/g, " ")}
                      </Badge>
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {(audit.criticSummary.appliedPatches.length > 0 ||
              audit.criticSummary.rejectedPatches.length > 0 ||
              audit.criticSummary.documentOnly.length > 0) && (
              <div className="grid gap-2 text-xs text-ink-muted sm:grid-cols-2">
                {audit.criticSummary.appliedPatches.length > 0 && (
                  <div>
                    <p className="font-mono text-[10px] uppercase text-ink mb-1">
                      Applied adjustments
                    </p>
                    <ul className="list-disc pl-4 space-y-0.5">
                      {audit.criticSummary.appliedPatches.map((p, i) => (
                        <li key={`cp-app-${i}`}>{p}</li>
                      ))}
                    </ul>
                  </div>
                )}
                {audit.criticSummary.rejectedPatches.length > 0 && (
                  <div>
                    <p className="font-mono text-[10px] uppercase text-ink mb-1">
                      Blocked by policy
                    </p>
                    <ul className="list-disc pl-4 space-y-0.5">
                      {audit.criticSummary.rejectedPatches.map((p, i) => (
                        <li key={`cp-rej-${i}`}>{p}</li>
                      ))}
                    </ul>
                  </div>
                )}
                {audit.criticSummary.documentOnly.length > 0 && (
                  <div className="sm:col-span-2">
                    <p className="font-mono text-[10px] uppercase text-ink mb-1">
                      Left untouched / documented
                    </p>
                    <ul className="list-disc pl-4 space-y-0.5">
                      {audit.criticSummary.documentOnly.map((d, i) => (
                        <li key={`cp-doc-${i}`}>{d}</li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            )}
          </Card>
        )}

        {/* Technical Verification, SHA-256 Checksums & Multi-Shard Links */}
        <Card className="overflow-hidden print-avoid-break">
          <Collapsible open={techOpen} onOpenChange={setTechOpen}>
            <CollapsibleTrigger className="flex min-h-14 w-full items-center justify-between gap-4 px-6 py-4 text-left transition-colors hover:bg-surface-muted sm:px-8">
              <div className="flex items-center gap-3 min-w-0">
                <ChevronDown
                  className={cn(
                    "h-4 w-4 shrink-0 text-ink-muted transition-transform",
                    !techOpen && "-rotate-90",
                  )}
                  aria-hidden="true"
                />
                <span className="text-sm font-medium text-ink">
                  Technical details &amp; SHA-256 checksums
                </span>
              </div>
              <span className="hidden sm:inline font-mono text-[11px] text-ink-muted">
                DuckDB {audit.execution.duckdbVersion} ·{" "}
                {formatDuration(audit.execution.durationMs)}
              </span>
            </CollapsibleTrigger>

            <CollapsibleContent className="border-t border-[var(--divider-soft)]">
              <dl className="divide-y divide-[var(--divider-soft)]">
                {lineageRows.map((row) => (
                  <div
                    key={row.label}
                    className="flex flex-wrap items-center justify-between gap-3 px-6 py-3 sm:px-8"
                  >
                    <dt className="text-xs text-ink-muted flex items-center gap-1.5">
                      {row.label}
                      {row.note && (
                        <Tooltip content={row.note}>
                          <span className="inline-flex h-4 w-4 items-center justify-center border border-border text-[10px] text-ink-muted">
                            ?
                          </span>
                        </Tooltip>
                      )}
                    </dt>
                    <dd className="flex flex-wrap items-center gap-2.5 min-w-0">
                      <code className="font-mono text-[11px] text-ink break-all">
                        {row.hash}
                      </code>
                      <CopyHashButton label={row.label} value={row.hash} />
                    </dd>
                  </div>
                ))}
              </dl>

              <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--divider-soft)] bg-surface-muted px-6 py-3 text-xs text-ink-muted sm:px-8">
                <span>
                  Engine {audit.execution.engineVersion} · Limit{" "}
                  <span className="font-mono">{audit.execution.memoryLimit}</span>{" "}
                  · Spill {audit.execution.outOfCoreSpillUsed ? "used" : "in-memory"}
                </span>
                <span>
                  Storage: S3 {audit.storagePolicy.storageClass} · Auto-delete{" "}
                  {audit.storagePolicy.autoDeleteHours}h max
                </span>
              </div>

              {downloads && downloads.parquetFiles.length > 1 && (
                <div className="border-t border-[var(--divider-soft)] px-6 py-4 sm:px-8 space-y-2">
                  <p className="text-xs font-medium text-ink">
                    Individual Parquet shards ({downloads.parquetFiles.length})
                  </p>
                  <ul className="divide-y divide-[var(--divider-soft)]">
                    {downloads.parquetFiles.map((file) => (
                      <li
                        key={file.objectKey}
                        className="flex flex-wrap items-center justify-between gap-2 py-2"
                      >
                        <div className="min-w-0">
                          <span className="block truncate font-mono text-xs text-ink max-w-full sm:max-w-[360px]">
                            {file.fileName}
                          </span>
                          <span className="text-[11px] text-ink-muted tabular-nums">
                            {formatCount(file.rowCount)} rows ·{" "}
                            {formatBytes(file.sizeBytes)} ·{" "}
                            {truncateHash(file.sha256, 8, 6)}
                          </span>
                        </div>
                        <Button
                          variant="outline"
                          size="sm"
                          onClick={() =>
                            handleDownloadParquet(
                              file.downloadUrl,
                              file.fileName,
                              file.objectKey,
                            )
                          }
                          disabled={downloadingKey === file.objectKey}
                        >
                          <Download className="h-3.5 w-3.5" aria-hidden="true" />
                          Download
                        </Button>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </CollapsibleContent>
          </Collapsible>
        </Card>

        {/* Editable Analyst Notes (included in Print / PDF export) */}
        <Card className="p-4 space-y-2">
          <div className="flex items-center justify-between gap-2">
            <label htmlFor="analyst-notes-input" className="text-sm font-medium text-ink">
              Analyst notes (optional)
            </label>
            <span className="text-[11px] text-ink-muted">Included in Print / PDF export</span>
          </div>
          <textarea
            id="analyst-notes-input"
            rows={3}
            value={analystNotes}
            onChange={(e) => setAnalystNotes(e.target.value)}
            placeholder="Add context, observations, or sign-off notes for your PDF report..."
            className="w-full rounded-none border border-border-strong bg-surface-solid px-3 py-2 text-xs text-ink placeholder:text-ink-muted/60 focus:border-accent focus:outline-none"
          />
        </Card>
      </div>
      </div>

      {/* Print / PDF Complete Linear 4-Page Report (shown ONLY in @media print, zero duplicates) */}
      <div className="print-only space-y-5 text-ink">
        {/* Page 1: Executive Summary & Plain-English Highlights */}
        <div className="print-avoid-break space-y-4">
          <div className="border-b border-border pb-3">
            <h2 className="text-lg font-medium">{audit.datasetName} - Cleaning Summary Report</h2>
            <p className="text-[10px] font-mono text-ink-muted">
              Job ID: {audit.jobId} | Generated: {new Date(audit.generatedAt).toLocaleString()} | Input:{" "}
              {zipInnerFiles && audit.metrics.filesInput === 1
                ? `1 archive (${zipInnerFiles} data files)`
                : `${formatCount(audit.metrics.filesInput)} file(s)`}
            </p>
          </div>

          {analystNotes.trim().length > 0 && (
            <div className="border border-border p-3 text-[11px]">
              <p className="font-mono text-[9px] uppercase text-ink-muted mb-1">Analyst Notes</p>
              <p className="whitespace-pre-wrap text-ink">{analystNotes.trim()}</p>
            </div>
          )}

          <div className="grid grid-cols-4 gap-3 border border-border p-3 text-[11px]">
            <div>
              <p className="font-mono text-[9px] uppercase text-ink-muted">Quality Score</p>
              <p className="font-medium text-sm">
                {audit.metrics.qualityScoreBefore.toFixed(1)} -&gt; {audit.metrics.qualityScoreAfter.toFixed(1)} (
                {audit.metrics.qualityDelta >= 0 ? "+" : ""}
                {audit.metrics.qualityDelta.toFixed(1)} pts)
              </p>
            </div>
            <div>
              <p className="font-mono text-[9px] uppercase text-ink-muted">Rows Kept</p>
              <p className="font-medium text-sm">
                {retentionPct.toFixed(1)}% ({formatCount(audit.metrics.rowsOutput)} /{" "}
                {formatCount(audit.metrics.rowsInput)})
              </p>
              <p className="text-[10px] text-ink-muted">
                {formatCount(audit.metrics.rowsDeduplicated)} exact duplicates removed
              </p>
            </div>
            <div>
              <p className="font-mono text-[9px] uppercase text-ink-muted">Space Saved</p>
              <p className="font-medium text-sm">
                {uncompressed
                  ? `~${uncompressed.ratioVsRaw.toFixed(1)}x smaller (vs. raw)`
                  : `${audit.metrics.compressionRatio.toFixed(2)}x smaller`}
              </p>
              <p className="text-[10px] text-ink-muted">
                {formatBytes(audit.metrics.bytesOutputParquet)} Parquet ({audit.metrics.compressionRatio.toFixed(2)}x vs. upload)
              </p>
            </div>
            <div>
              <p className="font-mono text-[9px] uppercase text-ink-muted">Private Fields &amp; Outliers</p>
              <p className="font-medium text-sm">
                {formatCount(audit.metrics.piiValuesMasked)} PII masked
              </p>
              <p className="text-[10px] text-ink-muted">
                {formatCount(outlierCount)} outliers {hasClippedOutliers ? "clipped" : "flagged only (not clipped)"}
              </p>
            </div>
          </div>

          <div className="space-y-1.5">
            <h3 className="text-xs font-medium uppercase tracking-wider">What Happened to Your Data</h3>
            <ul className="border border-border divide-y divide-border text-[11px]">
              {plainBullets.map((b) => (
                <li key={`pr-b-${b.id}`} className="px-3 py-2">
                  <span className="font-mono uppercase text-[10px] mr-2">[{b.category}]</span>
                  <span>{b.text.replace(/→/g, "->").replace(/×/g, "x")}</span>
                </li>
              ))}
            </ul>
          </div>

          {audit.criticSummary && (
            <div className="border border-border p-3 text-[11px] space-y-1">
              <p className="font-mono text-[9px] uppercase text-ink-muted">
                AI Verification &amp; Self-Correction ({audit.criticSummary.provider}
                {audit.criticSummary.model ? ` / ${audit.criticSummary.model}` : ""} |{" "}
                {audit.criticSummary.status.replace(/_/g, " ")} | {audit.criticSummary.iterations} pass(es) | 0 raw rows sent)
              </p>
              {audit.criticSummary.advisorStatus &&
                audit.criticSummary.advisorStatus !== "skipped_no_key" && (
                  <p>
                    Pre-Execution Advisor ({audit.criticSummary.advisorStatus.replace(/_/g, " ")}):{" "}
                    {(audit.criticSummary.advisorNote ?? "Completed").replace(/→/g, "->")}
                  </p>
                )}
              {audit.criticSummary.notes && (
                <p>{audit.criticSummary.notes.replace(/→/g, "->").replace(/×/g, "x")}</p>
              )}
              {(audit.criticSummary.stageRewinds ?? []).length > 0 && (
                <p>
                  Stage Rewinds:{" "}
                  {(audit.criticSummary.stageRewinds ?? [])
                    .map(
                      (rw) =>
                        `[${rw.stageLabel}] ${rw.mistake.replace(/→/g, "->")} (${rw.outcome.replace(/_/g, " ")})`,
                    )
                    .join("; ")}
                </p>
              )}
              {audit.criticSummary.appliedPatches.length > 0 && (
                <p>Applied: {audit.criticSummary.appliedPatches.join("; ")}</p>
              )}
              {audit.criticSummary.rejectedPatches.length > 0 && (
                <p>Blocked by policy: {audit.criticSummary.rejectedPatches.join("; ")}</p>
              )}
              {audit.criticSummary.documentOnly.length > 0 && (
                <p>Documented (untouched): {audit.criticSummary.documentOnly.join("; ")}</p>
              )}
            </div>
          )}
        </div>

        {/* Page 2: Quality Checks + Column Check */}
        <div className="print-page-break space-y-5">
          <div className="space-y-2">
            <h3 className="text-xs font-medium uppercase tracking-wider">
              Quality Checks ({gatesPassed}/{audit.qualityGates.length} passed)
            </h3>
            <table className="w-full text-left text-[10px] border border-border">
              <thead className="border-b border-border bg-surface-muted font-mono">
                <tr>
                  <th className="px-2.5 py-1.5">Check</th>
                  <th className="px-2 py-1.5 print-nowrap">Result</th>
                  <th className="px-2 py-1.5 text-right print-nowrap">After</th>
                  <th className="px-2.5 py-1.5">Details</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {audit.qualityGates.map((g) => (
                  <tr key={`pr-g-${g.gateName}`}>
                    <td className="px-2.5 py-1.5 font-medium">{humanizeGateName(g.gateName)}</td>
                    <td className="px-2 py-1.5 font-mono print-nowrap">{g.passed ? "PASS" : "FAIL"}</td>
                    <td className="px-2 py-1.5 text-right font-mono">{g.afterValue}</td>
                    <td className="px-2.5 py-1.5 text-ink-muted">{cleanGateDetail(g.detail)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {audit.columnDiffs && audit.columnDiffs.length > 0 && (
            <div className="space-y-2">
              <h3 className="text-xs font-medium uppercase tracking-wider">
                Column Check ({formatCount(audit.columnDiffs.length)} columns)
              </h3>
              <table className="w-full text-left text-[10px] border border-border">
                <thead className="border-b border-border bg-surface-muted font-mono">
                  <tr>
                    <th className="px-2.5 py-1.5">Column</th>
                    <th className="px-2 py-1.5">Type</th>
                    <th className="px-2 py-1.5 text-right print-nowrap">Empty (Before -&gt; After)</th>
                    <th className="px-2 py-1.5 text-right print-nowrap">Errors Cleaned</th>
                    <th className="px-2.5 py-1.5">Operations</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border">
                  {audit.columnDiffs.map((d) => (
                    <tr key={`pr-c-${d.column}`}>
                      <td className="px-2.5 py-1.5 font-mono">{d.column}</td>
                      <td className="px-2 py-1.5 font-mono">
                        {d.typeBefore === d.typeAfter ? d.typeAfter : `${d.typeBefore} -> ${d.typeAfter}`}
                      </td>
                      <td className="px-2 py-1.5 text-right font-mono print-nowrap">
                        {formatCount(d.nullsBefore)} -&gt; {formatCount(d.nullsAfter)}
                      </td>
                      <td className="px-2 py-1.5 text-right font-mono print-nowrap">
                        {d.disguisedNullsBefore > 0
                          ? `${formatCount(d.disguisedNullsBefore)} -> ${formatCount(d.disguisedNullsAfter)}`
                          : "0"}
                      </td>
                      <td className="px-2.5 py-1.5 font-mono text-ink-muted">
                        {d.operations.length > 0 ? d.operations.join(", ") : "-"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>

        {/* Page 3: Cleaning Rules Applied (only >0 rows in table; 0-row & skipped summarized cleanly) */}
        <div className="print-page-break space-y-4">
          <div className="space-y-2">
            <h3 className="text-xs font-medium uppercase tracking-wider">
              Cleaning Rules Applied ({formatCount(impactfulRules.length)} active)
            </h3>
            {impactfulRules.length > 0 ? (
              <table className="w-full text-left text-[10px] border border-border">
                <thead className="border-b border-border bg-surface-muted font-mono">
                  <tr>
                    <th className="px-2.5 py-1.5">Action</th>
                    <th className="px-2 py-1.5">Column</th>
                    <th className="px-2 py-1.5 text-right print-nowrap">Rows</th>
                    <th className="px-2.5 py-1.5">Summary</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border">
                  {impactfulRules.map((r) => (
                    <tr key={`pr-r-${r.ruleId}`}>
                      <td className="px-2.5 py-1.5 font-mono print-nowrap">{r.op}</td>
                      <td className="px-2 py-1.5 font-mono">{r.column ?? "All"}</td>
                      <td className="px-2 py-1.5 text-right font-mono print-nowrap">{formatCount(r.rowsAffected)}</td>
                      <td className="px-2.5 py-1.5 text-ink-muted">
                        {r.rationale.replace(/→/g, "->").replace(/≥/g, ">=").replace(/×/g, "x")}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <p className="text-[11px] text-ink-muted">No row-modifying rules were needed.</p>
            )}
            <p className="text-[10px] text-ink-muted">
              Additional checks: {formatCount(zeroRowRules.length)} validation/lookup check(s) ran with 0 rows needing changes;{" "}
              {formatCount(skippedRules.length)} optional/disabled rule(s) skipped.
            </p>
          </div>

          {/* Page 4 / Bottom: Activity Timeline + Technical Details & SHA-256 Manifest */}
          {events.length > 0 && (
            <div className="print-avoid-break space-y-1.5 pt-2">
              <h3 className="text-xs font-medium uppercase tracking-wider">
                Activity Timeline Highlights ({formatCount(events.length)} events)
              </h3>
              <ul className="border border-border divide-y divide-border text-[10px]">
                {events
                  .filter(
                    (ev, idx, arr) =>
                      idx === 0 ||
                      idx === arr.length - 1 ||
                      ev.stage !== arr[idx - 1]?.stage ||
                      ev.level !== "info",
                  )
                  .slice(0, 14)
                  .map((ev) => (
                    <li key={`pr-ev-${ev.id}`} className="flex gap-2 px-3 py-1">
                      <span className="font-mono uppercase shrink-0">[{ev.stage}]</span>
                      <span>{ev.message.replace(/→/g, "->").replace(/×/g, "x")}</span>
                    </li>
                  ))}
              </ul>
            </div>
          )}

          <div className="print-avoid-break space-y-1.5 pt-2">
            <h3 className="text-xs font-medium uppercase tracking-wider">
              Technical Details &amp; SHA-256 Verification Manifest
            </h3>
            <div className="border border-border px-3 py-2 text-[10px] font-mono space-y-1">
              <p>
                Engine: {audit.execution.engineVersion} | DuckDB {audit.execution.duckdbVersion} | Memory Limit:{" "}
                {audit.execution.memoryLimit} | Duration: {formatDuration(audit.execution.durationMs)} | Raw rows sent to LLM:{" "}
                {audit.execution.rawRowsSentToLlm}
              </p>
              <p>
                Storage: S3 {audit.storagePolicy.storageClass} | Auto-delete: 12h active purge ({audit.storagePolicy.autoDeleteHours}h failsafe)
              </p>
              {audit.bundleFile && (
                <p>
                  Output ZIP: {audit.bundleFile.fileName} ({formatBytes(audit.bundleFile.sizeBytes)}) | Files:{" "}
                  {audit.bundleFile.includedFiles.join(", ")}
                </p>
              )}
              {lineageRows.map((row) => (
                <p key={`pr-h-${row.label}`}>
                  {row.label}: {row.hash}
                </p>
              ))}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
