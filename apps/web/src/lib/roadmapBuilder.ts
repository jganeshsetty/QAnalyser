import type {
  AdvisorSuggestion,
  AppliedRuleAudit,
  CleaningRule,
  ColumnDiffSummary,
  ComplianceAuditReport,
  DatasetFingerprint,
  JobEvent,
  JobStatus,
  JobSummary,
  PipelineStageId,
} from "@qanalysis/contracts";
import { formatBytes, formatCount } from "./format";
import { mapOpToLearnTopicId } from "./learningCatalog";

export type RoadmapNodeId =
  | "upload"
  | "profile"
  | "plan"
  | "structure"
  | "hygiene"
  | "types"
  | "math_recovery"
  | "verify_ready";

export type RoadmapNodeState = "done" | "active" | "paused" | "pending" | "failed";

export interface RoadmapReceipt {
  id: string;
  label: string;
  detail: string;
  rowsLabel?: string;
  tone?: "neutral" | "success" | "accent" | "warning";
  learnTopicId: string;
}

export interface RoadmapNode {
  id: RoadmapNodeId;
  stepNumber: number;
  title: string;
  shortSubtitle: string;
  state: RoadmapNodeState;
  revised?: boolean;
  headlineMetric: string | null;
  learnTopicId: string;
  receipts: RoadmapReceipt[];
}

export function pipelineStageToRoadmapNode(stage: PipelineStageId): RoadmapNodeId {
  switch (stage) {
    case "headers_drop":
      return "structure";
    case "nulls_text":
      return "hygiene";
    case "types_dates":
      return "types";
    case "math_outliers":
      return "math_recovery";
    case "dedup_privacy":
    case "ml_prep":
    default:
      return "verify_ready";
  }
}

export interface AdvisorEventInfo {
  status: "applied" | "skipped_no_key" | "skipped_timeout_fallback" | "skipped_error" | null;
  note: string | null;
  model: string | null;
  suggestions: AdvisorSuggestion[];
}

export function extractAdvisorInfo(events: JobEvent[]): AdvisorEventInfo {
  for (let i = events.length - 1; i >= 0; i--) {
    const ev = events[i];
    if (!ev || ev.stage !== "advisor") continue;
    const metrics = ev.metrics ?? {};
    const statusRaw = String(metrics.advisorStatus ?? "");
    const status =
      statusRaw === "applied" ||
      statusRaw === "skipped_no_key" ||
      statusRaw === "skipped_timeout_fallback" ||
      statusRaw === "skipped_error"
        ? statusRaw
        : null;
    const note =
      typeof metrics.advisorNote === "string" && metrics.advisorNote
        ? metrics.advisorNote
        : ev.message;
    const model =
      typeof metrics.advisorModel === "string" && metrics.advisorModel
        ? metrics.advisorModel
        : null;
    let suggestions: AdvisorSuggestion[] = [];
    if (typeof metrics.advisorSuggestionsJson === "string" && metrics.advisorSuggestionsJson) {
      try {
        const parsed = JSON.parse(metrics.advisorSuggestionsJson);
        if (Array.isArray(parsed)) {
          suggestions = parsed as AdvisorSuggestion[];
        }
      } catch {
        suggestions = [];
      }
    }
    return { status, note, model, suggestions };
  }
  return { status: null, note: null, model: null, suggestions: [] };
}

export function extractLoopRewindAlerts(events: JobEvent[]): JobEvent[] {
  return events.filter((e) => e.stage === "loop");
}

export interface UncompressedSavingsInfo {
  uncompressedBytes: number;
  uncompressedLabel: string;
  ratioVsRaw: number;
}

export interface PlainEnglishBullet {
  id: string;
  category: string;
  text: string;
  metricBadge?: string;
  learnTopicId: string;
  tone: "success" | "accent" | "neutral" | "warning";
}

function opToNodeId(op: string): RoadmapNodeId {
  switch (op) {
    case "drop_empty_rows":
    case "drop_column":
    case "rename_column":
      return "structure";
    case "trim_whitespace":
    case "normalize_disguised_nulls":
    case "standardize_case":
    case "cluster_categories_key_collision":
      return "hygiene";
    case "cast_type":
    case "normalize_date_format":
      return "types";
    case "recover_algebraic":
    case "recover_functional_dep":
    case "flag_outliers_iqr":
    case "clip_outliers_iqr":
    case "filter_outlier_iqr":
    case "resolve_invalid_values":
    case "impute_missing":
      return "math_recovery";
    case "drop_exact_duplicates":
    case "deduplicate_by_keys":
    case "mask_pii":
    case "scale_numeric":
    case "bin_numeric":
    case "encode_onehot":
    default:
      return "verify_ready";
  }
}

