import type { CleaningRecipe, CleaningRule, RecipeSource } from "@qanalysis/contracts";
import { Lock, Play, ShieldCheck } from "lucide-react";
import { formatCount } from "../lib/format";
import { cn } from "../lib/utils";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Card } from "./ui/card";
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
}

const PII_STRATEGIES = [
  { value: "hash_sha256_salted", label: "Salted SHA-256 hash" },
  { value: "redact_static", label: "Static redaction ([REDACTED])" },
  { value: "mask_partial", label: "Partial mask" },
  { value: "nullify", label: "Nullify values" },
] as const;

const IQR_MULTIPLIERS = [1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 5.0] as const;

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

function getRuleTarget(rule: CleaningRule): string | null {
  if ("column" in rule) return rule.column;
  if (rule.op === "deduplicate_by_keys") return rule.keys.join(", ");
  if (rule.op === "drop_exact_duplicates") {
    return rule.columns.length > 0 ? rule.columns.join(", ") : "all columns";
  }
  return null;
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
}: RecipeReviewPanelProps) {
  const enabledCount = rules.filter((r) => r.enabled).length;

  const updateRule = (ruleId: string, updater: (rule: CleaningRule) => CleaningRule) => {
    onChangeRules(rules.map((r) => (r.id === ruleId ? updater(r) : r)));
  };

  return (
    <Card className="overflow-hidden">
      <div className="flex flex-wrap items-start justify-between gap-4 border-b border-border px-5 py-4 sm:px-6">
        <div className="space-y-1.5 max-w-2xl">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-lg font-semibold tracking-tight text-ink">
              Cleaning recipe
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
            {recipe.summary}
          </p>
          <p className="text-xs text-ink-muted tabular-nums">
            {sourceLabel(source)}
            {llmModel ? ` (${llmModel})` : ""} · {formatCount(enabledCount)} of{" "}
            {formatCount(rules.length)} rules enabled · Output:{" "}
            <span className="font-mono">
              {recipe.outputFormat} ({recipe.outputCompression})
            </span>
          </p>
        </div>

        {editable && (
          <Button
            size="lg"
            onClick={onApprove}
            disabled={approving}
            className="w-full sm:w-auto shrink-0"
          >
            <Play className="h-4 w-4" aria-hidden="true" />
            {approving ? "Dispatching…" : "Approve & Execute Cleaning"}
          </Button>
        )}
      </div>

      {approveError && (
        <div
          role="alert"
          className="border-b border-danger/20 bg-danger-soft px-5 py-3 text-sm text-danger-text sm:px-6"
        >
          {approveError}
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
        <ul className="divide-y divide-border/70">
          {rules.map((rule) => {
            const target = getRuleTarget(rule);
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
                      <span className="font-mono text-xs font-medium rounded-md bg-surface-muted px-2 py-0.5 text-ink">
                        {rule.op}
                      </span>
                      {target && (
                        <span className="font-mono text-xs text-accent-text">
                          {target}
                        </span>
                      )}
                      <Badge variant="neutral">{rule.category}</Badge>
                      <Badge variant={severityVariant(rule.severity)}>
                        {rule.severity}
                      </Badge>
                      {rule.estimatedRowsAffected !== null && (
                        <span className="text-xs text-ink-muted tabular-nums">
                          ~{formatCount(rule.estimatedRowsAffected)} rows
                        </span>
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
                          className="min-h-10 sm:min-h-8 rounded-lg border border-border-strong bg-surface-solid px-2.5 text-xs text-ink focus:border-accent focus:outline-none disabled:opacity-60"
                        >
                          {PII_STRATEGIES.map((s) => (
                            <option key={s.value} value={s.value}>
                              {s.label}
                            </option>
                          ))}
                        </select>
                      </div>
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
                          className="min-h-10 sm:min-h-8 rounded-lg border border-border-strong bg-surface-solid px-2.5 text-xs text-ink tabular-nums focus:border-accent focus:outline-none disabled:opacity-60"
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
      )}
    </Card>
  );
}
