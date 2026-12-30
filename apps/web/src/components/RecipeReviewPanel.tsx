import * as React from "react";
import type {
  AdvisorSuggestion,
  CleaningRecipe,
  CleaningRule,
  RecipeSource,
  SchemaCompatibility,
} from "@qanalysis/contracts";
import { BookOpen, ChevronDown, Lock, ShieldCheck } from "lucide-react";
import { formatCount } from "../lib/format";
import { mapOpToLearnTopicId } from "../lib/learningCatalog";
import { type AdvisorEventInfo, getRuleTargetLabel } from "../lib/roadmapBuilder";
import { cn } from "../lib/utils";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { RollButton } from "./ui/roll-button";
import { Card } from "./ui/card";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "./ui/collapsible";
import { Switch } from "./ui/switch";

export interface RecipeReviewPanelProps {
  recipe: CleaningRecipe;
  source: RecipeSource;
  llmModel: string | null;
  rules: CleaningRule[];
  editable: boolean;
  onChangeRules: (rules: CleaningRule[]) => void;
  onApprove: () => void;
  approving: boolean;
  approveError: string | null;
  estimatedRows?: number | null;
  inputBytes?: number | null;
  schemaCompatibility?: SchemaCompatibility | null;
  advisorStatus?: AdvisorEventInfo["status"];
  advisorNote?: string | null;
  advisorSuggestions?: AdvisorSuggestion[];
  onStudyTopic?: (topicId: string) => void;
}

const PII_STRATEGIES = [
  { value: "hash_sha256_salted", label: "Salted SHA-256 hash" },
  { value: "redact_static", label: "Static redaction ([REDACTED])" },
  { value: "mask_partial", label: "Partial mask" },
  { value: "nullify", label: "Nullify values" },
] as const;

const IMPUTE_STRATEGIES = [
  { value: "median", label: "Median" },
  { value: "mean", label: "Mean" },
  { value: "mode", label: "Mode (most frequent)" },
  { value: "group_median", label: "Group median" },
  { value: "group_mean", label: "Group mean" },
  { value: "constant", label: "Constant value" },
  { value: "drop_row", label: "Drop row" },
] as const;

const INVALID_ACTIONS = [
  { value: "nullify", label: "Nullify invalid values" },
  { value: "drop_row", label: "Drop invalid rows" },
] as const;

const SCALE_METHODS = [
  { value: "minmax", label: "Min-Max (0–1)" },
  { value: "zscore", label: "Z-score (mean 0, std 1)" },
] as const;

const BIN_STRATEGIES = [
  { value: "quantile", label: "Quantile" },
  { value: "equal_width", label: "Equal width" },
] as const;

const IQR_MULTIPLIERS = [1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 5.0] as const;

type PhaseKey = "phase2" | "phase3" | "privacy" | "phase4";

const PHASE_SECTIONS: ReadonlyArray<{
  key: PhaseKey;
  title: string;
  subtitle: string;
}> = [
  {
    key: "phase2",
    title: "Phase 2 · Structural & Schema Prep",
    subtitle: "Drop junk columns, remove blank spacer rows, and normalize column headers.",
  },
  {
    key: "phase3",
    title: "Phase 3 · Core Cleaning",
    subtitle: "Trim whitespace, nullify disguised nulls, cast types, cluster typos, resolve outliers, impute missing values, and deduplicate.",
  },
  {
    key: "privacy",
    title: "Privacy & PII Masking",
    subtitle: "Hash, redact, mask, or nullify detected PII before publishing outputs.",
  },
  {
    key: "phase4",
    title: "Phase 4 · ML Preprocessing (Optional)",
    subtitle: "Off by default for BI/reporting. Enable scaling, binning, or one-hot encoding for modeling.",
  },
];

function getRulePhase(rule: CleaningRule): PhaseKey {
  if (rule.category === "structural" || rule.op === "drop_empty_rows" || rule.op === "drop_column" || rule.op === "rename_column") {
    return "phase2";
  }
  if (rule.category === "privacy" || rule.op === "mask_pii") {
    return "privacy";
  }
  if (rule.category === "ml_prep" || rule.op === "scale_numeric" || rule.op === "bin_numeric" || rule.op === "encode_onehot") {
    return "phase4";
  }
  return "phase3";
}