export function getRuleTargetLabel(rule: CleaningRule): string | null {
  if ("column" in rule) return rule.column;
  if (rule.op === "recover_functional_dep") {
    return `${rule.determinant} → ${rule.dependent}`;
  }
  if (rule.op === "recover_algebraic") {
    const sym = rule.relation === "multiply" ? "×" : "+";
    return `${rule.colA} ${sym} ${rule.colB} = ${rule.colC}`;
  }
  if (rule.op === "deduplicate_by_keys") return rule.keys.join(", ");
  if (rule.op === "drop_exact_duplicates") {
    return rule.columns.length > 0 ? rule.columns.join(", ") : "all columns";
  }
  return null;
}

/**
 * Parse uncompressed ZIP byte size from existing AWS event logs
 * (e.g. "Verified ZIP 'archive (3).zip': 1 tabular file(s), 1.1 MiB uncompressed.").
 */
export function extractUncompressedSavings(
  events: JobEvent[],
  outputParquetBytes: number | null | undefined,
  compressedUploadBytes: number,
): UncompressedSavingsInfo | null {
  if (!outputParquetBytes || outputParquetBytes <= 0) return null;
  for (const ev of events) {
    const match = ev.message.match(/([\d,.]+)\s*(B|KiB|MiB|GiB|KB|MB|GB)\s+uncompressed/i);
    if (!match || !match[1] || !match[2]) continue;
    const val = Number.parseFloat(match[1].replace(/,/g, ""));
    if (!Number.isFinite(val) || val <= 0) continue;
    const unit = match[2].toLowerCase();
    const mult =
      unit === "gib"
        ? 1024 ** 3
        : unit === "mib"
          ? 1024 ** 2
          : unit === "kib"
            ? 1024
            : unit === "gb"
              ? 1000 ** 3
              : unit === "mb"
                ? 1000 ** 2
                : unit === "kb"
                  ? 1000
                  : 1;
    const uncompressedBytes = Math.round(val * mult);
    if (uncompressedBytes <= compressedUploadBytes * 1.15) return null;
    return {
      uncompressedBytes,
      uncompressedLabel: `${match[1]} ${match[2]}`,
      ratioVsRaw: uncompressedBytes / outputParquetBytes,
    };
  }
  return null;
}

/** Fix the stale "8/8" summary text printed before bundle_zip_integrity was appended. */
export function syncComplianceSummaryGates(
  summary: string,
  gatesPassed: number,
  totalGates: number,
): string {
  return summary.replace(
    /Verification gates passed:\s*\d+\s*\/\s*\d+\./i,
    `Verification gates passed: ${gatesPassed}/${totalGates}.`,
  );
}

/** Detect the best matching Study Card topic from live AWS job status & events. */
export function detectActiveLearnTopicId(
  job: JobSummary,
  events: JobEvent[],
): string {
  if (job.status === "created" || job.status === "uploading") {
    return "upload_streaming";
  }
  const recent = [...events].reverse().slice(0, 8);
  for (const ev of recent) {
    const msg = ev.message.toLowerCase();
    if (msg.includes("recover_algebraic")) return "algebraic_recovery";
    if (msg.includes("recover_functional_dep")) return "functional_dependency";
    if (msg.includes("cluster_categories_key_collision")) return "key_collision_clustering";
    if (msg.includes("normalize_disguised_nulls")) return "disguised_nulls";
    if (msg.includes("normalize_date_format")) return "date_iso_standardization";
    if (msg.includes("flag_outliers_iqr") || msg.includes("clip_outliers_iqr")) return "iqr_outliers";
    if (msg.includes("impute_missing") || msg.includes("imputation")) return "missingness_imputation";
    if (msg.includes("mask_pii") || msg.includes("pii")) return "pii_luhn_hashing";
    if (msg.includes("duplicate") || msg.includes("dedup")) return "deduplication";
    if (msg.includes("cast_type")) return "safe_type_casting";
    if (msg.includes("rename_column")) return "header_normalization";
    if (msg.includes("trim_whitespace")) return "whitespace_unicode";
    if (msg.includes("parquet") || msg.includes("zstd")) return "zstd_parquet";
  }
  if (job.status === "profiling") return "profiling_overview";
  if (job.status === "planning" || job.status === "awaiting_review") return "disguised_nulls";
  if (job.status === "cleaning") return "algebraic_recovery";
  if (job.status === "verifying" || job.status === "completed") return "zstd_parquet";
  return "profiling_overview";
}

function receiptFromApplied(r: AppliedRuleAudit): RoadmapReceipt {
  const tone: RoadmapReceipt["tone"] = !r.applied
    ? "neutral"
    : r.rowsAffected > 0
      ? "success"
      : "accent";
  return {
    id: r.ruleId,
    label: r.column ? `${r.op} · ${r.column}` : r.op,
    detail: r.skippedReason ?? r.rationale,
    rowsLabel: r.applied
      ? r.rowsAffected > 0
        ? `${formatCount(r.rowsAffected)} rows`
        : "0 rows"
      : "Skipped",
    tone,
    learnTopicId: mapOpToLearnTopicId(r.op),
  };
}

