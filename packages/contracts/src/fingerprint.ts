import { z } from "zod";
import { SupportedFileFormatSchema } from "./jobs.js";

/**
 * Pass 1 metadata-only statistical & schema fingerprint.
 * SECURITY INVARIANT: This schema deliberately has NO fields for raw rows,
 * sample cell values, matched PII literals, or free-text values.
 */
export const PiiTypeSchema = z.enum([
  "email",
  "phone",
  "ssn",
  "credit_card",
  "ip_address",
  "date_of_birth",
  "api_key",
]);
export type PiiType = z.infer<typeof PiiTypeSchema>;

export const PiiSignalSchema = z
  .object({
    piiType: PiiTypeSchema,
    matchCount: z.number().int().nonnegative(),
    matchRate: z.number().min(0).max(1),
    confidence: z.enum(["low", "medium", "high"]),
    detectedBy: z.enum(["regex", "column_name", "regex_and_name"]),
  })
  .strict();
export type PiiSignal = z.infer<typeof PiiSignalSchema>;

export const DisguisedNullTokenSchema = z.enum([
  "",
  " ",
  "N/A",
  "n/a",
  "N/a",
  "NA",
  "na",
  "N.A.",
  "n.a.",
  "NULL",
  "null",
  "Null",
  "None",
  "none",
  "NONE",
  "NaN",
  "nan",
  "NAN",
  "-",
  "--",
  "?",
  "unknown",
  "Unknown",
  "UNKNOWN",
  "TBD",
  "tbd",
  "nil",
  "ERROR",
  "error",
  "Error",
  "#N/A",
  "#n/a",
  "#VALUE!",
  "#REF!",
  "#DIV/0!",
  "#NAME?",
  "MISSING",
  "missing",
  "Missing",
  "undefined",
  "UNDEFINED",
  "not available",
  "NOT AVAILABLE",
]);

export const DisguisedNullCountSchema = z
  .object({
    token: DisguisedNullTokenSchema,
    count: z.number().int().nonnegative(),
  })
  .strict();
export type DisguisedNullCount = z.infer<typeof DisguisedNullCountSchema>;

export const ShapePatternCountSchema = z
  .object({
    pattern: z.string().min(1).max(40),
    count: z.number().int().min(5),
  })
  .strict();
export type ShapePatternCount = z.infer<typeof ShapePatternCountSchema>;

export const HistogramBinSchema = z
  .object({
    lower: z.number().finite(),
    upper: z.number().finite(),
    count: z.number().int().nonnegative(),
  })
  .strict();
export type HistogramBin = z.infer<typeof HistogramBinSchema>;

export const NumericStatsSchema = z
  .object({
    min: z.number().finite().nullable(),
    p01: z.number().finite().nullable(),
    p25: z.number().finite().nullable(),
    p50: z.number().finite().nullable(),
    p75: z.number().finite().nullable(),
    p99: z.number().finite().nullable(),
    max: z.number().finite().nullable(),
    mean: z.number().finite().nullable(),
    stddev: z.number().finite().nullable(),
    skewness: z.number().finite().nullable(),
    iqrOutlierCount: z.number().int().nonnegative(),
    iqrOutlierRate: z.number().min(0).max(1),
  })
  .strict();
export type NumericStats = z.infer<typeof NumericStatsSchema>;

export const ColumnProfileSchema = z
  .object({
    name: z.string().min(1).max(128),
    inferredType: z.string().min(1).max(64),
    suggestedType: z.string().min(1).max(64).nullable(),
    presentInFiles: z.number().int().positive(),
    totalFiles: z.number().int().positive(),
    nullCount: z.number().int().nonnegative(),
    nullRate: z.number().min(0).max(1),
    disguisedNullCount: z.number().int().nonnegative(),
    disguisedNullTokens: z.array(DisguisedNullCountSchema).max(12),
    approxDistinct: z.number().int().nonnegative(),
    cardinalityRatio: z.number().min(0).max(1),
    whitespaceIssueCount: z.number().int().nonnegative(),
    mixedCaseLikelihood: z.boolean(),
    minLength: z.number().int().nonnegative().nullable(),
    maxLength: z.number().int().nonnegative().nullable(),
    numericStats: NumericStatsSchema.nullable(),
    histogramBins: z.array(HistogramBinSchema).max(10).default([]),
    domainInvalidCount: z.number().int().nonnegative().default(0),
    clusterableVariantCount: z.number().int().nonnegative().default(0),
    dominantValueShare: z.number().min(0).max(1).nullable().default(null),
    isKeyCandidate: z.boolean().default(false),
    isEmptyOrJunk: z.boolean().default(false),
    hasFractionalValues: z.boolean().default(false),
    isShortUpperCode: z.boolean().default(false),
    shapePatterns: z.array(ShapePatternCountSchema).max(6).default([]),
    piiSignals: z.array(PiiSignalSchema).max(7),
    riskLevel: z.enum(["low", "medium", "high", "critical"]),
    riskReasons: z.array(z.string().max(160)).max(6),
  })
  .strict();
