import type { CleaningRule } from "@qanalysis/contracts";
import { suggestSnakeHeader } from "./browserPreview";

export type AnalysisGoal =
  | "bi_dashboard"
  | "ml_modeling"
  | "strict_privacy"
  | "quick_hygiene";

export type OutlierPreference = "flag_only" | "clip_iqr";

export interface PreflightPreferences {
  goal: AnalysisGoal;
  outlierPolicy: OutlierPreference;
  columnRenames: Record<string, string>;
  excludedColumns?: string[];
  savedAt: string;
}

const STORAGE_PREFIX = "qanalysis:preflight:";
const SAFE_COL_RE = /^[A-Za-z_][A-Za-z0-9_.\- /]{0,127}$/;

export function isValidSafeColumnName(name: string): boolean {
  const trimmed = name.trim();
  if (!trimmed || trimmed.length > 128) return false;
  if (trimmed.includes("--") || trimmed.includes("/*") || trimmed.includes("*/") || trimmed.includes(";")) {
    return false;
  }
  return SAFE_COL_RE.test(trimmed);
}

export function savePreflightPreferences(jobId: string, prefs: PreflightPreferences): void {
  try {
    sessionStorage.setItem(`${STORAGE_PREFIX}${jobId}`, JSON.stringify(prefs));
  } catch {
    // sessionStorage unavailable (private browsing); keep in-memory state only.
  }
}

export function loadPreflightPreferences(jobId: string): PreflightPreferences | null {
  try {
    const raw = sessionStorage.getItem(`${STORAGE_PREFIX}${jobId}`);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<PreflightPreferences>;
    if (!parsed.goal) return null;
    return {
      goal: parsed.goal,
      outlierPolicy: parsed.outlierPolicy === "clip_iqr" ? "clip_iqr" : "flag_only",
      columnRenames:
        parsed.columnRenames && typeof parsed.columnRenames === "object"
          ? parsed.columnRenames
          : {},
      savedAt: typeof parsed.savedAt === "string" ? parsed.savedAt : new Date().toISOString(),
    };
  } catch {
    return null;
  }
}

export function saveLastGoal(goal: AnalysisGoal): void {
  try {
    localStorage.setItem("qanalysis:last_goal", goal);
  } catch {
    // ignore
  }
}

export function loadLastGoal(): AnalysisGoal {
  try {
    const raw = localStorage.getItem("qanalysis:last_goal");
    if (
      raw === "bi_dashboard" ||
      raw === "ml_modeling" ||
      raw === "strict_privacy" ||
      raw === "quick_hygiene"
    ) {
      return raw;
    }
  } catch {
    // ignore
  }
  return "bi_dashboard";
}

/**
 * Deterministically applies pre-flight user goal/outlier/rename choices onto the
 * existing AWS-synthesized CleaningRule[] right before Review approval.
 * ZERO backend changes required — uses POST /api/jobs/:id/recipe/approve as-is.
 */
export function applyPreflightPresetsToRules(
  rules: CleaningRule[],
  prefs: PreflightPreferences,
): CleaningRule[] {
  const renameLookup = new Map<string, string>();
  Object.entries(prefs.columnRenames).forEach(([orig, desired], idx) => {
    const clean = desired.trim();
    if (!clean || !isValidSafeColumnName(clean)) return;
    renameLookup.set(orig.trim().toLowerCase(), clean);
    renameLookup.set(suggestSnakeHeader(orig, idx), clean);
  });

  const usedNewNames = new Set<string>();
  return rules.map((rule) => {
    let next: CleaningRule = { ...rule };

    // 1. Apply goal preset
    if (next.op === "scale_numeric" || next.op === "bin_numeric" || next.op === "encode_onehot") {
      next = { ...next, enabled: prefs.goal === "ml_modeling" };
    } else if (next.op === "clip_outliers_iqr") {
      next = { ...next, enabled: prefs.outlierPolicy === "clip_iqr" };
    } else if (next.op === "mask_pii" && prefs.goal === "strict_privacy") {
      next = { ...next, enabled: true, strategy: "hash_sha256_salted" };
    } else if (next.op === "impute_missing" && (prefs.goal === "strict_privacy" || prefs.goal === "quick_hygiene")) {
      next = { ...next, enabled: false };
    }

    // 2. Apply user column renames safely onto existing rename_column rules (unique names only)
    if (next.op === "rename_column") {
      const candidate =
        renameLookup.get(next.column.trim().toLowerCase()) ??
        renameLookup.get(next.newName.trim().toLowerCase());
      if (candidate && isValidSafeColumnName(candidate) && !usedNewNames.has(candidate)) {
        usedNewNames.add(candidate);
        next = { ...next, newName: candidate };
      } else {
        usedNewNames.add(next.newName);
      }
    }

    return next;
  });
}