function stageIndexForStatus(status: JobStatus): number {
  switch (status) {
    case "created":
    case "uploading":
      return 0;
    case "profiling":
      return 1;
    case "planning":
    case "awaiting_review":
      return 2;
    case "cleaning":
      return 5;
    case "verifying":
      return 7;
    case "completed":
      return 8;
    default:
      return -1;
  }
}

export interface SimpleStageSummary {
  stepNumber: 1 | 2 | 3 | 4;
  id: "upload" | "check" | "clean" | "ready";
  title: string;
  subtitle: string;
  state: RoadmapNodeState;
}

const GATE_LABEL_MAP: Record<string, string> = {
  row_retention_sanity: "Rows preserved safely",
  exact_deduplication_integrity: "No duplicate rows left",
  key_deduplication_integrity: "Unique ID check",
  dedup_retention_sanity: "Deduplication row safety",
  disguised_null_cleanup: "Error text cleaned",
  pii_masking_verification: "Private fields protected",
  schema_and_zstd_parquet: "Clean Parquet readable",
  csv_export_readable: "Clean CSV readable",
  bundle_zip_integrity: "ZIP download verified",
  valid_decimal_preservation: "Exact decimals kept",
  algebraic_invariant_consistency: "Row math kept accurate",
  no_unexpected_empty_columns: "No columns accidentally emptied",
  unresolved_null_documentation: "Remaining blanks documented",
  quality_score_delta: "Quality score maintained",
};

export function humanizeGateName(gateName: string): string {
  const mapped = GATE_LABEL_MAP[gateName];
  if (mapped) return mapped;
  const spaced = gateName.replace(/_/g, " ").trim();
  return spaced ? spaced.charAt(0).toUpperCase() + spaced.slice(1) : gateName;
}

function _formatNullPairs(inner: string, wasTruncated = false): string {
  const cleanedInner = inner.replace(/^\[|\]$/g, "");
  const tokens = cleanedInner
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
  const out: string[] = [];
  for (let i = 0; i < tokens.length; i++) {
    const rawTok = tokens[i]!;
    const stripped = rawTok.replace(/^'|'$/g, "");
    const isCompleteToken = !wasTruncated || rawTok.endsWith("'") || i < tokens.length - 1;
    if (!isCompleteToken) continue;
    const eqIdx = stripped.lastIndexOf("=");
    if (eqIdx > 0) {
      const k = stripped.slice(0, eqIdx).trim();
      const v = stripped.slice(eqIdx + 1).trim();
      const num = Number(v);
      if (k && v && Number.isFinite(num)) {
        out.push(`${k} (${num.toLocaleString("en-US")})`);
        continue;
      }
    }
    out.push(stripped);
  }
  const joined = out.join(", ");
  return wasTruncated && joined ? `${joined}, ...` : joined;
}

export function cleanGateDetail(raw: string): string {
  // Replace complete or 240-char-truncated Python list dumps like (dates=[...]; other=[...) safely.
  let out = raw.replace(
    /\(dates=(none|\[[^\]]*\]);\s*other=(none|\[[^\]]*\])\)/gi,
    (_m, dPart: string, oPart: string) => {
      const parts: string[] = [];
      if (dPart.toLowerCase() !== "none") {
        parts.push(`dates: ${_formatNullPairs(dPart, false)}`);
      }
      if (oPart.toLowerCase() !== "none") {
        parts.push(`other: ${_formatNullPairs(oPart, false)}`);
      }
      return parts.length > 0 ? `- ${parts.join("; ")}` : "";
    },
  );

  // Fallback for truncated 240-char strings missing closing `]` or `)`
  out = out.replace(
    /\(dates=(none|\[[^\]\n]*\]?);\s*other=(none|\[[^\n]*)$/gi,
    (_m, dPart: string, oPart: string) => {
      const parts: string[] = [];
      if (dPart.toLowerCase() !== "none") {
        parts.push(`dates: ${_formatNullPairs(dPart, !dPart.endsWith("]"))}`);
      }
      if (oPart.toLowerCase() !== "none") {
        const inner = oPart.replace(/\)[^\n]*$/, "");
        parts.push(`other: ${_formatNullPairs(inner, !inner.endsWith("]"))}`);
      }
      return parts.length > 0 ? `- ${parts.join("; ")}` : "";
    },
  );

  return out
    .replace(/ZSTD=True/g, "Zstd compressed")
    .replace(/→/g, "->")
    .replace(/≥/g, ">=")
    .replace(/×/g, "x");
}

export function extractZipInnerFileCount(events: JobEvent[]): number | null {
  for (const ev of events) {
    const m = ev.message.match(/Verified ZIP .*?:\s*(\d+)\s+tabular file\(s\)/i);
    if (m && m[1]) {
      const n = Number.parseInt(m[1], 10);
      if (Number.isFinite(n) && n > 0) return n;
    }
  }
  return null;
}

