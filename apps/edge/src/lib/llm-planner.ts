import {
  AllowedCastTypeSchema,
  CleaningRecipeSchema,
  DatasetFingerprintSchema,
  FORBIDDEN_LLM_PAYLOAD_KEYS,
  WHITELISTED_CLEANING_OPS,
  type CleaningRecipe,
  type CleaningRule,
  type DatasetFingerprint,
  type PiiType,
  type RecipeSource,
} from "@qanalysis/contracts";
import type { Env } from "../env.js";
import { parseBoundedInt, resolveLlmProvider } from "./config.js";
import { logJson } from "./http.js";

const textEncoder = new TextEncoder();

export const DEFAULT_MAX_FINGERPRINT_BYTES = 24_000;
export const DEFAULT_MAX_OUTPUT_TOKENS = 2048;
const LLM_REQUEST_TIMEOUT_MS = 20_000;

export class LlmPrivacyViolationError extends Error {
  readonly code = "LLM_PRIVACY_VIOLATION";

  constructor(message: string) {
    super(message);
    this.name = "LlmPrivacyViolationError";
  }
}

export class LlmPayloadSizeError extends Error {
  readonly code = "LLM_PAYLOAD_TOO_LARGE";

  constructor(message: string) {
    super(message);
    this.name = "LlmPayloadSizeError";
  }
}

/**
 * Cache-friendly static system prompt.
 * Never interpolate job IDs, timestamps, or dataset fields into this prompt so
 * providers with prompt caching can reuse the exact prefix across every request.
 */
export const LLM_SYSTEM_PROMPT = `You are QAnalysis Pass 2 Rule Planner.
You receive ONLY aggregate statistical metadata (no raw rows, no sample values, no PII literals).
Output ONLY a single JSON object matching the CleaningRecipe schema v1.0. No markdown fences, no commentary, no raw SQL.

Allowed rule "op" values (strict whitelist, 13 operations):
1. "trim_whitespace": { id, op, column, enabled, rationale, severity, estimatedRowsAffected, category: "hygiene" }
2. "normalize_disguised_nulls": { ..., op, column, tokens: string[], category: "hygiene" }
3. "cast_type": { ..., op, column, targetType: "DOUBLE"|"BIGINT"|"BOOLEAN"|"DATE"|"TIMESTAMP"|"VARCHAR", category: "schema" }
4. "standardize_case": { ..., op, column, caseMode: "lower"|"upper"|"title", category: "hygiene" }
5. "normalize_date_format": { ..., op, column, inputFormats: string[], category: "schema" }
6. "impute_missing": { ..., op, column, strategy: "median"|"mean"|"constant"|"drop_row", constantValue?, category: "hygiene" }
7. "clip_outliers_iqr": { ..., op, column, multiplier: 1.5..5.0, category: "outliers" }
8. "filter_outlier_iqr": { ..., op, column, multiplier: 1.5..5.0, category: "outliers" }
9. "drop_exact_duplicates": { ..., op, columns: string[], category: "deduplication" }
10. "deduplicate_by_keys": { ..., op, keys: string[], orderBy?, keep: "first"|"last", category: "deduplication" }
11. "mask_pii": { ..., op, column, piiType, strategy: "hash_sha256_salted"|"redact_static"|"mask_partial"|"nullify", category: "privacy" }
12. "drop_column": { ..., op, column, category: "schema" }
13. "rename_column": { ..., op, column, newName, category: "schema" }

Top-level JSON structure:
{
  "schemaVersion": "1.0",
  "jobId": "<exact jobId from fingerprint>",
  "summary": "<concise 1-2 sentence explanation>",
  "rules": [ ...max 120 rules... ],
  "outputCompression": "zstd",
  "outputFormat": "parquet",
  "safetyGuarantee": { "containsRawSql": false, "whitelistedOpsOnly": true }
}

Strict constraints:
- Reference ONLY column names present in fingerprint.columns (or created by an earlier rename_column rule).
- Never emit raw SQL, SQL expressions, code blocks, or non-whitelisted ops.
- Always mask columns that have piiSignals using mask_pii before any casting or deduplication.
- Prefer non-destructive hygiene rules (trim_whitespace, normalize_disguised_nulls, clip_outliers_iqr, hash_sha256_salted) unless signals clearly warrant stronger action.
- Each rule id must match /^[a-zA-Z0-9_-]+$/ and be unique.`.trim();

