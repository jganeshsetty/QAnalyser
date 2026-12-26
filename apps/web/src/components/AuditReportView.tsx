import * as React from "react";
import type {
  ComplianceAuditReport,
  DownloadUrlsResponse,
} from "@qanalysis/contracts";
import {
  ArrowRight,
  Check,
  CheckCircle2,
  Copy,
  Download,
  FileJson,
  FileSpreadsheet,
  FolderArchive,
  Printer,
  ShieldCheck,
  XCircle,
} from "lucide-react";
import { downloadArtifact, getDownloadUrls } from "../lib/api";
import {
  formatBytes,
  formatCount,
  formatDuration,
  formatRatio,
  formatRelativeTime,
  formatScore,
  truncateHash,
} from "../lib/format";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Card } from "./ui/card";

export interface AuditReportViewProps {
  audit: ComplianceAuditReport;
  jobToken: string;
}

function CopyHashButton({
  label,
  value,
}: {
  label: string;
  value: string;
}) {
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
      className="no-print inline-flex min-h-9 sm:min-h-7 items-center gap-1 rounded-md border border-border bg-surface-solid px-2 text-xs text-ink-muted transition-colors hover:border-border-strong hover:text-ink"
    >
      {copied ? (
        <>
          <Check className="h-3 w-3 text-success-text" aria-hidden="true" />
          <span className="text-success-text">Copied</span>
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

export function AuditReportView({ audit, jobToken }: AuditReportViewProps) {
  const [downloads, setDownloads] = React.useState<DownloadUrlsResponse | null>(
    null,
  );
  const [loadingUrls, setLoadingUrls] = React.useState(false);
  const [downloadError, setDownloadError] = React.useState<string | null>(null);
  const [downloadingKey, setDownloadingKey] = React.useState<string | null>(null);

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
  }, [downloads, audit.jobId, jobToken]);

  const handleDownloadParquet = async (
    url: string,
    fileName: string,
    key: string,
  ) => {
    setDownloadingKey(key);
    setDownloadError(null);
    try {
      await downloadArtifact(url, fileName, audit.jobId, jobToken);
    } catch (err) {
      setDownloadError(
        err instanceof Error ? err.message : "Parquet download failed",
      );
    } finally {
      setDownloadingKey(null);
    }
  };

  const handleDownloadBundle = async () => {
    const res = await ensureDownloadUrls();
    if (!res) return;
    if (!res.bundleDownloadUrl) {
      setDownloadError("ZIP bundle is unavailable for this dataset (skipped above the 150 MB limit).");
      return;
    }
    await handleDownloadParquet(
      res.bundleDownloadUrl,
      res.bundleFileName ?? `${audit.datasetName}-cleaned.zip`,
      "__bundle",
    );
  };

  const handleDownloadCsv = async () => {
    const res = await ensureDownloadUrls();
    if (!res) return;
    if (!res.csvDownloadUrl) {
      setDownloadError("Standalone CSV export is unavailable for this dataset (over the row/size limit).");
      return;
    }
    await handleDownloadParquet(
      res.csvDownloadUrl,
      res.csvFileName ?? `${audit.datasetName}-cleaned.csv`,
      "__csv",
    );
  };

  const handleDownloadFirstOrFetch = async () => {
    const res = await ensureDownloadUrls();
    if (!res) return;
    const first = res.parquetFiles[0];
    if (res.parquetFiles.length === 1 && first) {
      await handleDownloadParquet(
        first.downloadUrl,
        first.fileName,
        first.objectKey,
      );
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
        // Fallback: serialize already-loaded validated report directly.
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

  const deltaPositive = audit.metrics.qualityDelta >= 0;
  const retentionRate =
    audit.metrics.rowsInput > 0
      ? (audit.metrics.rowsOutput / audit.metrics.rowsInput) * 100
      : 100;
  const gatesPassed = audit.qualityGates.filter((g) => g.passed).length;

  const lineageRows = [
    { label: "Input manifest", hash: audit.lineage.inputManifestSha256 },
    { label: "Cleaning recipe", hash: audit.lineage.recipeSha256 },
    { label: "Output Parquet", hash: audit.lineage.outputSha256 },
    { label: "Lineage chain", hash: audit.lineage.lineageChainSha256 },
  ];

  return (
    <div className="space-y-5">
      {/* Executive Summary & Actions */}
      <Card className="overflow-hidden print-avoid-break">
        <div className="flex flex-wrap items-start justify-between gap-4 border-b border-border p-5 sm:p-6">
          <div className="space-y-1.5 max-w-2xl">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="text-xl font-semibold tracking-tight text-ink">
                Verification &amp; Compliance Report
              </h2>
              <Badge variant="success">
                <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
                {gatesPassed}/{audit.qualityGates.length} gates passed
              </Badge>
            </div>
            <p className="text-sm text-ink-muted leading-relaxed">
              {audit.complianceSummary}
            </p>
            <p className="text-xs text-ink-muted tabular-nums">
              Generated {formatRelativeTime(audit.generatedAt)} · Expires{" "}
              {formatRelativeTime(audit.expiresAt)} · Engine{" "}
              <span className="font-mono">{audit.execution.engineVersion}</span>{" "}
              (DuckDB <span className="font-mono">{audit.execution.duckdbVersion}</span>)
              · {formatDuration(audit.execution.durationMs)}
            </p>
          </div>

          <div className="no-print flex flex-wrap items-center gap-2">
            {audit.bundleFile !== null && (
              <Button
                onClick={handleDownloadBundle}
                disabled={loadingUrls || downloadingKey !== null}
                className="min-h-11 sm:min-h-9"
              >
                <FolderArchive className="h-4 w-4" aria-hidden="true" />
                {downloadingKey === "__bundle"
                  ? "Downloading…"
                  : "Download Cleaned Folder (.zip)"}
              </Button>
            )}
            {audit.csvFile !== null && (
              <Button
                variant={audit.bundleFile !== null ? "secondary" : "default"}
                onClick={handleDownloadCsv}
                disabled={loadingUrls || downloadingKey !== null}
                className="min-h-11 sm:min-h-9"
              >
                <FileSpreadsheet className="h-4 w-4" aria-hidden="true" />
                {downloadingKey === "__csv" ? "Downloading…" : "Download Cleaned CSV"}
              </Button>
            )}
            <Button
              variant={
                audit.bundleFile !== null || audit.csvFile !== null
                  ? "secondary"
                  : "default"
              }
              onClick={handleDownloadFirstOrFetch}
              disabled={loadingUrls || downloadingKey !== null}
              className="min-h-11 sm:min-h-9"
            >
              <Download className="h-4 w-4" aria-hidden="true" />
              {loadingUrls
                ? "Signing links…"
                : "Download Purified Parquet"}
            </Button>
            <Button
              variant="secondary"
              onClick={handleDownloadAuditJson}
              disabled={downloadingKey !== null}
              className="min-h-11 sm:min-h-9"
            >
              <FileJson className="h-4 w-4" aria-hidden="true" />
              Audit JSON
            </Button>
            <Button
              variant="outline"
              onClick={() => window.print()}
              className="min-h-11 sm:min-h-9"
            >
              <Printer className="h-4 w-4" aria-hidden="true" />
              Print / Export PDF
            </Button>
          </div>
        </div>

        {/* Bundle contents summary */}
        {audit.bundleFile ? (
          <div className="no-print flex flex-wrap items-center justify-between gap-2 border-b border-border bg-surface-muted/35 px-5 py-2.5 text-xs text-ink-muted sm:px-6">
            <span>
              Bundle <span className="font-mono text-ink">{audit.bundleFile.fileName}</span>{" "}
              ({formatBytes(audit.bundleFile.sizeBytes)}):{" "}
              <span className="font-mono">
                {audit.bundleFile.includedFiles.join(", ")}
              </span>
            </span>
            <span className="tabular-nums font-mono">
              SHA-256 {truncateHash(audit.bundleFile.sha256, 8, 6)}
            </span>
          </div>
        ) : audit.bundleFile === null ? (
          <div className="no-print border-b border-border bg-surface-muted/35 px-5 py-2.5 text-xs text-ink-muted sm:px-6">
            ZIP folder bundle was skipped because total output exceeded the 150 MB single-archive limit. Download the Parquet outputs directly below.
          </div>
        ) : null}

        {downloadError && (
          <div
            role="alert"
            className="no-print border-b border-danger/20 bg-danger-soft px-5 py-2.5 text-xs text-danger-text sm:px-6"
          >
            {downloadError}
          </div>
        )}

        {/* Multi-file download list after links are fetched */}
        {downloads && downloads.parquetFiles.length > 0 && (
          <div className="no-print border-b border-border bg-accent-soft/40 px-5 py-3 sm:px-6">
            <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
              <span className="text-xs font-medium text-accent-text">
                Signed Parquet outputs (expire in{" "}
                {Math.round(downloads.expiresInSeconds / 60)} min)
              </span>
            </div>
            <ul className="divide-y divide-border/60">
              {downloads.parquetFiles.map((file) => (
                <li
                  key={file.objectKey}
                  className="flex flex-wrap items-center justify-between gap-2 py-2"
                >
                  <div className="min-w-0">
                    <span className="block truncate font-mono text-xs text-ink max-w-[360px]">
                      {file.fileName}
                    </span>
                    <span className="text-[11px] text-ink-muted tabular-nums">
                      {formatCount(file.rowCount)} rows ·{" "}
                      {formatBytes(file.sizeBytes)} · SHA-256{" "}
                      <span className="font-mono">
                        {truncateHash(file.sha256, 8, 6)}
                      </span>
                    </span>
                  </div>
                  <Button
                    variant="secondary"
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

        {/* Core Before -> After Metrics */}
        <div className="grid grid-cols-2 divide-x divide-y divide-border/70 sm:grid-cols-4 sm:divide-y-0">
          <div className="p-5 sm:p-6">
            <p className="text-xs text-ink-muted">Quality score</p>
            <div className="mt-1.5 flex items-baseline gap-1.5 tabular-nums">
              <span className="text-lg font-medium text-ink-muted">
                {formatScore(audit.metrics.qualityScoreBefore)}
              </span>
              <ArrowRight
                className="h-3.5 w-3.5 text-ink-muted shrink-0 self-center"
                aria-hidden="true"
              />
              <span className="text-2xl font-semibold text-success-text">
                {formatScore(audit.metrics.qualityScoreAfter)}
              </span>
            </div>
            <p className="mt-0.5 text-xs tabular-nums text-success-text">
              {deltaPositive ? "+" : ""}
              {audit.metrics.qualityDelta.toFixed(1)} pts
            </p>
          </div>

          <div className="p-5 sm:p-6">
            <p className="text-xs text-ink-muted">Row retention</p>
            <p className="mt-1.5 text-2xl font-semibold text-ink tabular-nums">
              {retentionRate.toFixed(1)}%
            </p>
            <p className="mt-0.5 text-xs text-ink-muted tabular-nums">
              {formatCount(audit.metrics.rowsOutput)} /{" "}
              {formatCount(audit.metrics.rowsInput)} ({formatCount(audit.metrics.rowsDeduplicated)}{" "}
              deduped)
            </p>
          </div>

          <div className="p-5 sm:p-6">
            <p className="text-xs text-ink-muted">Zstd Parquet savings</p>
            <p className="mt-1.5 text-2xl font-semibold text-ink tabular-nums">
              {formatRatio(audit.metrics.compressionRatio)}
            </p>
            <p className="mt-0.5 text-xs text-ink-muted tabular-nums">
              {formatBytes(audit.metrics.bytesInput)} →{" "}
              {formatBytes(audit.metrics.bytesOutputParquet)}
            </p>
          </div>

          <div className="p-5 sm:p-6">
            <p className="text-xs text-ink-muted">PII protected</p>
            <p className="mt-1.5 text-2xl font-semibold text-ink tabular-nums">
              {formatCount(audit.metrics.piiValuesMasked)}
            </p>
            <p className="mt-0.5 text-xs text-ink-muted tabular-nums">
              {formatCount(audit.metrics.piiFieldsDetected)} fields · 0 raw rows
              to LLM
            </p>
          </div>
        </div>

        {/* Storage & Privacy Guarantee Footer Strip */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border bg-surface-muted/40 px-5 py-3 text-xs text-ink-muted sm:px-6">
          <div className="inline-flex items-center gap-1.5 text-ink">
            <ShieldCheck className="h-3.5 w-3.5 text-accent-text" aria-hidden="true" />
            <span>
              Amazon S3 {audit.storagePolicy.storageClass} · 12h active purge (
              {audit.storagePolicy.autoDeleteHours}h S3 fallback) · $
              {audit.storagePolicy.egressCostUsd} egress
            </span>
          </div>
          <span className="tabular-nums">
            Out-of-core spill:{" "}
            {audit.execution.outOfCoreSpillUsed ? "used" : "in-memory"} · Limit{" "}
            <span className="font-mono">{audit.execution.memoryLimit}</span>
          </span>
        </div>
      </Card>

      {/* Post-Cleaning Quality Gates */}
      <Card className="overflow-hidden print-avoid-break">
        <div className="border-b border-border px-5 py-4 sm:px-6">
          <h3 className="text-md font-semibold text-ink">
            Post-cleaning quality gates
          </h3>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[600px] text-left text-sm">
            <thead className="border-b border-border bg-surface-muted/40 text-xs font-medium text-ink-muted">
              <tr>
                <th className="px-5 py-2.5 sm:px-6">Gate</th>
                <th className="px-3 py-2.5">Status</th>
                <th className="px-3 py-2.5 text-right">Before</th>
                <th className="px-3 py-2.5 text-right">After</th>
                <th className="px-5 py-2.5 sm:px-6">Verification detail</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border/70">
              {audit.qualityGates.map((gate) => (
                <tr key={gate.gateName}>
                  <td className="px-5 py-3 sm:px-6 font-medium text-ink">
                    {gate.gateName}
                  </td>
                  <td className="px-3 py-3">
                    {gate.passed ? (
                      <Badge variant="success">
                        <CheckCircle2 className="h-3 w-3" aria-hidden="true" />
                        Passed
                      </Badge>
                    ) : (
                      <Badge variant="danger">
                        <XCircle className="h-3 w-3" aria-hidden="true" />
                        Failed
                      </Badge>
                    )}
                  </td>
                  <td className="px-3 py-3 text-right font-mono text-xs text-ink-muted tabular-nums">
                    {gate.beforeValue}
                  </td>
                  <td className="px-3 py-3 text-right font-mono text-xs text-ink tabular-nums">
                    {gate.afterValue}
                  </td>
                  <td className="px-5 py-3 sm:px-6 text-xs text-ink-muted">
                    {gate.detail}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>

      {/* Before vs After Column Diff */}
      {audit.columnDiffs && audit.columnDiffs.length > 0 && (
        <Card className="overflow-hidden print-avoid-break">
          <div className="border-b border-border px-5 py-4 sm:px-6">
            <h3 className="text-md font-semibold text-ink">
              Before vs. after column diff ({formatCount(audit.columnDiffs.length)})
            </h3>
            <p className="text-xs text-ink-muted">
              Per-column type conversions, null resolution, disguised null removal, and outlier changes.
            </p>
          </div>
          <div className="overflow-x-auto print-expand">
            <table className="w-full min-w-[700px] text-left text-sm">
              <thead className="border-b border-border bg-surface-muted/40 text-xs font-medium text-ink-muted">
                <tr>
                  <th className="px-5 py-2.5 sm:px-6">Column</th>
                  <th className="px-3 py-2.5">Type</th>
                  <th className="px-3 py-2.5 text-right">Nulls</th>
                  <th className="px-3 py-2.5 text-right">Disguised</th>
                  <th className="px-3 py-2.5 text-right">Outliers</th>
                  <th className="px-5 py-2.5 sm:px-6">Operations</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border/70">
                {audit.columnDiffs.map((diff) => (
                  <tr key={diff.column}>
                    <td className="px-5 py-2.5 sm:px-6 font-mono text-xs font-medium text-ink">
                      {diff.column}
                    </td>
                    <td className="px-3 py-2.5 font-mono text-xs text-ink-muted whitespace-nowrap">
                      {diff.typeBefore === diff.typeAfter ? (
                        diff.typeAfter
                      ) : (
                        <>
                          {diff.typeBefore}{" "}
                          <span className="text-accent-text">→ {diff.typeAfter}</span>
                        </>
                      )}
                    </td>
                    <td className="px-3 py-2.5 text-right font-mono text-xs tabular-nums whitespace-nowrap">
                      <span className="text-ink-muted">{formatCount(diff.nullsBefore)}</span>{" "}
                      →{" "}
                      <span className={diff.nullsAfter < diff.nullsBefore ? "text-success-text font-medium" : "text-ink"}>
                        {formatCount(diff.nullsAfter)}
                      </span>
                    </td>
                    <td className="px-3 py-2.5 text-right font-mono text-xs tabular-nums whitespace-nowrap">
                      <span className="text-ink-muted">{formatCount(diff.disguisedNullsBefore)}</span>{" "}
                      →{" "}
                      <span className={diff.disguisedNullsAfter < diff.disguisedNullsBefore ? "text-success-text font-medium" : "text-ink"}>
                        {formatCount(diff.disguisedNullsAfter)}
                      </span>
                    </td>
                    <td className="px-3 py-2.5 text-right font-mono text-xs tabular-nums whitespace-nowrap">
                      <span className="text-ink-muted">{formatCount(diff.outliersBefore)}</span>{" "}
                      →{" "}
                      <span className={diff.outliersAfter < diff.outliersBefore ? "text-success-text font-medium" : "text-ink"}>
                        {formatCount(diff.outliersAfter)}
                      </span>
                    </td>
                    <td className="px-5 py-2.5 sm:px-6">
                      <div className="flex flex-wrap gap-1">
                        {diff.operations.length > 0 ? (
                          diff.operations.map((op) => (
                            <span
                              key={op}
                              className="rounded bg-surface-muted px-1.5 py-0.5 font-mono text-[11px] text-ink"
                            >
                              {op}
                            </span>
                          ))
                        ) : (
                          <span className="text-xs text-ink-muted">—</span>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}

      {/* Cryptographic SHA-256 Lineage Chain */}
      <Card className="overflow-hidden print-avoid-break">
        <div className="border-b border-border px-5 py-4 sm:px-6">
          <h3 className="text-md font-semibold text-ink">
            Cryptographic lineage chain ({audit.lineage.algorithm})
          </h3>
          <p className="text-xs text-ink-muted">
            Verifiable digest linking input manifest, approved recipe, and final
            Parquet artifacts.
          </p>
        </div>
        <dl className="divide-y divide-border/70">
          {lineageRows.map((row) => (
            <div
              key={row.label}
              className="flex flex-wrap items-center justify-between gap-3 px-5 py-3 sm:px-6"
            >
              <dt className="text-sm text-ink-muted min-w-[140px]">
                {row.label}
              </dt>
              <dd className="flex flex-1 flex-wrap items-center justify-end gap-2.5 min-w-0">
                <code className="font-mono text-xs text-ink break-all">
                  {row.hash}
                </code>
                <CopyHashButton label={row.label} value={row.hash} />
              </dd>
            </div>
          ))}
        </dl>
      </Card>

      {/* Applied Rules Audit Log */}
      {audit.appliedRules.length > 0 && (
        <Card className="overflow-hidden print-avoid-break">
          <div className="border-b border-border px-5 py-4 sm:px-6">
            <h3 className="text-md font-semibold text-ink">
              Executed rules log ({formatCount(audit.appliedRules.length)})
            </h3>
          </div>
          <div className="overflow-x-auto print-expand">
            <table className="w-full min-w-[640px] text-left text-sm">
              <thead className="border-b border-border bg-surface-muted/40 text-xs font-medium text-ink-muted">
                <tr>
                  <th className="px-5 py-2.5 sm:px-6">Operation</th>
                  <th className="px-3 py-2.5">Column</th>
                  <th className="px-3 py-2.5">Status</th>
                  <th className="px-3 py-2.5 text-right">Rows affected</th>
                  <th className="px-5 py-2.5 sm:px-6">Rationale / note</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border/70">
                {audit.appliedRules.map((rule) => (
                  <tr key={rule.ruleId}>
                    <td className="px-5 py-2.5 sm:px-6 font-mono text-xs text-ink">
                      {rule.op}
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
                    <td className="px-5 py-2.5 sm:px-6 text-xs text-ink-muted">
                      {rule.skippedReason ?? rule.rationale}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}
    </div>
  );
}