export function partitionAppliedRulesByImpact(rules: AppliedRuleAudit[]): {
  impactful: AppliedRuleAudit[];
  zeroRow: AppliedRuleAudit[];
  skipped: AppliedRuleAudit[];
} {
  const impactful: AppliedRuleAudit[] = [];
  const zeroRow: AppliedRuleAudit[] = [];
  const skipped: AppliedRuleAudit[] = [];
  for (const r of rules) {
    if (!r.applied) {
      skipped.push(r);
    } else if (r.rowsAffected > 0) {
      impactful.push(r);
    } else {
      zeroRow.push(r);
    }
  }
  impactful.sort((a, b) => b.rowsAffected - a.rowsAffected);
  return { impactful, zeroRow, skipped };
}

export function partitionAndSortReceipts(receipts: RoadmapReceipt[]): {
  primary: RoadmapReceipt[];
  skipped: RoadmapReceipt[];
} {
  const primary: RoadmapReceipt[] = [];
  const skipped: RoadmapReceipt[] = [];
  for (const r of receipts) {
    const label = (r.rowsLabel ?? "").toLowerCase();
    if (label === "skipped" || label === "disabled") {
      skipped.push(r);
    } else {
      primary.push(r);
    }
  }
  return { primary, skipped };
}

export function partitionAndSortAppliedRules(rules: AppliedRuleAudit[]): {
  applied: AppliedRuleAudit[];
  skipped: AppliedRuleAudit[];
} {
  const applied = rules
    .filter((r) => r.applied)
    .sort((a, b) => {
      // Rules that actually changed rows first, then 0-row passes.
      if (a.rowsAffected > 0 && b.rowsAffected === 0) return -1;
      if (a.rowsAffected === 0 && b.rowsAffected > 0) return 1;
      return b.rowsAffected - a.rowsAffected;
    });
  const skipped = rules.filter((r) => !r.applied);
  return { applied, skipped };
}

export function buildSimpleFourStageSummary(job: JobSummary): {
  stages: SimpleStageSummary[];
  statusSentence: string;
} {
  const s = job.status;
  const expiredAfterComplete =
    s === "expired" && (job.qualityScoreAfter !== null || job.rowsOutput !== null);
  const uploadState: RoadmapNodeState =
    s === "created" || s === "uploading"
      ? "active"
      : s === "failed" && job.uploadedFiles < job.totalFiles
        ? "failed"
        : s === "cancelled" || s === "expired"
          ? job.uploadedFiles >= job.totalFiles || expiredAfterComplete
            ? "done"
            : "pending"
          : "done";

  const checkState: RoadmapNodeState =
    s === "profiling"
      ? "active"
      : s === "planning" ||
          s === "awaiting_review" ||
          s === "cleaning" ||
          s === "verifying" ||
          s === "completed" ||
          expiredAfterComplete
        ? "done"
        : s === "failed" && uploadState === "done" && job.stageProgress < 30
          ? "failed"
          : "pending";

  const cleanState: RoadmapNodeState =
    s === "awaiting_review"
      ? "paused"
      : s === "planning" || s === "cleaning"
        ? "active"
        : s === "verifying" || s === "completed" || expiredAfterComplete
          ? "done"
          : s === "failed" && checkState === "done" && job.stageProgress < 90
            ? "failed"
            : "pending";

  const readyState: RoadmapNodeState =
    s === "completed" || expiredAfterComplete
      ? "done"
      : s === "verifying"
        ? "active"
        : s === "failed" && cleanState === "done"
          ? "failed"
          : "pending";

  let statusSentence = "Preparing your upload…";
  switch (s) {
    case "uploading":
      statusSentence = "Uploading your files securely to temporary cloud storage…";
      break;
    case "profiling":
      statusSentence = "Checking columns, empty spaces, and private details in your file…";
      break;
    case "planning":
      statusSentence = "Building a safe step-by-step cleaning plan…";
      break;
    case "awaiting_review":
      statusSentence = "Paused for your review. Check the Cleaning Rules tab, then click Apply & Run.";
      break;
    case "cleaning":
      statusSentence = "Cleaning blanks, typos, dates, numbers, and duplicates automatically…";
      break;
    case "verifying":
      statusSentence = "Running final quality checks and packaging your clean downloads…";
      break;
    case "completed":
      statusSentence = "All done — your clean files and summary report are ready below.";
      break;
    case "failed":
      statusSentence = "Something stopped this job. See the error message below.";
      break;
    case "cancelled":
      statusSentence = "This job was cancelled and temporary files were deleted.";
      break;
    case "expired":
      statusSentence = "This job expired after its 12-hour temporary retention window.";
      break;
  }

  return {
    statusSentence,
    stages: [
      { stepNumber: 1, id: "upload", title: "Upload", subtitle: "Send file safely", state: uploadState },
      { stepNumber: 2, id: "check", title: "Check File", subtitle: "Scan columns & issues", state: checkState },
      { stepNumber: 3, id: "clean", title: "Clean Data", subtitle: "Apply safe fixes", state: cleanState },
      { stepNumber: 4, id: "ready", title: "Ready", subtitle: "Checks & download", state: readyState },
    ],
  };
}