export function estimateTokenCount(text: string): number {
  const bytes = textEncoder.encode(text).byteLength;
  return Math.ceil(bytes / 4);
}

function assertNoForbiddenKeys(value: unknown, path: string, seen: WeakSet<object>, depth: number): void {
  if (depth > 20) {
    throw new LlmPrivacyViolationError("Payload nesting exceeds maximum allowed depth");
  }
  if (value === null || typeof value !== "object") {
    return;
  }
  const obj = value as object;
  if (seen.has(obj)) {
    throw new LlmPrivacyViolationError("Circular references are forbidden in LLM payloads");
  }
  seen.add(obj);
  try {
    if (Array.isArray(obj)) {
      for (let i = 0; i < obj.length; i += 1) {
        assertNoForbiddenKeys(obj[i], `${path}[${i}]`, seen, depth + 1);
      }
      return;
    }
    const record = obj as Record<string, unknown>;
    for (const key of Object.keys(record)) {
      if (FORBIDDEN_LLM_PAYLOAD_KEYS.has(key)) {
        throw new LlmPrivacyViolationError(
          `Forbidden key "${key}" detected at ${path}.${key}; raw rows and sample values must never be sent to an LLM`,
        );
      }
      assertNoForbiddenKeys(record[key], `${path}.${key}`, seen, depth + 1);
    }
  } finally {
    seen.delete(obj);
  }
}

export interface SanitizedFingerprintPayload {
  fingerprint: DatasetFingerprint;
  serialized: string;
  byteSize: number;
  estimatedPromptTokens: number;
}

/**
 * Security boundary enforced before ANY LLM API call:
 * 1. Recursively rejects all forbidden raw-row/sample/PII keys.
 * 2. Validates strictly against DatasetFingerprintSchema (.strict()).
 * 3. Asserts privacyGuarantee flags are all false.
 * 4. Enforces hard UTF-8 byte cap (default 24,000 bytes).
 */
export function sanitizeAndVerifyFingerprintForLlm(
  rawFingerprint: unknown,
  maxBytes = DEFAULT_MAX_FINGERPRINT_BYTES,
): SanitizedFingerprintPayload {
  assertNoForbiddenKeys(rawFingerprint, "fingerprint", new WeakSet<object>(), 0);

  const parsed = DatasetFingerprintSchema.safeParse(rawFingerprint);
  if (!parsed.success) {
    const firstIssue = parsed.error.issues[0];
    throw new LlmPrivacyViolationError(
      `Fingerprint failed strict privacy schema validation: ${firstIssue?.path.join(".") ?? "root"} ${firstIssue?.message ?? "invalid"}`,
    );
  }

  const fingerprint = parsed.data;
  if (
    fingerprint.privacyGuarantee.containsRawRows !== false ||
    fingerprint.privacyGuarantee.containsSampleValues !== false ||
    fingerprint.privacyGuarantee.containsPiiLiterals !== false
  ) {
    throw new LlmPrivacyViolationError(
      "Fingerprint privacyGuarantee must assert zero raw rows, sample values, and PII literals",
    );
  }

  const serialized = JSON.stringify(fingerprint);
  const byteSize = textEncoder.encode(serialized).byteLength;
  if (byteSize > maxBytes) {
    throw new LlmPayloadSizeError(
      `Serialized fingerprint (${byteSize} bytes) exceeds maximum allowed LLM budget (${maxBytes} bytes)`,
    );
  }

  return {
    fingerprint,
    serialized,
    byteSize,
    estimatedPromptTokens: estimateTokenCount(LLM_SYSTEM_PROMPT) + estimateTokenCount(serialized),
  };
}

