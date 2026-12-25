import type { DatasetFingerprint } from "@qanalysis/contracts";
import { describe, expect, it, vi } from "vitest";
import {
  buildDeterministicFallbackRecipe,
  estimateTokenCount,
  LlmPayloadSizeError,
  LlmPrivacyViolationError,
  planCleaningRecipe,
  sanitizeAndVerifyFingerprintForLlm,
  validateRecipeAgainstFingerprint,
} from "../src/lib/llm-planner.js";
import { createMemoryR2Mock, createSqliteD1Mock, createTestEnv } from "./mocks.js";

function makeValidFingerprint(jobId = "job-planner-001"): DatasetFingerprint {
  return {
    schemaVersion: "1.0",
    jobId,
    generatedAt: "2026-12-24T10:00:00.000Z",
    unifiedRowCount: 5000,
    unifiedColumnCount: 4,
    totalFiles: 2,
    totalBytes: 250_000,
    exactDuplicateRowCount: 120,
    exactDuplicateRate: 0.024,
    qualityScoreBefore: 72.5,
    anomaliesCount: 45,
    piiColumnCount: 1,
    totalPiiMatches: 4900,
    schemaDrift: [
      {
        kind: "type_mismatch",
        column: "amount",
        affectedFilesCount: 1,
        observedTypes: ["VARCHAR", "DOUBLE"],
        sampleFileLabels: ["part1.csv"],
        severity: "warning",
        description: "Mixed numeric representation across files.",
      },
    ],
    fileSummaries: [
      {
        fileId: "f1",
        relativePath: "part1.csv",
        format: "csv",
        sizeBytes: 125_000,
        rowCount: 2500,
        columnCount: 4,
        columns: ["email", "amount", "region", "notes"],
      },
      {
        fileId: "f2",
        relativePath: "part2.csv",
        format: "csv",
        sizeBytes: 125_000,
        rowCount: 2500,
        columnCount: 4,
        columns: ["email", "amount", "region", "notes"],
      },
    ],
    columns: [
      {
        name: "email",
        inferredType: "VARCHAR",
        suggestedType: null,
        presentInFiles: 2,
        totalFiles: 2,
        nullCount: 0,
        nullRate: 0,
        disguisedNullCount: 0,
        disguisedNullTokens: [],
        approxDistinct: 4900,
        cardinalityRatio: 0.98,
        whitespaceIssueCount: 15,
        mixedCaseLikelihood: false,
        minLength: 8,
        maxLength: 42,
        numericStats: null,
        piiSignals: [
          {
            piiType: "email",
            matchCount: 4900,
            matchRate: 0.98,
            confidence: "high",
            detectedBy: "regex_and_name",
          },
        ],
        riskLevel: "critical",
        riskReasons: ["High-confidence email PII detected"],
      },
      {
        name: "amount",
        inferredType: "VARCHAR",
        suggestedType: "DOUBLE",
        presentInFiles: 2,
        totalFiles: 2,
        nullCount: 10,
        nullRate: 0.002,
        disguisedNullCount: 8,
        disguisedNullTokens: [{ token: "N/A", count: 8 }],
        approxDistinct: 1200,
        cardinalityRatio: 0.24,
        whitespaceIssueCount: 0,
        mixedCaseLikelihood: false,
        minLength: 1,
        maxLength: 12,
        numericStats: {
          min: 0.5,
          p01: 2.0,
          p25: 15.0,
          p50: 45.0,
          p75: 90.0,
          p99: 400.0,
          max: 9999.0,
          mean: 68.4,
          stddev: 185.2,
          skewness: 4.1,
          iqrOutlierCount: 45,
          iqrOutlierRate: 0.009,
        },
        piiSignals: [],
        riskLevel: "medium",
        riskReasons: ["Outliers and disguised nulls"],
      },
      {
        name: "region",
        inferredType: "VARCHAR",
        suggestedType: null,
        presentInFiles: 2,
        totalFiles: 2,
        nullCount: 0,
        nullRate: 0,
        disguisedNullCount: 0,
        disguisedNullTokens: [],
        approxDistinct: 6,
        cardinalityRatio: 0.0012,
        whitespaceIssueCount: 22,
        mixedCaseLikelihood: true,
        minLength: 2,
        maxLength: 12,
        numericStats: null,
        piiSignals: [],
        riskLevel: "low",
        riskReasons: ["Mixed case categories"],
      },
      {
        name: "notes",
        inferredType: "VARCHAR",
        suggestedType: null,
        presentInFiles: 2,
        totalFiles: 2,
        nullCount: 4000,
        nullRate: 0.8,
        disguisedNullCount: 0,
        disguisedNullTokens: [],
        approxDistinct: 300,
        cardinalityRatio: 0.06,
        whitespaceIssueCount: 0,
        mixedCaseLikelihood: false,
        minLength: 0,
        maxLength: 100,
        numericStats: null,
        piiSignals: [],
        riskLevel: "low",
        riskReasons: [],
      },
    ],
    privacyGuarantee: {
      containsRawRows: false,
      containsSampleValues: false,
      containsPiiLiterals: false,
    },
  };
}