export type ColumnProfile = z.infer<typeof ColumnProfileSchema>;

export const SchemaDriftEventSchema = z
  .object({
    kind: z.enum(["missing_column", "extra_column", "type_mismatch"]),
    column: z.string().min(1).max(128),
    affectedFilesCount: z.number().int().positive(),
    observedTypes: z.array(z.string().max(64)).max(8),
    sampleFileLabels: z.array(z.string().max(120)).max(5),
    severity: z.enum(["info", "warning", "high"]),
    description: z.string().max(240),
  })
  .strict();
export type SchemaDriftEvent = z.infer<typeof SchemaDriftEventSchema>;

export const FileSummaryStatsSchema = z
  .object({
    fileId: z.string().min(1),
    relativePath: z.string().min(1).max(512),
    format: SupportedFileFormatSchema,
    sizeBytes: z.number().int().nonnegative(),
    rowCount: z.number().int().nonnegative(),
    columnCount: z.number().int().nonnegative(),
    columns: z.array(z.string().max(128)).max(256),
  })
  .strict();
export type FileSummaryStats = z.infer<typeof FileSummaryStatsSchema>;

export const AlgebraicInvariantSchema = z
  .object({
    op: z.enum(["multiply", "add"]),
    colA: z.string().min(1).max(128),
    colB: z.string().min(1).max(128),
    colC: z.string().min(1).max(128),
    completeRows: z.number().int().nonnegative(),
    matchRate: z.number().min(0).max(1),
    recoverableA: z.number().int().nonnegative().default(0),
    recoverableB: z.number().int().nonnegative().default(0),
    recoverableC: z.number().int().nonnegative().default(0),
  })
  .strict();
export type AlgebraicInvariant = z.infer<typeof AlgebraicInvariantSchema>;

export const FunctionalDependencySchema = z
  .object({
    determinant: z.string().min(1).max(128),
    dependent: z.string().min(1).max(128),
    completeRows: z.number().int().nonnegative(),
    distinctDeterminants: z.number().int().nonnegative(),
    purity: z.number().min(0).max(1),
    reverseUniqueCount: z.number().int().nonnegative().default(0),
    recoverableDependent: z.number().int().nonnegative().default(0),
    recoverableDeterminantUnique: z.number().int().nonnegative().default(0),
  })
  .strict();
export type FunctionalDependency = z.infer<typeof FunctionalDependencySchema>;

export const SchemaCompatibilitySchema = z.enum(["uniform", "minor_drift", "disjoint_tables"]);
export type SchemaCompatibility = z.infer<typeof SchemaCompatibilitySchema>;

export const DatasetFingerprintSchema = z
  .object({
    schemaVersion: z.literal("1.0"),
    jobId: z.string().min(1),
    generatedAt: z.string().datetime(),
    unifiedRowCount: z.number().int().nonnegative(),
    unifiedColumnCount: z.number().int().nonnegative(),
    totalFiles: z.number().int().positive(),
    totalBytes: z.number().int().nonnegative(),
    isSampled: z.boolean().default(false),
    schemaCompatibility: SchemaCompatibilitySchema.default("uniform"),
    emptyRowCount: z.number().int().nonnegative().default(0),
    exactDuplicateRowCount: z.number().int().nonnegative(),
    exactDuplicateRate: z.number().min(0).max(1),
    qualityScoreBefore: z.number().min(0).max(100),
    anomaliesCount: z.number().int().nonnegative(),
    piiColumnCount: z.number().int().nonnegative(),
    totalPiiMatches: z.number().int().nonnegative(),
    schemaDrift: z.array(SchemaDriftEventSchema).max(64),
    fileSummaries: z.array(FileSummaryStatsSchema).max(200),
    columns: z.array(ColumnProfileSchema).max(256),
    algebraicInvariants: z.array(AlgebraicInvariantSchema).max(24).default([]),
    functionalDependencies: z.array(FunctionalDependencySchema).max(24).default([]),
    privacyGuarantee: z
      .object({
        containsRawRows: z.literal(false),
        containsSampleValues: z.literal(false),
        containsPiiLiterals: z.literal(false),
      })
      .strict(),
  })
  .strict();
export type DatasetFingerprint = z.infer<typeof DatasetFingerprintSchema>;

/** Keys that must NEVER appear inside any payload forwarded to an LLM provider. */
export const FORBIDDEN_LLM_PAYLOAD_KEYS = new Set([
  "rawRows",
  "raw_rows",
  "sampleRows",
  "sample_rows",
  "sampleValues",
  "sample_values",
  "examples",
  "records",
  "cells",
  "matchedValues",
  "matched_values",
  "piiValues",
  "pii_values",
  "topValues",
  "top_values",
]);