export interface RecipeValidationResult {
  valid: boolean;
  errors: string[];
}

export function validateRecipeAgainstFingerprint(
  recipe: CleaningRecipe,
  fingerprint: DatasetFingerprint,
): RecipeValidationResult {
  const errors: string[] = [];

  if (recipe.jobId !== fingerprint.jobId) {
    errors.push(`Recipe jobId "${recipe.jobId}" does not match fingerprint jobId "${fingerprint.jobId}"`);
  }
  if (recipe.safetyGuarantee.containsRawSql !== false || recipe.safetyGuarantee.whitelistedOpsOnly !== true) {
    errors.push("Recipe safetyGuarantee must enforce containsRawSql=false and whitelistedOpsOnly=true");
  }

  const liveColumns = new Set<string>(fingerprint.columns.map((col) => col.name));
  const seenRuleIds = new Set<string>();

  for (let i = 0; i < recipe.rules.length; i += 1) {
    const rule = recipe.rules[i];
    if (!rule) continue;

    if (!WHITELISTED_CLEANING_OPS.has(rule.op)) {
      errors.push(`Rule ${i} uses non-whitelisted op "${rule.op}"`);
      continue;
    }
    if (seenRuleIds.has(rule.id)) {
      errors.push(`Duplicate rule id "${rule.id}"`);
    }
    seenRuleIds.add(rule.id);

    switch (rule.op) {
      case "drop_exact_duplicates": {
        for (const col of rule.columns) {
          if (!liveColumns.has(col)) {
            errors.push(`Rule "${rule.id}" (${rule.op}) references unknown column "${col}"`);
          }
        }
        break;
      }
      case "deduplicate_by_keys": {
        for (const key of rule.keys) {
          if (!liveColumns.has(key)) {
            errors.push(`Rule "${rule.id}" (${rule.op}) references unknown key column "${key}"`);
          }
        }
        if (rule.orderBy && !liveColumns.has(rule.orderBy)) {
          errors.push(`Rule "${rule.id}" (${rule.op}) references unknown orderBy column "${rule.orderBy}"`);
        }
        break;
      }
      case "rename_column": {
        if (!liveColumns.has(rule.column)) {
          errors.push(`Rule "${rule.id}" (rename_column) references unknown column "${rule.column}"`);
        } else if (rule.newName !== rule.column && liveColumns.has(rule.newName)) {
          errors.push(`Rule "${rule.id}" (rename_column) target "${rule.newName}" already exists`);
        } else if (rule.enabled) {
          liveColumns.delete(rule.column);
          liveColumns.add(rule.newName);
        }
        break;
      }
      case "drop_column": {
        if (!liveColumns.has(rule.column)) {
          errors.push(`Rule "${rule.id}" (drop_column) references unknown column "${rule.column}"`);
        } else if (rule.enabled) {
          liveColumns.delete(rule.column);
        }
        break;
      }
      default: {
        if (!liveColumns.has(rule.column)) {
          errors.push(`Rule "${rule.id}" (${rule.op}) references unknown column "${rule.column}"`);
        }
        break;
      }
    }
  }

  return { valid: errors.length === 0, errors };
}

