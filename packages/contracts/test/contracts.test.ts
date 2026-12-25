import { describe, expect, it } from "vitest";
import {
  CleaningRecipeSchema,
  DatasetFingerprintSchema,
  computeAdaptivePartSize,
  detectFileFormat,
  sanitizeRelativePath,
} from "../src/index.js";

describe("contracts validation", () => {
  it("sanitizes valid nested folder paths and rejects traversal", () => {
    expect(sanitizeRelativePath("sales\\2026/q1/data.csv")).toBe(
      "sales/2026/q1/data.csv",
    );
    expect(() => sanitizeRelativePath("../secret.csv")).toThrow();
    expect(() => sanitizeRelativePath("a/../../b.csv")).toThrow();
    expect(() => sanitizeRelativePath("C:/data.csv")).toThrow();
    expect(() => sanitizeRelativePath("bad\x00file.csv")).toThrow();
  });

  it("detects supported formats accurately", () => {
    expect(detectFileFormat("a.CSV")).toBe("csv");
    expect(detectFileFormat("a.tsv")).toBe("tsv");
    expect(detectFileFormat("part-000.parquet")).toBe("parquet");
    expect(detectFileFormat("events.ndjson")).toBe("jsonl");
    expect(detectFileFormat("records.json")).toBe("json");
    expect(detectFileFormat("notes.txt")).toBeNull();
  });

  it("computes R2-safe adaptive part sizes up to 30 GB+", () => {
    const small = computeAdaptivePartSize(10 * 1024 * 1024);
    expect(small.partSizeBytes).toBe(8 * 1024 * 1024);
    expect(small.totalParts).toBe(2);

    const huge30gb = computeAdaptivePartSize(30 * 1024 * 1024 * 1024);
    expect(huge30gb.totalParts).toBeLessThanOrEqual(9_500);
    expect(huge30gb.partSizeBytes).toBeGreaterThanOrEqual(5 * 1024 * 1024);
  });

  it("rejects raw rows or unknown keys inside DatasetFingerprintSchema", () => {
    const bad = {
      schemaVersion: "1.0",
      jobId: "job_1",
      generatedAt: "2026-12-24T10:00:00.000Z",
      unifiedRowCount: 10,
      unifiedColumnCount: 1,
      totalFiles: 1,
      totalBytes: 100,
      exactDuplicateRowCount: 0,
      exactDuplicateRate: 0,
      qualityScoreBefore: 90,
      anomaliesCount: 0,
      piiColumnCount: 0,
      totalPiiMatches: 0,
      schemaDrift: [],
      fileSummaries: [],
      columns: [],
      rawRows: [["alice@example.com"]],
      privacyGuarantee: {
        containsRawRows: false,
        containsSampleValues: false,
        containsPiiLiterals: false,
      },
    };
    expect(DatasetFingerprintSchema.safeParse(bad).success).toBe(false);
  });

  it("rejects non-whitelisted cleaning ops and unsafe SQL column identifiers", () => {
    const badOp = {
      schemaVersion: "1.0",
      jobId: "job_1",
      summary: "Inject SQL",
      rules: [
        {
          id: "r1",
          op: "raw_sql",
          sql: "DROP TABLE data",
          rationale: "attempt",
          category: "hygiene",
        },
      ],
      safetyGuarantee: { containsRawSql: false, whitelistedOpsOnly: true },
    };
    expect(CleaningRecipeSchema.safeParse(badOp).success).toBe(false);

    const badCol = {
      schemaVersion: "1.0",
      jobId: "job_1",
      summary: "Bad column",
      rules: [
        {
          id: "r1",
          op: "trim_whitespace",
          column: "email; DROP TABLE x; --",
          rationale: "attempt injection",
          category: "hygiene",
        },
      ],
      safetyGuarantee: { containsRawSql: false, whitelistedOpsOnly: true },
    };
    expect(CleaningRecipeSchema.safeParse(badCol).success).toBe(false);
  });
});