export function buildCleaningRoadmap(params: {
  job: JobSummary;
  events: JobEvent[];
  fingerprint: DatasetFingerprint | null;
  rules: CleaningRule[] | null;
  audit: ComplianceAuditReport | null;
}): RoadmapNode[] {
  const { job, events, fingerprint, rules, audit } = params;
  const stageIdx = stageIndexForStatus(job.status);
  const expiredWithResults =
    job.status === "expired" &&
    (audit !== null || job.qualityScoreAfter !== null || job.rowsOutput !== null);
  const isDone = job.status === "completed" || expiredWithResults;
  const isFailed = job.status === "failed";

  const nodeState = (idx: number): RoadmapNodeState => {
    if (isDone) return "done";
    if (isFailed) {
      if (idx < Math.max(1, job.stageProgress / 12.5)) return "done";
      if (idx === Math.min(7, Math.floor(job.stageProgress / 12.5))) return "failed";
      return "pending";
    }
    if (job.status === "cancelled" || job.status === "expired") {
      return idx === 0 && job.uploadedFiles === job.totalFiles ? "done" : "pending";
    }
    if (idx < stageIdx) return "done";
    if (idx === stageIdx) {
      return job.status === "awaiting_review" ? "paused" : "active";
    }
    // While cleaning, mark structure/hygiene/types/math active smoothly based on events
    if (job.status === "cleaning" && idx >= 3 && idx <= 6) {
      if (job.stageProgress >= 25 + (idx - 3) * 10) return "done";
      return "active";
    }
    return "pending";
  };

  const applied = audit?.appliedRules ?? [];
  const byNode = new Map<RoadmapNodeId, AppliedRuleAudit[]>();
  for (const r of applied) {
    const nid = opToNodeId(r.op);
    const list = byNode.get(nid) ?? [];
    list.push(r);
    byNode.set(nid, list);
  }

  const rulesByNode = new Map<RoadmapNodeId, CleaningRule[]>();
  for (const r of rules ?? []) {
    const nid = opToNodeId(r.op);
    const list = rulesByNode.get(nid) ?? [];
    list.push(r);
    rulesByNode.set(nid, list);
  }

  const uploadReceipts: RoadmapReceipt[] = events
    .filter((e) => e.stage === "created" || e.message.toLowerCase().includes("uploaded") || e.message.toLowerCase().includes("verified zip"))
    .slice(-5)
    .map((e) => ({
      id: `ev-${e.id}`,
      label: e.stage,
      detail: e.message,
      tone: "accent",
      learnTopicId: "upload_streaming",
    }));

  const profileReceipts: RoadmapReceipt[] = [];
  if (fingerprint) {
    profileReceipts.push({
      id: "prof-shape",
      label: "Unified dataset scan",
      detail: `${formatCount(fingerprint.unifiedRowCount)} rows × ${formatCount(fingerprint.unifiedColumnCount)} columns profiled${fingerprint.isSampled ? " (250k sketch sample)" : ""}.`,
      rowsLabel: `Score ${fingerprint.qualityScoreBefore.toFixed(1)}`,
      tone: "accent",
      learnTopicId: "profiling_overview",
    });
    const disgCols = fingerprint.columns.filter((c) => c.disguisedNullCount > 0);
    if (disgCols.length > 0) {
      profileReceipts.push({
        id: "prof-disg",
        label: "Disguised null tokens found",
        detail: disgCols
          .slice(0, 4)
          .map(
            (c) =>
              `${c.name}: ${c.disguisedNullTokens
                .slice(0, 3)
                .map((t) => `"${t.token}" (${formatCount(t.count)})`)
                .join(", ")}`,
          )
          .join(" · "),
        rowsLabel: `${formatCount(disgCols.reduce((a, c) => a + c.disguisedNullCount, 0))} tokens`,
        tone: "warning",
        learnTopicId: "disguised_nulls",
      });
    }
    if (fingerprint.piiColumnCount > 0) {
      profileReceipts.push({
        id: "prof-pii",
        label: "PII regex & Luhn signals",
        detail: `${fingerprint.piiColumnCount} column(s) flagged (${formatCount(fingerprint.totalPiiMatches)} matches). Zero raw literals exposed.`,
        tone: "warning",
        learnTopicId: "pii_luhn_hashing",
      });
    }
  }

  const algCount = (fingerprint?.algebraicInvariants ?? []).length;
  const fdCount = (fingerprint?.functionalDependencies ?? []).length;
  const planReceipts: RoadmapReceipt[] = [];
  if (rules && rules.length > 0) {
    const enabled = rules.filter((r) => r.enabled).length;
    planReceipts.push({
      id: "plan-summary",
      label: "Whitelisted recipe synthesized",
      detail: `${enabled} of ${rules.length} validated rule(s) active · zero raw SQL generated.`,
      rowsLabel: `${enabled} active`,
      tone: "accent",
      learnTopicId: "disguised_nulls",
    });
    if (algCount > 0 || fdCount > 0) {
      planReceipts.push({
        id: "plan-math",
        label: "Deterministic invariants discovered",
        detail: `${algCount} algebraic equation(s), ${fdCount} functional lookup(s).`,
        tone: "success",
        learnTopicId: "algebraic_recovery",
      });
    }
  }

  const buildReceiptsFor = (nid: RoadmapNodeId, fallbackTopic: string): RoadmapReceipt[] => {
    const appliedList = byNode.get(nid) ?? [];
    if (appliedList.length > 0) {
      return appliedList.map(receiptFromApplied);
    }
    const planned = rulesByNode.get(nid) ?? [];
    return planned.map((r) => ({
      id: r.id,
      label: getRuleTargetLabel(r) ? `${r.op} · ${getRuleTargetLabel(r)}` : r.op,
      detail: r.rationale,
      rowsLabel: r.enabled
        ? r.estimatedRowsAffected !== null
          ? `~${formatCount(r.estimatedRowsAffected)} rows`
          : "Planned"
        : "Disabled",
      tone: r.enabled ? "accent" : "neutral",
      learnTopicId: mapOpToLearnTopicId(r.op) || fallbackTopic,
    }));
  };

  const structReceipts = buildReceiptsFor("structure", "header_normalization");
  const hygReceipts = buildReceiptsFor("hygiene", "disguised_nulls");
  const typeReceipts = buildReceiptsFor("types", "safe_type_casting");
  const mathReceipts = buildReceiptsFor("math_recovery", "algebraic_recovery");
  const verifyReceipts = buildReceiptsFor("verify_ready", "zstd_parquet");

  if (audit) {
    const passed = audit.qualityGates.filter((g) => g.passed).length;
    verifyReceipts.unshift({
      id: "verify-gates",
      label: "Post-cleaning quality gates",
      detail: `${passed}/${audit.qualityGates.length} automated DuckDB checks passed. SHA-256 lineage chain verified.`,
      rowsLabel: `${passed}/${audit.qualityGates.length} passed`,
      tone: passed === audit.qualityGates.length ? "success" : "warning",
      learnTopicId: "zstd_parquet",
    });
  }

  const countAffected = (nid: RoadmapNodeId) =>
    (byNode.get(nid) ?? [])
      .filter((r) => r.applied && r.rowsAffected > 0)
      .reduce((acc, r) => acc + r.rowsAffected, 0);

  const mathRecovered = countAffected("math_recovery");
  const structCount = (byNode.get("structure") ?? rulesByNode.get("structure") ?? []).filter(
    (r) => ("applied" in r ? r.applied : r.enabled),
  ).length;
  const hygAffected = countAffected("hygiene");
  const typeCount = (byNode.get("types") ?? rulesByNode.get("types") ?? []).filter(
    (r) => ("applied" in r ? r.applied : r.enabled),
  ).length;

  const metricForState = (st: RoadmapNodeState, doneMetric: string | null): string | null => {
    if (st === "done") return doneMetric;
    if (st === "active") return "Running…";
    if (st === "paused") return "Review";
    if (st === "failed") return "Stopped";
    return null;
  };

  const s0 = nodeState(0);
  const s1 = nodeState(1);
  const s2 = nodeState(2);
  const s3 = nodeState(3);
  const s4 = nodeState(4);
  const s5 = nodeState(5);
  const s6 = nodeState(6);
  const s7 = nodeState(7);

  const revisedNodes = new Set<RoadmapNodeId>();
  for (const rw of audit?.criticSummary?.stageRewinds ?? []) {
    if (rw.outcome === "applied_and_rerun") {
      revisedNodes.add(pipelineStageToRoadmapNode(rw.targetStage));
    }
  }

  return [
    {
      id: "upload",
      stepNumber: 1,
      title: "Upload",
      shortSubtitle: "Encrypted cloud upload",
      state: s0,
      headlineMetric: formatBytes(job.totalBytes),
      learnTopicId: "upload_streaming",
      receipts: uploadReceipts,
    },
    {
      id: "profile",
      stepNumber: 2,
      title: "Check File",
      shortSubtitle: "Checking columns & private info",
      state: s1,
      headlineMetric: fingerprint
        ? `${formatCount(fingerprint.unifiedRowCount)} rows`
        : metricForState(s1, null),
      learnTopicId: "profiling_overview",
      receipts: profileReceipts,
    },
    {
      id: "plan",
      stepNumber: 3,
      title: "Plan Fixes",
      shortSubtitle: "Choosing safe fixes",
      state: s2,
      headlineMetric: rules
        ? `${rules.filter((r) => r.enabled).length} active`
        : metricForState(s2, null),
      learnTopicId: algCount > 0 ? "algebraic_recovery" : "disguised_nulls",
      receipts: planReceipts,
    },
    {
      id: "structure",
      stepNumber: 4,
      title: "Headers",
      shortSubtitle: "Tidying column names",
      state: s3,
      revised: revisedNodes.has("structure"),
      headlineMetric: metricForState(
        s3,
        structCount > 0 ? `${structCount} rule${structCount === 1 ? "" : "s"}` : "Done",
      ),
      learnTopicId: "header_normalization",
      receipts: structReceipts,
    },
    {
      id: "hygiene",
      stepNumber: 5,
      title: "Blanks & Text",
      shortSubtitle: "Cleaning blanks & typos",
      state: s4,
      revised: revisedNodes.has("hygiene"),
      headlineMetric: metricForState(
        s4,
        hygAffected > 0 ? `${formatCount(hygAffected)} fixed` : "Done",
      ),
      learnTopicId: "disguised_nulls",
      receipts: hygReceipts,
    },
    {
      id: "types",
      stepNumber: 6,
      title: "Numbers & Dates",
      shortSubtitle: "Fixing numbers & dates",
      state: s5,
      revised: revisedNodes.has("types"),
      headlineMetric: metricForState(
        s5,
        typeCount > 0 ? `${typeCount} cast${typeCount === 1 ? "" : "s"}` : "Done",
      ),
      learnTopicId: "safe_type_casting",
      receipts: typeReceipts,
    },
    {
      id: "math_recovery",
      stepNumber: 7,
      title: "Gaps & Outliers",
      shortSubtitle: "Filling gaps & spotting outliers",
      state: s6,
      revised: revisedNodes.has("math_recovery"),
      headlineMetric: metricForState(
        s6,
        mathRecovered > 0 ? `${formatCount(mathRecovered)} filled` : "Done",
      ),
      learnTopicId: "algebraic_recovery",
      receipts: mathReceipts,
    },
    {
      id: "verify_ready",
      stepNumber: 8,
      title: "Final Checks",
      shortSubtitle: "Checking output & packaging",
      state: s7,
      revised: revisedNodes.has("verify_ready"),
      headlineMetric: audit
        ? `${audit.qualityGates.filter((g) => g.passed).length}/${audit.qualityGates.length} passed`
        : metricForState(s7, null),
      learnTopicId: "zstd_parquet",
      receipts: verifyReceipts,
    },
  ];
}