function mapSuggestedCastType(rawType: string | null): "DOUBLE" | "BIGINT" | "BOOLEAN" | "DATE" | "TIMESTAMP" | "VARCHAR" | null {
  if (!rawType) return null;
  const upper = rawType.trim().toUpperCase();
  const direct = AllowedCastTypeSchema.safeParse(upper);
  if (direct.success) return direct.data;
  if (upper.includes("INT")) return "BIGINT";
  if (upper.includes("DOUBLE") || upper.includes("FLOAT") || upper.includes("DECIMAL") || upper.includes("NUMERIC")) {
    return "DOUBLE";
  }
  if (upper.includes("BOOL")) return "BOOLEAN";
  if (upper.includes("TIMESTAMP") || upper.includes("DATETIME")) return "TIMESTAMP";
  if (upper.includes("DATE")) return "DATE";
  if (upper.includes("CHAR") || upper.includes("TEXT") || upper.includes("STRING")) return "VARCHAR";
  return null;
}

function choosePiiStrategy(piiType: PiiType): "hash_sha256_salted" | "redact_static" {
  if (piiType === "credit_card" || piiType === "api_key") {
    return "redact_static";
  }
  return "hash_sha256_salted";
}

function confidenceRank(confidence: "low" | "medium" | "high"): number {
  if (confidence === "high") return 3;
  if (confidence === "medium") return 2;
  return 1;
}

export function buildDeterministicFallbackRecipe(fingerprint: DatasetFingerprint): CleaningRecipe {
  const rules: CleaningRule[] = [];
  let seq = 1;
  const nextId = (): string => `rule-${String(seq++).padStart(3, "0")}`;

  const pushRule = (rule: CleaningRule): void => {
    if (rules.length < 120) {
      rules.push(rule);
    }
  };

  for (const col of fingerprint.columns) {
    const hasPii = col.piiSignals.length > 0;

    if (hasPii) {
      const topSignal = [...col.piiSignals].sort(
        (a, b) => confidenceRank(b.confidence) - confidenceRank(a.confidence) || b.matchCount - a.matchCount,
      )[0];
      if (topSignal) {
        pushRule({
          id: nextId(),
          op: "mask_pii",
          column: col.name,
          piiType: topSignal.piiType,
          strategy: choosePiiStrategy(topSignal.piiType),
          enabled: true,
          severity: "critical",
          category: "privacy",
          estimatedRowsAffected: topSignal.matchCount,
          rationale: `Detected ${topSignal.piiType} signals (${(topSignal.matchRate * 100).toFixed(1)}% match rate); applying privacy-preserving masking.`,
        });
      }
    }

    if (col.disguisedNullCount > 0 && col.disguisedNullTokens.length > 0) {
      const tokens = [...new Set(col.disguisedNullTokens.map((entry) => entry.token))];
      pushRule({
        id: nextId(),
        op: "normalize_disguised_nulls",
        column: col.name,
        tokens,
        enabled: true,
        severity: "medium",
        category: "hygiene",
        estimatedRowsAffected: col.disguisedNullCount,
        rationale: `Found ${col.disguisedNullCount} disguised null token(s); converting sentinel strings to true NULL values.`,
      });
    }

    if (col.whitespaceIssueCount > 0) {
      pushRule({
        id: nextId(),
        op: "trim_whitespace",
        column: col.name,
        enabled: true,
        severity: "low",
        category: "hygiene",
        estimatedRowsAffected: col.whitespaceIssueCount,
        rationale: `Found ${col.whitespaceIssueCount} value(s) with leading or trailing whitespace.`,
      });
    }

    if (
      !hasPii &&
      col.mixedCaseLikelihood &&
      col.cardinalityRatio > 0 &&
      col.cardinalityRatio <= 0.85 &&
      col.inferredType.toUpperCase().includes("CHAR")
    ) {
      pushRule({
        id: nextId(),
        op: "standardize_case",
        column: col.name,
        caseMode: "lower",
        enabled: true,
        severity: "low",
        category: "hygiene",
        estimatedRowsAffected: null,
        rationale: `Low-cardinality text column shows mixed casing; lowercasing prevents split category counts.`,
      });
    }

    if (!hasPii && col.suggestedType && col.suggestedType.toUpperCase() !== col.inferredType.toUpperCase()) {
      const targetType = mapSuggestedCastType(col.suggestedType);
      if (targetType && targetType !== col.inferredType.toUpperCase()) {
        pushRule({
          id: nextId(),
          op: "cast_type",
          column: col.name,
          targetType,
          enabled: true,
          severity: "medium",
          category: "schema",
          estimatedRowsAffected: null,
          rationale: `Column inferred as ${col.inferredType} appears compatible with canonical type ${targetType}.`,
        });
      }
    }

    if (!hasPii && col.numericStats && col.numericStats.iqrOutlierCount > 0) {
      pushRule({
        id: nextId(),
        op: "clip_outliers_iqr",
        column: col.name,
        multiplier: 1.5,
        enabled: true,
        severity: col.numericStats.iqrOutlierRate > 0.05 ? "high" : "medium",
        category: "outliers",
        estimatedRowsAffected: col.numericStats.iqrOutlierCount,
        rationale: `Detected ${col.numericStats.iqrOutlierCount} numeric IQR outlier(s); winsorizing to preserve row volume.`,
      });
    }
  }

  if (fingerprint.exactDuplicateRowCount > 0) {
    pushRule({
      id: nextId(),
      op: "drop_exact_duplicates",
      columns: [],
      enabled: true,
      severity: fingerprint.exactDuplicateRate > 0.05 ? "high" : "medium",
      category: "deduplication",
      estimatedRowsAffected: fingerprint.exactDuplicateRowCount,
      rationale: `Detected ${fingerprint.exactDuplicateRowCount} exact duplicate row(s) (${(fingerprint.exactDuplicateRate * 100).toFixed(1)}%).`,
    });
  }

  const summary =
    rules.length === 0
      ? "Dataset passed Pass 1 statistical checks with no automated hygiene, schema, outlier, or PII rules required."
      : `Generated ${rules.length} deterministic cleaning rule(s) covering detected privacy, hygiene, schema, outlier, and deduplication signals.`;

  return CleaningRecipeSchema.parse({
    schemaVersion: "1.0",
    jobId: fingerprint.jobId,
    summary,
    rules,
    outputCompression: "zstd",
    outputFormat: "parquet",
    safetyGuarantee: {
      containsRawSql: false,
      whitelistedOpsOnly: true,
    },
  });
}

