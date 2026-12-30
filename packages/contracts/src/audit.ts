import { z } from "zod";
import { CleaningRuleSchema, RecipeSourceSchema } from "./recipe.js";

export const QualityGateResultSchema = z
  .object({
    gateName: z.string().min(1).max(80),
    passed: z.boolean(),
    beforeValue: z.string().max(80),
    afterValue: z.string().max(80),
    detail: z.string().max(240),
  })
  .strict();
export type QualityGateResult = z.infer<typeof QualityGateResultSchema>;

export const OutputArtifactFileSchema = z
  .object({
    objectKey: z.string().min(1),
    fileName: z.string().min(1),
    sizeBytes: z.number().int().nonnegative(),
    rowCount: z.number().int().nonnegative(),
    sha256: z.string().regex(/^[a-f0-9]{64}$/),
    compression: z.literal("zstd"),
  })
  .strict();
export type OutputArtifactFile = z.infer<typeof OutputArtifactFileSchema>;

export const CsvArtifactFileSchema = z
  .object({
    objectKey: z.string().min(1),
    fileName: z.string().min(1),
    sizeBytes: z.number().int().nonnegative(),
    rowCount: z.number().int().nonnegative(),
    sha256: z.string().regex(/^[a-f0-9]{64}$/),
  })
  .strict();
export type CsvArtifactFile = z.infer<typeof CsvArtifactFileSchema>;

export const BundleArtifactFileSchema = z
  .object({
    objectKey: z.string().min(1),
    fileName: z.string().min(1),
    sizeBytes: z.number().int().nonnegative(),
    sha256: z.string().regex(/^[a-f0-9]{64}$/),
    containsCsv: z.boolean(),
    includedFiles: z.array(z.string().min(1)).max(250),
  })
  .strict();
export type BundleArtifactFile = z.infer<typeof BundleArtifactFileSchema>;

export const ColumnDiffSummarySchema = z
  .object({
    column: z.string().min(1).max(128),
    typeBefore: z.string().min(1).max(64),
    typeAfter: z.string().min(1).max(64),
    nullsBefore: z.number().int().nonnegative(),
    nullsAfter: z.number().int().nonnegative(),
    disguisedNullsBefore: z.number().int().nonnegative(),
    disguisedNullsAfter: z.number().int().nonnegative(),
    outliersBefore: z.number().int().nonnegative(),
    outliersAfter: z.number().int().nonnegative(),
    operations: z.array(z.string().min(1)).max(20),
  })
  .strict();
export type ColumnDiffSummary = z.infer<typeof ColumnDiffSummarySchema>;

export const AppliedRuleAuditSchema = z
  .object({
    ruleId: z.string().min(1),
    op: z.string().min(1),
    column: z.string().nullable(),
    category: z.string().min(1),
    rationale: z.string().min(1),
    applied: z.boolean(),
    skippedReason: z.string().nullable(),
    rowsAffected: z.number().int().nonnegative(),
  })
  .strict();
export type AppliedRuleAudit = z.infer<typeof AppliedRuleAuditSchema>;

export const PipelineStageIdSchema = z.enum([
  "headers_drop",
  "nulls_text",
  "types_dates",
  "math_outliers",
  "dedup_privacy",
  "ml_prep",
]);
export type PipelineStageId = z.infer<typeof PipelineStageIdSchema>;

export const AdvisorSuggestionSchema = z
  .object({
    stageId: PipelineStageIdSchema,
    action: z.enum(["add", "enable", "disable", "info"]),
    op: z.string().min(1).max(64),
    column: z.string().max(128).nullable().optional(),
    applied: z.boolean().default(true),
    rationale: z.string().min(1).max(320),
  })
  .strict();
export type AdvisorSuggestion = z.infer<typeof AdvisorSuggestionSchema>;

export const StageRewindEventSchema = z
  .object({
    iteration: z.number().int().min(1).max(5),
    targetStage: PipelineStageIdSchema,
    stageLabel: z.string().min(1).max(80),
    mistake: z.string().min(1).max(400),
    columns: z.array(z.string().max(128)).max(30).default([]),
    patchCount: z.number().int().nonnegative(),
    outcome: z.enum(["applied_and_rerun", "blocked_by_policy", "skipped_noop"]),
  })
  .strict();