/**
 * Filter columnDiff operations using executed appliedRules so 0-row no-op rules
 * are visually distinguished from ops that actually modified the column.
 */
export function partitionColumnOperations(
  diff: ColumnDiffSummary,
  appliedRules: AppliedRuleAudit[],
): { activeOps: string[]; noopOps: string[] } {
  const byColOp = new Map<string, number>();
  for (const r of appliedRules) {
    if (!r.applied) continue;
    const key = `${r.column ?? "*"}::${r.op}`;
    byColOp.set(key, Math.max(byColOp.get(key) ?? 0, r.rowsAffected));
  }
  const activeOps: string[] = [];
  const noopOps: string[] = [];
  for (const op of diff.operations) {
    const affected = byColOp.get(`${diff.column}::${op}`);
    const isSchemaOp = op === "rename_column" || op === "cast_type" || op === "normalize_date_format";
    // For recover_algebraic, the rule's target column is colC while nulls may resolve in colA/colB too.
    const algRan = op === "recover_algebraic" && appliedRules.some((r) => r.op === "recover_algebraic" && r.applied && r.rowsAffected > 0);
    if (isSchemaOp || algRan || (affected !== undefined && affected > 0)) {
      activeOps.push(op);
    } else if (op === "recover_functional_dep" && (affected === 0 || diff.nullsAfter === diff.nullsBefore)) {
      noopOps.push(op);
    } else if (affected === 0) {
      noopOps.push(op);
    } else {
      activeOps.push(op);
    }
  }
  return { activeOps, noopOps };
}

