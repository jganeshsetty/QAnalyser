import { z } from "zod";
import { PiiTypeSchema } from "./fingerprint.js";

/** Strictly safe column identifier regex: prevents SQL quoting tricks and control chars. */
export const SafeColumnNameSchema = z
  .string()
  .min(1)
  .max(128)
  .regex(/^[A-Za-z_][A-Za-z0-9_.\- /]{0,127}$/, "Unsafe column identifier")
  .refine(
    (name) => !name.includes("--") && !name.includes("/*") && !name.includes("*/") && !name.includes(";"),
    "SQL comment or terminator sequences are forbidden in column identifiers",
  );

export const DisguisedNullTokenSchema = z.enum([
  "",
  " ",
  "N/A",
  "n/a",
  "NA",
  "na",
  "NULL",
  "null",
  "Null",
  "None",
  "none",
  "NaN",
  "nan",
  "-",
  "--",
  "?",
  "unknown",
  "UNKNOWN",
  "TBD",
  "nil",
]);

export const AllowedCastTypeSchema = z.enum([
  "DOUBLE",
  "BIGINT",
  "BOOLEAN",
  "DATE",
  "TIMESTAMP",
  "VARCHAR",
]);

export const AllowedDateFormatSchema = z.enum([
  "%Y-%m-%d",
  "%m/%d/%Y",
  "%d/%m/%Y",
  "%Y/%m/%d",
  "%d-%m-%Y",
  "%Y-%m-%d %H:%M:%S",
  "%Y-%m-%dT%H:%M:%S",
  "%Y-%m-%dT%H:%M:%SZ",
]);

export const PiiMaskStrategySchema = z.enum([
  "hash_sha256_salted",
  "redact_static",
  "mask_partial",
  "nullify",
]);

const RuleMetaSchema = z.object({
  id: z.string().min(1).max(64).regex(/^[a-zA-Z0-9_-]+$/),
  enabled: z.boolean().default(true),
  rationale: z.string().min(4).max(320),
  severity: z.enum(["low", "medium", "high", "critical"]).default("medium"),
  estimatedRowsAffected: z.number().int().nonnegative().nullable().default(null),
  category: z.enum(["hygiene", "schema", "outliers", "deduplication", "privacy"]),
});

export const CleaningRuleSchema = z.discriminatedUnion("op", [
  RuleMetaSchema.extend({
    op: z.literal("trim_whitespace"),
    column: SafeColumnNameSchema,
  }).strict(),

  RuleMetaSchema.extend({
    op: z.literal("normalize_disguised_nulls"),
    column: SafeColumnNameSchema,
    tokens: z.array(DisguisedNullTokenSchema).min(1).max(20),
  }).strict(),

  RuleMetaSchema.extend({
    op: z.literal("cast_type"),
    column: SafeColumnNameSchema,
    targetType: AllowedCastTypeSchema,
  }).strict(),

  RuleMetaSchema.extend({
    op: z.literal("standardize_case"),
    column: SafeColumnNameSchema,
    caseMode: z.enum(["lower", "upper", "title"]),
  }).strict(),

  RuleMetaSchema.extend({
    op: z.literal("normalize_date_format"),
    column: SafeColumnNameSchema,
    inputFormats: z.array(AllowedDateFormatSchema).min(1).max(6),
  }).strict(),

  RuleMetaSchema.extend({
    op: z.literal("impute_missing"),
    column: SafeColumnNameSchema,
    strategy: z.enum(["median", "mean", "constant", "drop_row"]),
    constantValue: z.union([z.string().max(64), z.number().finite(), z.boolean()]).optional(),
  }).strict(),

  RuleMetaSchema.extend({
    op: z.literal("clip_outliers_iqr"),
    column: SafeColumnNameSchema,
    multiplier: z.number().finite().min(1.5).max(5.0).default(1.5),
  }).strict(),

  RuleMetaSchema.extend({
    op: z.literal("filter_outlier_iqr"),
    column: SafeColumnNameSchema,
    multiplier: z.number().finite().min(1.5).max(5.0).default(3.0),
  }).strict(),

  RuleMetaSchema.extend({
    op: z.literal("drop_exact_duplicates"),
    columns: z.array(SafeColumnNameSchema).max(64).default([]),
  }).strict(),

  RuleMetaSchema.extend({
    op: z.literal("deduplicate_by_keys"),
    keys: z.array(SafeColumnNameSchema).min(1).max(16),
    orderBy: SafeColumnNameSchema.optional(),
    keep: z.enum(["first", "last"]).default("first"),
  }).strict(),

  RuleMetaSchema.extend({
    op: z.literal("mask_pii"),
    column: SafeColumnNameSchema,
    piiType: PiiTypeSchema,
    strategy: PiiMaskStrategySchema,
  }).strict(),

  RuleMetaSchema.extend({
    op: z.literal("drop_column"),
    column: SafeColumnNameSchema,
  }).strict(),

  RuleMetaSchema.extend({
    op: z.literal("rename_column"),
    column: SafeColumnNameSchema,
    newName: SafeColumnNameSchema,
  }).strict(),
]);
export type CleaningRule = z.infer<typeof CleaningRuleSchema>;
export type CleaningOp = CleaningRule["op"];

export const RecipeSourceSchema = z.enum([
  "llm_groq",
  "llm_gemini",
  "llm_openai_compatible",
  "deterministic_fallback",
  "user_edited",
]);
export type RecipeSource = z.infer<typeof RecipeSourceSchema>;

export const CleaningRecipeSchema = z
  .object({
    schemaVersion: z.literal("1.0"),
    jobId: z.string().min(1),
    summary: z.string().min(4).max(600),
    rules: z.array(CleaningRuleSchema).max(120),
    outputCompression: z.literal("zstd").default("zstd"),
    outputFormat: z.literal("parquet").default("parquet"),
    safetyGuarantee: z
      .object({
        containsRawSql: z.literal(false),
        whitelistedOpsOnly: z.literal(true),
      })
      .strict(),
  })
  .strict();
export type CleaningRecipe = z.infer<typeof CleaningRecipeSchema>;

export const WHITELISTED_CLEANING_OPS = new Set<string>([
  "trim_whitespace",
  "normalize_disguised_nulls",
  "cast_type",
  "standardize_case",
  "normalize_date_format",
  "impute_missing",
  "clip_outliers_iqr",
  "filter_outlier_iqr",
  "drop_exact_duplicates",
  "deduplicate_by_keys",
  "mask_pii",
  "drop_column",
  "rename_column",
]);