function stripOptionalCodeFence(rawText: string): string {
  const trimmed = rawText.trim();
  const match = /^```(?:json)?\s*([\s\S]*?)\s*```$/i.exec(trimmed);
  return match?.[1] ? match[1].trim() : trimmed;
}

function containsDisallowedSqlKeys(value: unknown, seen: WeakSet<object>): boolean {
  if (value === null || typeof value !== "object") return false;
  const obj = value as object;
  if (seen.has(obj)) return false;
  seen.add(obj);
  try {
    if (Array.isArray(obj)) {
      return obj.some((item) => containsDisallowedSqlKeys(item, seen));
    }
    const record = obj as Record<string, unknown>;
    for (const key of Object.keys(record)) {
      const lower = key.toLowerCase();
      if (lower === "sql" || lower === "rawsql" || lower === "query" || lower === "expression") {
        return true;
      }
      if (containsDisallowedSqlKeys(record[key], seen)) {
        return true;
      }
    }
    return false;
  } finally {
    seen.delete(obj);
  }
}

export interface PlanRecipeResult {
  recipe: CleaningRecipe;
  source: RecipeSource;
  llmModel: string | null;
  promptTokens: number;
  completionTokens: number;
  fingerprintBytes: number;
  fallbackReason?: string;
}

interface ProviderCallResult {
  rawContent: string;
  promptTokens: number;
  completionTokens: number;
}