export type StageRewindEvent = z.infer<typeof StageRewindEventSchema>;

export const CriticSummarySchema = z
  .object({
    status: z.enum([
      "approved",
      "revised",
      "max_iterations_reached",
      "skipped_no_key",
      "skipped_rate_limited",
      "skipped_error",
    ]),
    provider: z.enum(["gemini", "none"]),
    model: z.string().nullable(),
    iterations: z.number().int().nonnegative().max(5),
    issuesFound: z.array(z.string().max(400)).max(30),
    appliedPatches: z.array(z.string().max(400)).max(30),
    rejectedPatches: z.array(z.string().max(400)).max(30),
    documentOnly: z.array(z.string().max(400)).max(30),
    notes: z.string().max(1000),
    rawRowsSentToLlm: z.literal(0),
    advisorStatus: z
      .enum(["applied", "skipped_no_key", "skipped_timeout_fallback", "skipped_error"])
      .nullable()
      .optional(),
    advisorNote: z.string().max(600).nullable().optional(),
    advisorSuggestions: z.array(AdvisorSuggestionSchema).max(30).default([]),
    stageRewinds: z.array(StageRewindEventSchema).max(15).default([]),
  })
  .strict();
export type CriticSummary = z.infer<typeof CriticSummarySchema>;

export const ComplianceAuditReportSchema = z
  .object({
    schemaVersion: z.literal("1.0"),
    jobId: z.string().min(1),
    datasetName: z.string().min(1),
    generatedAt: z.string().datetime(),
    expiresAt: z.string().datetime(),
    lineage: z
      .object({
        algorithm: z.literal("SHA-256"),
        inputManifestSha256: z.string().regex(/^[a-f0-9]{64}$/),
        recipeSha256: z.string().regex(/^[a-f0-9]{64}$/),
        outputSha256: z.string().regex(/^[a-f0-9]{64}$/),
        lineageChainSha256: z.string().regex(/^[a-f0-9]{64}$/),
      })
      .strict(),
    execution: z
      .object({
        engineVersion: z.string().min(1),
        duckdbVersion: z.string().min(1),
        memoryLimit: z.string().min(1),
        outOfCoreSpillUsed: z.boolean(),
        durationMs: z.number().int().nonnegative(),
        plannerSource: RecipeSourceSchema,
        llmModel: z.string().nullable(),
        llmPromptTokens: z.number().int().nonnegative(),
        llmCompletionTokens: z.number().int().nonnegative(),
        rawRowsSentToLlm: z.literal(0),
      })
      .strict(),
    metrics: z
      .object({
        filesInput: z.number().int().positive(),
        bytesInput: z.number().int().nonnegative(),
        bytesOutputParquet: z.number().int().nonnegative(),
        compressionRatio: z.number().nonnegative(),
        rowsInput: z.number().int().nonnegative(),
        rowsOutput: z.number().int().nonnegative(),
        rowsDeduplicated: z.number().int().nonnegative(),
        anomaliesCaught: z.number().int().nonnegative(),
        piiFieldsDetected: z.number().int().nonnegative(),
        piiValuesMasked: z.number().int().nonnegative(),
        qualityScoreBefore: z.number().min(0).max(100),
        qualityScoreAfter: z.number().min(0).max(100),
        qualityDelta: z.number(),
      })
      .strict(),
    qualityGates: z.array(QualityGateResultSchema),
    appliedRules: z.array(AppliedRuleAuditSchema),
    approvedRules: z.array(CleaningRuleSchema),
    outputFiles: z.array(OutputArtifactFileSchema),
    csvFile: CsvArtifactFileSchema.nullable().optional(),
    bundleFile: BundleArtifactFileSchema.nullable().optional(),
    columnDiffs: z.array(ColumnDiffSummarySchema).max(256).default([]),
    complianceSummary: z.string().min(4).max(1200),
    criticSummary: CriticSummarySchema.nullable().optional(),
    storagePolicy: z
      .object({
        storageClass: z.literal("Standard"),
        autoDeleteHours: z.literal(24),
        egressCostUsd: z.literal(0),
      })
      .strict(),
  })
  .strict();
export type ComplianceAuditReport = z.infer<typeof ComplianceAuditReportSchema>;
