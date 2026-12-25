import { z } from "zod";
import { DatasetFingerprintSchema } from "./fingerprint.js";
import {
  EventLevelSchema,
  JobEventSchema,
  JobModeSchema,
  JobSummarySchema,
  ManifestFileSchema,
} from "./jobs.js";
import { CleaningRecipeSchema, CleaningRuleSchema, RecipeSourceSchema } from "./recipe.js";
import { ComplianceAuditReportSchema } from "./audit.js";

export const CreateJobFileInputSchema = z.object({
  relativePath: z.string().min(1).max(512),
  sizeBytes: z.number().int().nonnegative().max(100 * 1024 * 1024 * 1024), // 100 GiB safety cap per file
  contentType: z.string().min(1).max(128).default("application/octet-stream"),
  clientSha256: z.string().regex(/^[a-f0-9]{64}$/).optional(),
});
export type CreateJobFileInput = z.infer<typeof CreateJobFileInputSchema>;

export const CreateJobRequestSchema = z.object({
  datasetName: z.string().min(1).max(160).trim(),
  mode: JobModeSchema.default("review_rules"),
  files: z.array(CreateJobFileInputSchema).min(1).max(200),
});
export type CreateJobRequest = z.infer<typeof CreateJobRequestSchema>;

export const CreateJobResponseSchema = z.object({
  job: JobSummarySchema,
  jobToken: z.string().min(32),
  files: z.array(ManifestFileSchema),
  storageMode: z.enum(["r2", "local_dev"]),
});
export type CreateJobResponse = z.infer<typeof CreateJobResponseSchema>;

export const InitMultipartRequestSchema = z.object({
  fileId: z.string().min(1),
});
export type InitMultipartRequest = z.infer<typeof InitMultipartRequestSchema>;

export const InitMultipartResponseSchema = z.object({
  fileId: z.string().min(1),
  objectKey: z.string().min(1),
  uploadId: z.string().min(1).nullable(),
  uploadMode: z.enum(["multipart", "single", "local_dev"]),
  partSizeBytes: z.number().int().positive(),
  totalParts: z.number().int().positive(),
  directPutUrl: z.string().url().nullable().optional(),
  expiresInSeconds: z.number().int().positive(),
});
export type InitMultipartResponse = z.infer<typeof InitMultipartResponseSchema>;

export const SignPartsRequestSchema = z.object({
  fileId: z.string().min(1),
  partNumbers: z.array(z.number().int().min(1).max(10_000)).min(1).max(64),
});
export type SignPartsRequest = z.infer<typeof SignPartsRequestSchema>;

export const SignedPartUrlSchema = z.object({
  partNumber: z.number().int().min(1).max(10_000),
  url: z.string().url(),
  method: z.literal("PUT"),
  expiresInSeconds: z.number().int().positive(),
});
export type SignedPartUrl = z.infer<typeof SignedPartUrlSchema>;

export const SignPartsResponseSchema = z.object({
  fileId: z.string().min(1),
  parts: z.array(SignedPartUrlSchema),
});
export type SignPartsResponse = z.infer<typeof SignPartsResponseSchema>;

export const CompleteFileUploadRequestSchema = z.object({
  fileId: z.string().min(1),
  parts: z
    .array(
      z.object({
        partNumber: z.number().int().min(1).max(10_000),
        etag: z.string().min(1).max(256),
      }),
    )
    .max(10_000),
  clientSha256: z.string().regex(/^[a-f0-9]{64}$/).optional(),
});
export type CompleteFileUploadRequest = z.infer<typeof CompleteFileUploadRequestSchema>;

export const AbortFileUploadRequestSchema = z.object({
  fileId: z.string().min(1),
});
export type AbortFileUploadRequest = z.infer<typeof AbortFileUploadRequestSchema>;

export const JobDetailResponseSchema = z.object({
  job: JobSummarySchema,
  files: z.array(ManifestFileSchema),
  fingerprint: DatasetFingerprintSchema.nullable(),
  recipe: z
    .object({
      recipe: CleaningRecipeSchema,
      recipeSha256: z.string(),
      source: RecipeSourceSchema,
      approved: z.boolean(),
      approvedAt: z.string().datetime().nullable(),
      llmModel: z.string().nullable(),
      promptTokens: z.number().int().nonnegative(),
      completionTokens: z.number().int().nonnegative(),
    })
    .nullable(),
  audit: ComplianceAuditReportSchema.nullable(),
  events: z.array(JobEventSchema),
  lastEventId: z.number().int().nonnegative(),
});
export type JobDetailResponse = z.infer<typeof JobDetailResponseSchema>;

export const ApproveRecipeRequestSchema = z.object({
  rules: z.array(CleaningRuleSchema).max(120),
});
export type ApproveRecipeRequest = z.infer<typeof ApproveRecipeRequestSchema>;

export const DownloadUrlsResponseSchema = z.object({
  jobId: z.string().min(1),
  expiresInSeconds: z.number().int().positive(),
  parquetFiles: z.array(
    z.object({
      fileName: z.string().min(1),
      objectKey: z.string().min(1),
      sizeBytes: z.number().int().nonnegative(),
      rowCount: z.number().int().nonnegative(),
      sha256: z.string().regex(/^[a-f0-9]{64}$/),
      downloadUrl: z.string().url(),
    }),
  ),
  auditReportUrl: z.string().url(),
});
export type DownloadUrlsResponse = z.infer<typeof DownloadUrlsResponseSchema>;

// --- Worker Callback Payloads (Edge <-> Portable Analytical Container) ---

export const WorkerProgressCallbackSchema = z.object({
  jobId: z.string().min(1),
  status: z
    .enum(["profiling", "planning", "awaiting_review", "cleaning", "verifying"])
    .optional(),
  stageProgress: z.number().int().min(0).max(100),
  stage: z.string().min(1).max(64),
  level: EventLevelSchema.default("info"),
  message: z.string().min(1).max(600),
  metrics: z
    .record(z.string(), z.union([z.number(), z.string(), z.boolean()]))
    .optional(),
});
export type WorkerProgressCallback = z.infer<typeof WorkerProgressCallbackSchema>;

export const WorkerFingerprintCallbackSchema = z.object({
  jobId: z.string().min(1),
  fingerprint: DatasetFingerprintSchema,
});
export type WorkerFingerprintCallback = z.infer<typeof WorkerFingerprintCallbackSchema>;

export const WorkerCompleteCallbackSchema = z.object({
  jobId: z.string().min(1),
  audit: ComplianceAuditReportSchema,
  reportObjectKey: z.string().min(1),
});
export type WorkerCompleteCallback = z.infer<typeof WorkerCompleteCallbackSchema>;

export const WorkerFailCallbackSchema = z.object({
  jobId: z.string().min(1),
  errorCode: z.string().min(1).max(64),
  errorMessage: z.string().min(1).max(1000),
});
export type WorkerFailCallback = z.infer<typeof WorkerFailCallbackSchema>;