async function callOpenAiCompatibleProvider(params: {
  endpointUrl: string;
  apiKey: string;
  model: string;
  userPayload: string;
  maxOutputTokens: number;
  fetchImpl: typeof fetch;
}): Promise<ProviderCallResult> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), LLM_REQUEST_TIMEOUT_MS);
  try {
    const response = await params.fetchImpl(params.endpointUrl, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${params.apiKey}`,
      },
      body: JSON.stringify({
        model: params.model,
        temperature: 0,
        max_tokens: params.maxOutputTokens,
        response_format: { type: "json_object" },
        messages: [
          { role: "system", content: LLM_SYSTEM_PROMPT },
          { role: "user", content: params.userPayload },
        ],
      }),
      signal: controller.signal,
    });

    if (!response.ok) {
      throw new Error(`LLM provider returned HTTP ${response.status}`);
    }

    const body = (await response.json()) as {
      choices?: Array<{ message?: { content?: string } }>;
      usage?: { prompt_tokens?: number; completion_tokens?: number };
    };
    const rawContent = body.choices?.[0]?.message?.content;
    if (typeof rawContent !== "string" || !rawContent.trim()) {
      throw new Error("LLM provider returned empty content");
    }

    return {
      rawContent,
      promptTokens: Math.max(0, Math.floor(body.usage?.prompt_tokens ?? 0)),
      completionTokens: Math.max(0, Math.floor(body.usage?.completion_tokens ?? 0)),
    };
  } finally {
    clearTimeout(timer);
  }
}

async function callGeminiProvider(params: {
  apiKey: string;
  model: string;
  userPayload: string;
  maxOutputTokens: number;
  fetchImpl: typeof fetch;
}): Promise<ProviderCallResult> {
  const modelName = params.model.trim() || "gemini-2.0-flash";
  const endpointUrl = `https://generativelanguage.googleapis.com/v1beta/models/${encodeURIComponent(modelName)}:generateContent`;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), LLM_REQUEST_TIMEOUT_MS);
  try {
    const response = await params.fetchImpl(endpointUrl, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "x-goog-api-key": params.apiKey,
      },
      body: JSON.stringify({
        systemInstruction: {
          parts: [{ text: LLM_SYSTEM_PROMPT }],
        },
        contents: [
          {
            role: "user",
            parts: [{ text: params.userPayload }],
          },
        ],
        generationConfig: {
          responseMimeType: "application/json",
          temperature: 0,
          maxOutputTokens: params.maxOutputTokens,
        },
      }),
      signal: controller.signal,
    });

    if (!response.ok) {
      throw new Error(`Gemini API returned HTTP ${response.status}`);
    }

    const body = (await response.json()) as {
      candidates?: Array<{ content?: { parts?: Array<{ text?: string }> } }>;
      usageMetadata?: { promptTokenCount?: number; candidatesTokenCount?: number };
    };
    const rawContent = body.candidates?.[0]?.content?.parts?.[0]?.text;
    if (typeof rawContent !== "string" || !rawContent.trim()) {
      throw new Error("Gemini API returned empty content");
    }

    return {
      rawContent,
      promptTokens: Math.max(0, Math.floor(body.usageMetadata?.promptTokenCount ?? 0)),
      completionTokens: Math.max(0, Math.floor(body.usageMetadata?.candidatesTokenCount ?? 0)),
    };
  } finally {
    clearTimeout(timer);
  }
}

