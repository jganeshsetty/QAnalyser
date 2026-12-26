import { z } from "zod";
import { DisguisedNullTokenSchema, PiiTypeSchema } from "./fingerprint.js";

export { DisguisedNullTokenSchema };

/** Strictly safe column identifier regex for SQL write outputs and normalized headers. */
export const SafeColumnNameSchema = z
  .string()
  .min(1)
  .max(128)
  .regex(/^[A-Za-z_][A-Za-z0-9_.\- /]{0,127}$/, "Unsafe column identifier")
  .refine(
    (name) =>
      !name.includes("--") &&
      !name.includes("/*") &&
      !name.includes("*/") &&
      !name.includes(";"),
    "SQL comment or terminator sequences are forbidden in column identifiers",
  );

/** Raw source header schema used only for Phase 2 rename_column / drop_column from dirty CSV headers. */
export const RawColumnNameSchema = z
  .string()
  .min(1)
  .max(256)
  .refine((name) => !/[\x00-\x1f\x7f]/.test(name), "Control characters forbidden in raw header");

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
  "%m-%d-%Y",
  "%Y.%m.%d",
  "%d.%m.%Y",
  "%m/%d/%y",
  "%d/%m/%y",
  "%d-%b-%Y",
  "%b %d, %Y",
  "%Y-%m-%d %H:%M:%S",
  "%Y-%m-%dT%H:%M:%S",
  "%Y-%m-%dT%H:%M:%SZ",
  "%d/%m/%Y %H:%M:%S",
  "%m/%d/%Y %H:%M:%S",
]);

export const PiiMaskStrategySchema = z.enum([
  "hash_sha256_salted",
  "redact_static",
  "mask_partial",
  "nullify",
]);

export const DomainConstraintSchema = z.enum([
  "non_negative",
  "age_0_120",
  "percent_0_100",
  "not_future_date",
]);

export const RuleCategorySchema = z.enum([
  "structural",
  "hygiene",
  "schema",
  "outliers",
  "deduplication",
  "privacy",
  "ml_prep",
]);

const RuleMetaSchema = z.object({
  id: z.string().min(1).max(64).regex(/^[a-zA-Z0-9_-]+$/),
  enabled: z.boolean().default(true),
  rationale: z.string().min(4).max(320),
  severity: z.enum(["low", "medium", "high", "critical"]).default("medium"),
  estimatedRowsAffected: z.number().int().nonnegative().nullable().default(null),
  category: RuleCategorySchema,
});

export const CleaningRuleSchema = z.discriminatedUnion("op", [
  RuleMetaSchema.extend({
    op: z.literal("drop_empty_rows"),
  }).strict(),

  RuleMetaSchema.extend({
    op: z.literal("trim_whitespace"),
    column: SafeColumnNameSchema,
  }).strict(),

  RuleMetaSchema.extend({
    op: z.literal("normalize_disguised_nulls"),
    column: SafeColumnNameSchema,
    tokens: z.array(DisguisedNullTokenSchema).min(1).max(48),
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
    op: z.literal("cluster_categories_key_collision"),
    column: SafeColumnNameSchema,
  }).strict(),

  RuleMetaSchema.extend({
    op: z.literal("normalize_date_format"),
    column: SafeColumnNameSchema,
    inputFormats: z.array(AllowedDateFormatSchema).min(1).max(16),
  }).strict(),

  RuleMetaSchema.extend({
    op: z.literal("impute_missing"),
    column: SafeColumnNameSchema,
    strategy: z.enum([
      "median",
      "mean",
      "mode",
      "group_median",
      "group_mean",
      "constant",
      "drop_row",
    ]),
    constantValue: z.union([z.string().max(64), z.number().finite(), z.boolean()]).optional(),
    groupBy: SafeColumnNameSchema.optional(),
  }).strict(),

  RuleMetaSchema.extend({
    op: z.literal("resolve_invalid_values"),
    column: SafeColumnNameSchema,
    constraint: DomainConstraintSchema,
    action: z.enum(["nullify", "drop_row"]).default("nullify"),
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
    op: z.literal("flag_outliers_iqr"),
    column: SafeColumnNameSchema,
    multiplier: z.number().finite().min(1.5).max(5.0).default(1.5),
  }).strict(),

  RuleMetaSchema.extend({
    op: z.literal("recover_algebraic"),
    relation: z.enum(["multiply", "add"]),
    colA: SafeColumnNameSchema,
    colB: SafeColumnNameSchema,
    colC: SafeColumnNameSchema,
    minMatchRate: z.number().min(0.95).max(1.0).default(0.98),
  }).strict(),

  RuleMetaSchema.extend({
    op: z.literal("recover_functional_dep"),
    determinant: SafeColumnNameSchema,
    dependent: SafeColumnNameSchema,
    bidirectionalUnique: z.boolean().default(true),
    minPurity: z.number().min(0.98).max(1.0).default(1.0),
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
    column: RawColumnNameSchema,
  }).strict(),

  RuleMetaSchema.extend({
    op: z.literal("rename_column"),
    column: RawColumnNameSchema,
    newName: SafeColumnNameSchema,
  }).strict(),

  RuleMetaSchema.extend({
    op: z.literal("scale_numeric"),
    column: SafeColumnNameSchema,
    method: z.enum(["minmax", "zscore"]).default("minmax"),
  }).strict(),

  RuleMetaSchema.extend({
    op: z.literal("bin_numeric"),
    column: SafeColumnNameSchema,
    bins: z.number().int().min(3).max(5).default(3),
    strategy: z.enum(["quantile", "equal_width"]).default("quantile"),
  }).strict(),

  RuleMetaSchema.extend({
    op: z.literal("encode_onehot"),
    column: SafeColumnNameSchema,
    maxCategories: z.number().int().min(2).max(12).default(8),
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
    rules: z.array(CleaningRuleSchema).max(200),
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
  "drop_empty_rows",
  "trim_whitespace",
  "normalize_disguised_nulls",
  "cast_type",
  "standardize_case",
  "cluster_categories_key_collision",
  "normalize_date_format",
  "impute_missing",
  "resolve_invalid_values",
  "clip_outliers_iqr",
  "filter_outlier_iqr",
  "flag_outliers_iqr",
  "recover_algebraic",
  "recover_functional_dep",
  "drop_exact_duplicates",
  "deduplicate_by_keys",
  "mask_pii",
  "drop_column",
  "rename_column",
  "scale_numeric",
  "bin_numeric",
  "encode_onehot",
]);