describe("Pass 2 LLM planner privacy & safety guarantees", () => {
  it("rejects injected rawRows, sampleValues, and piiValues recursively", () => {
    for (const forbiddenKey of ["rawRows", "sampleValues", "piiValues"] as const) {
      const poisoned = {
        ...makeValidFingerprint(),
        nested: {
          [forbiddenKey]: ["alice@example.com"],
        },
      };
      expect(() => sanitizeAndVerifyFingerprintForLlm(poisoned, 24_000)).toThrow(
        LlmPrivacyViolationError,
      );
    }
  });

  it("enforces byte cap and keeps typical metadata within ultra-low token budget", () => {
    const fp = makeValidFingerprint();
    const ok = sanitizeAndVerifyFingerprintForLlm(fp, 24_000);
    expect(ok.byteSize).toBeLessThan(24_000);
    expect(ok.estimatedPromptTokens).toBeLessThan(2000);
    expect(estimateTokenCount(ok.serialized)).toBeLessThan(1200);

    expect(() => sanitizeAndVerifyFingerprintForLlm(fp, 128)).toThrow(LlmPayloadSizeError);
  });

  it("builds a valid deterministic fallback recipe covering PII, nulls, whitespace, case, cast, outliers, and dedup", () => {
    const fp = makeValidFingerprint();
    const recipe = buildDeterministicFallbackRecipe(fp);

    expect(recipe.safetyGuarantee.containsRawSql).toBe(false);
    expect(recipe.safetyGuarantee.whitelistedOpsOnly).toBe(true);

    const ops = new Set(recipe.rules.map((r) => r.op));
    expect(ops.has("mask_pii")).toBe(true);
    expect(ops.has("normalize_disguised_nulls")).toBe(true);
    expect(ops.has("trim_whitespace")).toBe(true);
    expect(ops.has("standardize_case")).toBe(true);
    expect(ops.has("cast_type")).toBe(true);
    expect(ops.has("clip_outliers_iqr")).toBe(true);
    expect(ops.has("drop_exact_duplicates")).toBe(true);

    const validation = validateRecipeAgainstFingerprint(recipe, fp);
    expect(validation.valid).toBe(true);
    expect(validation.errors).toEqual([]);
  });

  it("tracks column renames when validating subsequent rules", () => {
    const fp = makeValidFingerprint();
    const validRename = validateRecipeAgainstFingerprint(
      {
        schemaVersion: "1.0",
        jobId: fp.jobId,
        summary: "Rename region then lowercase it.",
        rules: [
          {
            id: "r1",
            op: "rename_column",
            column: "region",
            newName: "region_code",
            enabled: true,
            severity: "low",
            category: "schema",
            estimatedRowsAffected: null,
            rationale: "Normalize column naming.",
          },
          {
            id: "r2",
            op: "standardize_case",
            column: "region_code",
            caseMode: "lower",
            enabled: true,
            severity: "low",
            category: "hygiene",
            estimatedRowsAffected: null,
            rationale: "Normalize casing after rename.",
          },
        ],
        outputCompression: "zstd",
        outputFormat: "parquet",
        safetyGuarantee: { containsRawSql: false, whitelistedOpsOnly: true },
      },
      fp,
    );
    expect(validRename.valid).toBe(true);

    const badColumn = validateRecipeAgainstFingerprint(
      {
        schemaVersion: "1.0",
        jobId: fp.jobId,
        summary: "References missing column.",
        rules: [
          {
            id: "r1",
            op: "trim_whitespace",
            column: "does_not_exist",
            enabled: true,
            severity: "low",
            category: "hygiene",
            estimatedRowsAffected: null,
            rationale: "Should fail validation.",
          },
        ],
        outputCompression: "zstd",
        outputFormat: "parquet",
        safetyGuarantee: { containsRawSql: false, whitelistedOpsOnly: true },
      },
      fp,
    );
    expect(badColumn.valid).toBe(false);
  });

  it("rejects LLM output containing raw SQL or non-whitelisted ops and falls back cleanly", async () => {
    const d1 = createSqliteD1Mock();
    const r2 = createMemoryR2Mock();
    const env = createTestEnv({
      db: d1.db,
      bucket: r2.bucket,
      overrides: {
        LLM_PROVIDER: "groq",
        LLM_API_KEY: "test-key-never-real",
        LLM_MODEL: "llama-3.3-70b-versatile",
      },
    });

    const mockFetch = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(
        JSON.stringify({
          choices: [
            {
              message: {
                content: JSON.stringify({
                  schemaVersion: "1.0",
                  jobId: "job-planner-001",
                  summary: "Bad SQL output",
                  sql: "DROP TABLE users;",
                  rules: [
                    {
                      id: "bad-1",
                      op: "execute_sql",
                      query: "DELETE FROM users",
                    },
                  ],
                  safetyGuarantee: { containsRawSql: false, whitelistedOpsOnly: true },
                }),
              },
            },
          ],
          usage: { prompt_tokens: 410, completion_tokens: 80 },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );

    try {
      const result = await planCleaningRecipe(makeValidFingerprint(), env, mockFetch);
      expect(mockFetch).toHaveBeenCalledTimes(1);
      expect(result.source).toBe("deterministic_fallback");
      expect(result.recipe.safetyGuarantee.containsRawSql).toBe(false);
      expect(result.recipe.safetyGuarantee.whitelistedOpsOnly).toBe(true);
      expect(result.fallbackReason).toBeTruthy();
      expect(result.recipe.rules.some((r) => r.op === "mask_pii")).toBe(true);
    } finally {
      d1.close();
    }
  });
});