export async function planCleaningRecipe(
  rawFingerprint: unknown,
  env: Env,
  fetchImpl: typeof fetch = fetch,
): Promise<PlanRecipeResult> {
  const maxBytes = parseBoundedInt(
    env.LLM_MAX_FINGERPRINT_BYTES,
    DEFAULT_MAX_FINGERPRINT_BYTES,
    1024,
    256_000,
  );
  const maxOutputTokens = parseBoundedInt(
    env.LLM_MAX_OUTPUT_TOKENS,
    DEFAULT_MAX_OUTPUT_TOKENS,
    256,
    8192,
  );

  // Always enforce the zero-raw-rows privacy boundary & schema check first.
  const sanitized = sanitizeAndVerifyFingerprintForLlm(rawFingerprint, maxBytes);
  const provider = resolveLlmProvider(env);
  const apiKey = env.LLM_API_KEY?.trim() ?? "";

  if (provider === "none" || !apiKey) {
    return {
      recipe: buildDeterministicFallbackRecipe(sanitized.fingerprint),
      source: "deterministic_fallback",
      llmModel: null,
      promptTokens: 0,
      completionTokens: 0,
      fingerprintBytes: sanitized.byteSize,
      fallbackReason: provider === "none" ? "provider_disabled" : "missing_api_key",
    };
  }

  const userPayload = `Dataset metadata fingerprint JSON (strictly metadata only):\n${sanitized.serialized}`;
  const model = env.LLM_MODEL.trim() || "llama-3.3-70b-versatile";
  let source: RecipeSource = "deterministic_fallback";
  let callResult: ProviderCallResult | null = null;

  try {
    if (provider === "groq") {
      source = "llm_groq";
      callResult = await callOpenAiCompatibleProvider({
        endpointUrl: "https://api.groq.com/openai/v1/chat/completions",
        apiKey,
        model,
        userPayload,
        maxOutputTokens,
        fetchImpl,
      });
    } else if (provider === "openai_compatible") {
      const baseUrl = env.LLM_BASE_URL?.trim().replace(/\/+$/, "");
      if (!baseUrl) {
        throw new Error("LLM_BASE_URL is required for openai_compatible provider");
      }
      const parsedBase = new URL(baseUrl);
      if (parsedBase.protocol !== "https:" && parsedBase.protocol !== "http:") {
        throw new Error("LLM_BASE_URL must use http or https");
      }
      source = "llm_openai_compatible";
      callResult = await callOpenAiCompatibleProvider({
        endpointUrl: `${baseUrl}/chat/completions`,
        apiKey,
        model,
        userPayload,
        maxOutputTokens,
        fetchImpl,
      });
    } else {
      source = "llm_gemini";
      callResult = await callGeminiProvider({
        apiKey,
        model,
        userPayload,
        maxOutputTokens,
        fetchImpl,
      });
    }

    const cleaned = stripOptionalCodeFence(callResult.rawContent);
    const parsedJson = JSON.parse(cleaned) as unknown;

    if (containsDisallowedSqlKeys(parsedJson, new WeakSet<object>())) {
      throw new Error("LLM output contained disallowed raw SQL key");
    }

    const recipeParsed = CleaningRecipeSchema.safeParse(parsedJson);
    if (!recipeParsed.success) {
      const issue = recipeParsed.error.issues[0];
      throw new Error(
        `LLM output failed CleaningRecipeSchema: ${issue?.path.join(".") ?? "root"} ${issue?.message ?? "invalid"}`,
      );
    }

    const validation = validateRecipeAgainstFingerprint(recipeParsed.data, sanitized.fingerprint);
    if (!validation.valid) {
      throw new Error(`LLM recipe validation failed: ${validation.errors[0] ?? "unknown error"}`);
    }

    return {
      recipe: recipeParsed.data,
      source,
      llmModel: model,
      promptTokens: callResult.promptTokens,
      completionTokens: callResult.completionTokens,
      fingerprintBytes: sanitized.byteSize,
    };
  } catch (error) {
    const reason = error instanceof Error ? error.message : "unknown_llm_error";
    logJson("warn", "llm_planner_fallback", {
      jobId: sanitized.fingerprint.jobId,
      provider,
      model,
      reason,
    });
    return {
      recipe: buildDeterministicFallbackRecipe(sanitized.fingerprint),
      source: "deterministic_fallback",
      llmModel: model,
      promptTokens: callResult?.promptTokens ?? 0,
      completionTokens: callResult?.completionTokens ?? 0,
      fingerprintBytes: sanitized.byteSize,
      fallbackReason: reason,
    };
  }
}