function severityVariant(
  severity: CleaningRule["severity"],
): "neutral" | "warning" | "danger" {
  switch (severity) {
    case "critical":
    case "high":
      return "danger";
    case "medium":
      return "warning";
    default:
      return "neutral";
  }
}

function sourceLabel(source: RecipeSource): string {
  switch (source) {
    case "llm_groq":
      return "Groq Planner";
    case "llm_gemini":
      return "Gemini Planner";
    case "llm_openai_compatible":
      return "OpenAI-Compatible Planner";
    case "user_edited":
      return "User Reviewed";
    default:
      return "Deterministic Planner";
  }
}

export function RecipeReviewPanel({
  recipe,
  source,
  llmModel,
  rules,
  editable,
  onChangeRules,
  onApprove,
  approving,
  approveError,
  estimatedRows,
  inputBytes,
  schemaCompatibility,
  advisorStatus,
  advisorNote,
  advisorSuggestions,
  onStudyTopic,
}: RecipeReviewPanelProps) {
  const [renamesExpanded, setRenamesExpanded] = React.useState(false);
  const isLargeDataset =
    (estimatedRows !== null && estimatedRows !== undefined && estimatedRows > 500_000) ||
    (inputBytes !== null && inputBytes !== undefined && inputBytes > 150 * 1024 * 1024);
  const enabledCount = rules.filter((r) => r.enabled).length;
  const phase4Rules = rules.filter((r) => getRulePhase(r) === "phase4");
  const allPhase4Enabled =
    phase4Rules.length > 0 && phase4Rules.every((r) => r.enabled);
  const disabledMlCount = phase4Rules.filter((r) => !r.enabled).length;
  const disabledOtherCount = rules.filter(
    (r) => !r.enabled && getRulePhase(r) !== "phase4",
  ).length;

  const updateRule = (ruleId: string, updater: (rule: CleaningRule) => CleaningRule) => {
    onChangeRules(rules.map((r) => (r.id === ruleId ? updater(r) : r)));
  };

  const setAllPhase4 = (enabled: boolean) => {
    onChangeRules(
      rules.map((r) => (getRulePhase(r) === "phase4" ? { ...r, enabled } : r)),
    );
  };

  const groupedPhases = PHASE_SECTIONS.map((section) => ({
    ...section,
    items: rules.filter((r) => getRulePhase(r) === section.key),
  })).filter((section) => section.items.length > 0);

  return (
    <Card className="overflow-hidden">
      <div className="flex flex-wrap items-start justify-between gap-4 border-b border-border px-5 py-4 sm:px-6">
        <div className="space-y-1.5 max-w-2xl">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-lg font-medium tracking-tight text-ink">
              Review cleaning rules
            </h2>
            <Badge variant="accent">
              <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
              Whitelisted Ops Only · Zero Raw SQL
            </Badge>
            {!editable && (
              <Badge variant="neutral">
                <Lock className="h-3 w-3" aria-hidden="true" />
                Read-only
              </Badge>
            )}
          </div>
          <p className="text-sm text-ink-muted leading-relaxed">
            {groupedPhases.length}-phase active plan with {formatCount(enabledCount)} enabled rule(s)
            {(disabledMlCount > 0 || disabledOtherCount > 0) && (
              <>
                {" "}({disabledMlCount > 0 ? `${disabledMlCount} optional ML` : ""}
                {disabledMlCount > 0 && disabledOtherCount > 0 ? " + " : ""}
                {disabledOtherCount > 0 ? `${disabledOtherCount} optional/clip` : ""} disabled by default)
              </>
            )}
            .
          </p>
          <p className="text-xs text-ink-muted tabular-nums">
            {sourceLabel(source)}
            {llmModel ? ` (${llmModel})` : ""} · {formatCount(enabledCount)} of{" "}
            {formatCount(rules.length)} rules enabled · Output:{" "}
            <span className="font-mono">
              {isLargeDataset
                ? `${recipe.outputFormat} (${recipe.outputCompression}) shards only (CSV/ZIP skipped above limit)`
                : `${recipe.outputFormat} (${recipe.outputCompression}) + CSV + ZIP bundle`}
            </span>
          </p>
        </div>

        {editable && (
          <RollButton
            variant="primary"
            size="lg"
            onClick={onApprove}
            disabled={approving}
            className="w-full sm:w-auto shrink-0"
          >
            {approving ? "Dispatching…" : "Approve & Run"}
          </RollButton>
        )}
      </div>

      {approveError && (
        <div
          role="alert"
          className="border-b border-ink bg-ink px-5 py-3 text-sm text-canvas sm:px-6"
        >
          {approveError}
        </div>
      )}

      {(advisorStatus || schemaCompatibility === "disjoint_tables") && (
        <div className="border-b border-border bg-surface-muted/70 px-5 py-3 text-xs sm:px-6 space-y-1.5">
          {schemaCompatibility === "disjoint_tables" && (
            <p className="text-ink">
              <span className="font-mono uppercase text-[10px] mr-2 border border-[var(--border-frame)] px-1.5 py-0.5">
                Per-Table ZIP Mode
              </span>
              Detected multiple independent table schemas — each table will be cleaned separately and exported inside your cleaned ZIP bundle without cross-table NULL padding.
            </p>
          )}
          {advisorStatus === "applied" && (
            <div className="flex flex-wrap items-center gap-2 text-ink">
              <Badge variant="accent">Pre-Execution Advisor · 0 Raw Rows</Badge>
              <span>
                {advisorNote ||
                  `AI Advisor reviewed baseline rules (${formatCount(advisorSuggestions?.length ?? 0)} refinement(s)).`}
              </span>
            </div>
          )}
          {(advisorStatus === "skipped_timeout_fallback" || advisorStatus === "skipped_error") && (
            <div className="flex flex-wrap items-center gap-2 text-ink-muted">
              <Badge variant="warning">Advisor Fallback</Badge>
              <span>
                {advisorNote ||
                  "AI Advisor unavailable (rate limited/timeout) — showing deterministic rules."}
              </span>
            </div>
          )}
        </div>
      )}

      {rules.length === 0 ? (
        <div className="px-6 py-10 text-center space-y-2">
          <p className="text-sm font-medium text-ink">
            No transformation rules recommended
          </p>
          <p className="text-xs text-ink-muted max-w-md mx-auto">
            Approving will still convert the dataset into verified Zstd-compressed
            Parquet and generate a SHA-256 lineage audit report.
          </p>
        </div>
      ) : (
        <div className="divide-y divide-border">
          {groupedPhases.map((section) => {
            const sectionEnabled = section.items.filter((r) => r.enabled).length;
            const renameItems =
              section.key === "phase2"
                ? section.items.filter((r) => r.op === "rename_column")
                : [];
            const nonRenameItems =
              section.key === "phase2" && renameItems.length > 1
                ? section.items.filter((r) => r.op !== "rename_column")
                : section.items;

            return (
              <section key={section.key} aria-label={section.title}>
                <div className="flex flex-wrap items-center justify-between gap-2 bg-surface-muted/45 px-5 py-3 sm:px-6">
                  <div>
                    <h3 className="text-xs font-medium uppercase tracking-wide text-ink">
                      {section.title}{" "}
                      <span className="ml-1 font-normal text-ink-muted tabular-nums">
                        ({formatCount(sectionEnabled)}/{formatCount(section.items.length)} enabled)
                      </span>
                    </h3>
                    <p className="text-xs text-ink-muted">{section.subtitle}</p>
                  </div>
                  {section.key === "phase4" && editable && (
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={approving}
                      onClick={() => setAllPhase4(!allPhase4Enabled)}
                      className="min-h-10 sm:min-h-8"
                    >
                      {allPhase4Enabled ? "Disable all Phase 4" : "Enable all Phase 4"}
                    </Button>
                  )}
                </div>

                {renameItems.length > 1 && (
                  <div className="border-b border-[var(--divider-soft)] px-5 py-3 sm:px-6">
                    <Collapsible open={renamesExpanded} onOpenChange={setRenamesExpanded}>
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <CollapsibleTrigger className="inline-flex min-h-9 sm:min-h-8 items-center gap-2 rounded-none text-xs font-medium text-ink hover:text-ink">
                          <ChevronDown
                            className={cn(
                              "h-3.5 w-3.5 text-ink-muted transition-transform",
                              !renamesExpanded && "-rotate-90",
                            )}
                            aria-hidden="true"
                          />
                          <span>
                            {renameItems.filter((r) => r.enabled).length}/{renameItems.length}{" "}
                            column header renames → snake_case
                          </span>
                        </CollapsibleTrigger>
                        {onStudyTopic && (
                          <button
                            type="button"
                            onClick={() => onStudyTopic("header_normalization")}
                            className="no-print inline-flex items-center gap-1 text-[11px] font-medium text-ink-muted hover:text-ink"
                          >
                            <BookOpen className="h-3 w-3" aria-hidden="true" />
                            Study
                          </button>
                        )}
                      </div>

                      {!renamesExpanded && (
                        <div className="mt-2.5 flex flex-wrap gap-1.5">
                          {renameItems.map((r) =>
                            r.op === "rename_column" ? (
                              <span
                                key={r.id}
                                className={cn(
                                  "inline-flex items-center gap-1 rounded-none border px-2 py-0.5 font-mono text-[11px]",
                                  r.enabled
                                    ? "border-border bg-canvas text-ink"
                                    : "border-dashed border-border text-ink-muted line-through",
                                )}
                              >
                                <span className="text-ink-muted">{r.column}</span>
                                <span aria-hidden="true">→</span>
                                <span className="text-ink">{r.newName}</span>
                              </span>
                            ) : null,
                          )}
                        </div>
                      )}

                      <CollapsibleContent className="mt-3 grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
                        {renameItems.map((r) =>
                          r.op === "rename_column" ? (
                            <div
                              key={r.id}
                              className="flex items-center justify-between gap-2 rounded-none border border-border bg-surface-solid px-3 py-2 text-xs"
                            >
                              <div className="min-w-0 font-mono truncate">
                                <span className="text-ink-muted">{r.column}</span>
                                <span className="mx-1 text-ink-muted">→</span>
                                <span className="text-ink">{r.newName}</span>
                              </div>
                              <Switch
                                checked={r.enabled}
                                disabled={!editable || approving}
                                aria-label={`Toggle rename for ${r.column}`}
                                onCheckedChange={(checked) =>
                                  updateRule(r.id, (prev) => ({
                                    ...prev,
                                    enabled: checked,
                                  }))
                                }
                              />
                            </div>
                          ) : null,
                        )}
                      </CollapsibleContent>
                    </Collapsible>
                  </div>
                )}

                <ul className="divide-y divide-border/70">
                  {nonRenameItems.map((rule) => {
                    const target = getRuleTargetLabel(rule);
                    const advisorAdjusted = (advisorSuggestions ?? []).some(
                      (s) =>
                        s.op === rule.op &&
                        (s.column == null || s.column === ("column" in rule ? rule.column : target)),
                    );
                    return (
                      <li
                        key={rule.id}
                        className={cn(
                          "px-5 py-4 sm:px-6 transition-opacity",
                          !rule.enabled && "opacity-60",
                        )}
                      >
                        <div className="flex flex-wrap items-start justify-between gap-4">
                          <div className="min-w-0 flex-1 space-y-2">
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="font-mono text-xs font-medium rounded-none bg-surface-muted px-2 py-0.5 text-ink">
                                {rule.op}
                              </span>
                              {target && (
                                <span className="font-mono text-xs text-ink">
                                  {target}
                                </span>
                              )}
                              <Badge variant="neutral">{rule.category}</Badge>
                              <Badge variant={severityVariant(rule.severity)}>
                                {rule.severity}
                              </Badge>
                              {advisorAdjusted && (
                                <Badge variant="accent">AI Advisor adjusted</Badge>
                              )}
                              {rule.estimatedRowsAffected !== null && (
                                <span className="text-xs text-ink-muted tabular-nums">
                                  ~{formatCount(rule.estimatedRowsAffected)} rows
                                </span>
                              )}
                              {onStudyTopic && (
                                <button
                                  type="button"
                                  onClick={() => onStudyTopic(mapOpToLearnTopicId(rule.op))}
                                  className="no-print inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] font-medium text-ink-muted hover:bg-surface-muted hover:text-ink"
                                >
                                  <BookOpen className="h-3 w-3" aria-hidden="true" />
                                  Study
                                </button>
                              )}
                            </div>

                            <p className="text-sm text-ink leading-relaxed max-w-3xl">
                              {rule.rationale}
                            </p>

                            {/* Rule-specific safe inline parameter editors */}
                            {rule.op === "mask_pii" && (
                              <div className="flex flex-wrap items-center gap-2.5 pt-1">
                                <label
                                  htmlFor={`pii-strategy-${rule.id}`}
                                  className="text-xs text-ink-muted"
                                >
                                  Masking strategy ({rule.piiType.replace(/_/g, " ")})
                                </label>
                                <select
                                  id={`pii-strategy-${rule.id}`}
                                  value={rule.strategy}
                                  disabled={!editable || !rule.enabled || approving}
                                  onChange={(e) => {
                                    const nextStrategy = e.target.value as typeof rule.strategy;
                                    updateRule(rule.id, (prev) =>
                                      prev.op === "mask_pii"
                                        ? { ...prev, strategy: nextStrategy }
                                        : prev,
                                    );
                                  }}
                                  className="min-h-11 sm:min-h-8 rounded-none border border-border-strong bg-surface-solid px-2.5 text-xs text-ink focus:border-accent focus:outline-none disabled:opacity-60"
                                >
                                  {PII_STRATEGIES.map((s) => (
                                    <option key={s.value} value={s.value}>
                                      {s.label}
                                    </option>
                                  ))}
                                </select>
                              </div>
                            )}

                            {rule.op === "impute_missing" && (
                              <div className="flex flex-wrap items-center gap-2.5 pt-1">
                                <label
                                  htmlFor={`impute-strategy-${rule.id}`}
                                  className="text-xs text-ink-muted"
                                >
                                  Imputation strategy
                                </label>
                                <select
                                  id={`impute-strategy-${rule.id}`}
                                  value={rule.strategy}
                                  disabled={!editable || !rule.enabled || approving}
                                  onChange={(e) => {
                                    const nextStrategy = e.target.value as typeof rule.strategy;
                                    updateRule(rule.id, (prev) =>
                                      prev.op === "impute_missing"
                                        ? { ...prev, strategy: nextStrategy }
                                        : prev,
                                    );
                                  }}
                                  className="min-h-11 sm:min-h-8 rounded-none border border-border-strong bg-surface-solid px-2.5 text-xs text-ink focus:border-accent focus:outline-none disabled:opacity-60"
                                >
                                  {IMPUTE_STRATEGIES.map((s) => (
                                    <option key={s.value} value={s.value}>
                                      {s.label}
                                    </option>
                                  ))}
                                </select>
                                {rule.groupBy && (
                                  <span className="text-xs text-ink-muted">
                                    Group by: <span className="font-mono text-ink">{rule.groupBy}</span>
                                  </span>
                                )}
                                {rule.constantValue !== undefined && (
                                  <span className="text-xs text-ink-muted">
                                    Fill value: <span className="font-mono text-ink">{String(rule.constantValue)}</span>
                                  </span>
                                )}
                              </div>
                            )}

                            {rule.op === "resolve_invalid_values" && (
                              <div className="flex flex-wrap items-center gap-2.5 pt-1">
                                <span className="text-xs text-ink-muted">
                                  Constraint:{" "}
                                  <span className="font-mono text-ink">{rule.constraint}</span>
                                </span>
                                <label
                                  htmlFor={`invalid-action-${rule.id}`}
                                  className="text-xs text-ink-muted"
                                >
                                  Action
                                </label>
                                <select
                                  id={`invalid-action-${rule.id}`}
                                  value={rule.action}
                                  disabled={!editable || !rule.enabled || approving}
                                  onChange={(e) => {
                                    const nextAction = e.target.value as typeof rule.action;
                                    updateRule(rule.id, (prev) =>
                                      prev.op === "resolve_invalid_values"
                                        ? { ...prev, action: nextAction }
                                        : prev,
                                    );
                                  }}
                                  className="min-h-11 sm:min-h-8 rounded-none border border-border-strong bg-surface-solid px-2.5 text-xs text-ink focus:border-accent focus:outline-none disabled:opacity-60"
                                >
                                  {INVALID_ACTIONS.map((s) => (
                                    <option key={s.value} value={s.value}>
                                      {s.label}
                                    </option>
                                  ))}
                                </select>
                              </div>
                            )}

                            {rule.op === "scale_numeric" && (
                              <div className="flex flex-wrap items-center gap-2.5 pt-1">
                                <label
                                  htmlFor={`scale-method-${rule.id}`}
                                  className="text-xs text-ink-muted"
                                >
                                  Scaling method
                                </label>
                                <select
                                  id={`scale-method-${rule.id}`}
                                  value={rule.method}
                                  disabled={!editable || !rule.enabled || approving}
                                  onChange={(e) => {
                                    const nextMethod = e.target.value as typeof rule.method;
                                    updateRule(rule.id, (prev) =>
                                      prev.op === "scale_numeric"
                                        ? { ...prev, method: nextMethod }
                                        : prev,
                                    );
                                  }}
                                  className="min-h-11 sm:min-h-8 rounded-none border border-border-strong bg-surface-solid px-2.5 text-xs text-ink focus:border-accent focus:outline-none disabled:opacity-60"
                                >
                                  {SCALE_METHODS.map((s) => (
                                    <option key={s.value} value={s.value}>
                                      {s.label}
                                    </option>
                                  ))}
                                </select>
                              </div>
                            )}

                            {rule.op === "bin_numeric" && (
                              <div className="flex flex-wrap items-center gap-2.5 pt-1">
                                <label
                                  htmlFor={`bin-strategy-${rule.id}`}
                                  className="text-xs text-ink-muted"
                                >
                                  Binning
                                </label>
                                <select
                                  id={`bin-strategy-${rule.id}`}
                                  value={rule.strategy}
                                  disabled={!editable || !rule.enabled || approving}
                                  onChange={(e) => {
                                    const nextStrategy = e.target.value as typeof rule.strategy;
                                    updateRule(rule.id, (prev) =>
                                      prev.op === "bin_numeric"
                                        ? { ...prev, strategy: nextStrategy }
                                        : prev,
                                    );
                                  }}
                                  className="min-h-11 sm:min-h-8 rounded-none border border-border-strong bg-surface-solid px-2.5 text-xs text-ink focus:border-accent focus:outline-none disabled:opacity-60"
                                >
                                  {BIN_STRATEGIES.map((s) => (
                                    <option key={s.value} value={s.value}>
                                      {s.label}
                                    </option>
                                  ))}
                                </select>
                                <select
                                  aria-label={`Bin count for ${rule.column}`}
                                  value={String(rule.bins)}
                                  disabled={!editable || !rule.enabled || approving}
                                  onChange={(e) => {
                                    const bins = Number(e.target.value);
                                    if (!Number.isInteger(bins)) return;
                                    updateRule(rule.id, (prev) =>
                                      prev.op === "bin_numeric" ? { ...prev, bins } : prev,
                                    );
                                  }}
                                  className="min-h-11 sm:min-h-8 rounded-none border border-border-strong bg-surface-solid px-2.5 text-xs text-ink tabular-nums focus:border-accent focus:outline-none disabled:opacity-60"
                                >
                                  {[3, 4, 5].map((n) => (
                                    <option key={n} value={String(n)}>
                                      {n} bins
                                    </option>
                                  ))}
                                </select>
                              </div>
                            )}

                            {rule.op === "encode_onehot" && (
                              <p className="text-xs text-ink-muted tabular-nums">
                                Max categories:{" "}
                                <span className="font-mono text-ink">{rule.maxCategories}</span>
                              </p>
                            )}

                            {(rule.op === "clip_outliers_iqr" ||
                              rule.op === "filter_outlier_iqr") && (
                              <div className="flex flex-wrap items-center gap-2.5 pt-1">
                                <label
                                  htmlFor={`iqr-mult-${rule.id}`}
                                  className="text-xs text-ink-muted"
                                >
                                  IQR fence multiplier
                                </label>
                                <select
                                  id={`iqr-mult-${rule.id}`}
                                  value={String(rule.multiplier)}
                                  disabled={!editable || !rule.enabled || approving}
                                  onChange={(e) => {
                                    const mult = Number(e.target.value);
                                    if (!Number.isFinite(mult)) return;
                                    updateRule(rule.id, (prev) =>
                                      prev.op === "clip_outliers_iqr" ||
                                      prev.op === "filter_outlier_iqr"
                                        ? { ...prev, multiplier: mult }
                                        : prev,
                                    );
                                  }}
                                  className="min-h-11 sm:min-h-8 rounded-none border border-border-strong bg-surface-solid px-2.5 text-xs text-ink tabular-nums focus:border-accent focus:outline-none disabled:opacity-60"
                                >
                                  {Array.from(
                                    new Set<number>([...IQR_MULTIPLIERS, rule.multiplier]),
                                  )
                                    .sort((a, b) => a - b)
                                    .map((m) => (
                                      <option key={m} value={String(m)}>
                                        {m.toFixed(1)}× IQR
                                      </option>
                                    ))}
                                </select>
                              </div>
                            )}

                            {rule.op === "normalize_disguised_nulls" && (
                              <p className="text-xs text-ink-muted">
                                Tokens:{" "}
                                <span className="font-mono text-ink">
                                  {rule.tokens
                                    .map((t) => (t === "" ? '""' : `"${t}"`))
                                    .join(", ")}
                                </span>
                              </p>
                            )}

                            {rule.op === "cast_type" && (
                              <p className="text-xs text-ink-muted">
                                Target type:{" "}
                                <span className="font-mono text-ink">
                                  {rule.targetType}
                                </span>
                              </p>
                            )}

                            {rule.op === "rename_column" && (
                              <p className="text-xs text-ink-muted">
                                Rename to:{" "}
                                <span className="font-mono text-ink">
                                  {rule.newName}
                                </span>
                              </p>
                            )}

                            {rule.op === "deduplicate_by_keys" && (
                              <p className="text-xs text-ink-muted">
                                Keep <span className="font-mono text-ink">{rule.keep}</span>
                                {rule.orderBy ? (
                                  <>
                                    {" "}ordered by{" "}
                                    <span className="font-mono text-ink">{rule.orderBy}</span>
                                  </>
                                ) : null}
                              </p>
                            )}
                          </div>

                          <div className="flex items-center gap-2 shrink-0">
                            <span className="text-xs text-ink-muted">
                              {rule.enabled ? "Enabled" : "Skipped"}
                            </span>
                            <Switch
                              checked={rule.enabled}
                              disabled={!editable || approving}
                              aria-label={`${rule.enabled ? "Disable" : "Enable"} rule ${rule.op}`}
                              onCheckedChange={(checked) =>
                                updateRule(rule.id, (prev) => ({
                                  ...prev,
                                  enabled: checked,
                                }))
                              }
                            />
                          </div>
                        </div>
                      </li>
                    );
                  })}
                </ul>
              </section>
            );
          })}
        </div>
      )}
    </Card>
  );
}