/** Generate crisp human-readable bullets summarizing every meaningful transformation. */
export function buildPlainEnglishBullets(
  audit: ComplianceAuditReport,
  uncompressed: UncompressedSavingsInfo | null,
): PlainEnglishBullet[] {
  const bullets: PlainEnglishBullet[] = [];
  const applied = audit.appliedRules;

  const renames = applied.filter((r) => r.op === "rename_column" && r.applied);
  if (renames.length > 0) {
    bullets.push({
      id: "pe-rename",
      category: "Headers",
      text: `Standardized ${formatCount(renames.length)} column header(s) to clean SQL-safe snake_case names without altering any cell values.`,
      metricBadge: `${renames.length} cols`,
      learnTopicId: "header_normalization",
      tone: "accent",
    });
  }

  const casts = applied.filter((r) => r.op === "cast_type" && r.applied);
  if (casts.length > 0) {
    const cols = casts.map((c) => c.column).filter(Boolean).slice(0, 4).join(", ");
    bullets.push({
      id: "pe-cast",
      category: "Types",
      text: `Safely typed ${formatCount(casts.length)} column(s) (${cols}${casts.length > 4 ? ", …" : ""}) while keeping decimals exact and preserving leading-zero identifiers as text.`,
      metricBadge: `${casts.length} typed`,
      learnTopicId: "safe_type_casting",
      tone: "accent",
    });
  }

  const disg = applied.filter((r) => r.op === "normalize_disguised_nulls" && r.applied && r.rowsAffected > 0);
  if (disg.length > 0) {
    const sum = disg.reduce((a, r) => a + r.rowsAffected, 0);
    bullets.push({
      id: "pe-disg",
      category: "Nulls",
      text: `Converted ${formatCount(sum)} disguised missing placeholders (such as 'N/A', 'ERROR', or blank strings) into true SQL NULLs.`,
      metricBadge: `${formatCount(sum)} cells`,
      learnTopicId: "disguised_nulls",
      tone: "success",
    });
  }

  for (const r of applied.filter((x) => x.op === "recover_algebraic" && x.applied && x.rowsAffected > 0)) {
    bullets.push({
      id: `pe-alg-${r.ruleId}`,
      category: "Exact math",
      text: `Recovered ${formatCount(r.rowsAffected)} missing value(s) using deterministic row math (${r.rationale.replace(/^Deterministically recover missing operands via\s*/i, "").replace(/before statistical imputation\.?$/i, "").trim()}). Zero values were guessed.`,
      metricBadge: `${formatCount(r.rowsAffected)} recovered`,
      learnTopicId: "algebraic_recovery",
      tone: "success",
    });
  }

  for (const r of applied.filter((x) => x.op === "recover_functional_dep" && x.applied && x.rowsAffected > 0)) {
    bullets.push({
      id: `pe-fd-${r.ruleId}`,
      category: "Lookup",
      text: `Recovered ${formatCount(r.rowsAffected)} missing value(s) on ${r.column ?? "column"} using a 100%-pure lookup relationship.`,
      metricBadge: `${formatCount(r.rowsAffected)} recovered`,
      learnTopicId: "functional_dependency",
      tone: "success",
    });
  }

  const clusters = applied.filter((r) => r.op === "cluster_categories_key_collision" && r.applied && r.rowsAffected > 0);
  if (clusters.length > 0) {
    const sum = clusters.reduce((a, r) => a + r.rowsAffected, 0);
    bullets.push({
      id: "pe-cluster",
      category: "Spelling",
      text: `Merged ${formatCount(sum)} inconsistent spelling/casing variants into their canonical labels while leaving short uppercase codes untouched.`,
      metricBadge: `${formatCount(sum)} merged`,
      learnTopicId: "key_collision_clustering",
      tone: "success",
    });
  }

  const flags = applied.filter((r) => r.op === "flag_outliers_iqr" && r.applied && r.rowsAffected > 0);
  if (flags.length > 0) {
    const sum = flags.reduce((a, r) => a + r.rowsAffected, 0);
    bullets.push({
      id: "pe-iqr",
      category: "Outliers",
      text: `Flagged ${formatCount(sum)} statistical IQR extreme(s) for analyst review without silently capping or deleting legitimate highs.`,
      metricBadge: `${formatCount(sum)} flagged`,
      learnTopicId: "iqr_outliers",
      tone: "warning",
    });
  }

  if (audit.metrics.rowsDeduplicated > 0) {
    bullets.push({
      id: "pe-dedup",
      category: "Duplicates",
      text: `Removed ${formatCount(audit.metrics.rowsDeduplicated)} exact duplicate row(s), retaining ${formatCount(audit.metrics.rowsOutput)} unique records.`,
      metricBadge: `-${formatCount(audit.metrics.rowsDeduplicated)} rows`,
      learnTopicId: "deduplication",
      tone: "success",
    });
  } else {
    bullets.push({
      id: "pe-dedup-0",
      category: "Duplicates",
      text: `Checked all ${formatCount(audit.metrics.rowsOutput)} rows for exact duplicates — none needed removal (100% row retention).`,
      metricBadge: "0 dups",
      learnTopicId: "deduplication",
      tone: "neutral",
    });
  }

  if (audit.metrics.piiValuesMasked > 0) {
    bullets.push({
      id: "pe-pii",
      category: "Privacy",
      text: `Masked ${formatCount(audit.metrics.piiValuesMasked)} verified PII value(s) across ${audit.metrics.piiFieldsDetected} sensitive column(s). Zero raw rows left the cloud.`,
      metricBadge: `${formatCount(audit.metrics.piiValuesMasked)} masked`,
      learnTopicId: "pii_luhn_hashing",
      tone: "success",
    });
  }

  const ratioLabel = uncompressed
    ? `~${uncompressed.ratioVsRaw.toFixed(1)}× smaller than ${uncompressed.uncompressedLabel} raw`
    : `${audit.metrics.compressionRatio.toFixed(2)}× vs uploaded input`;
  bullets.push({
    id: "pe-export",
    category: "Export",
    text: `Exported typed Zstd Parquet (${formatBytes(audit.metrics.bytesOutputParquet)}, ${ratioLabel}) sealed with a SHA-256 lineage chain.`,
    metricBadge: "Zstd Parquet",
    learnTopicId: "zstd_parquet",
    tone: "accent",
  });

  return bullets;
}
