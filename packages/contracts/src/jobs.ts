import { z } from "zod";

export const JobModeSchema = z.enum(["auto_apply", "review_rules"]);
export type JobMode = z.infer<typeof JobModeSchema>;

export const JobStatusSchema = z.enum([
  "created",
  "uploading",
  "profiling",
  "planning",
  "awaiting_review",
  "cleaning",
  "verifying",
  "completed",
  "failed",
  "cancelled",
  "expired",
]);
export type JobStatus = z.infer<typeof JobStatusSchema>;

export const SupportedFileFormatSchema = z.enum([
  "csv",
  "tsv",
  "xlsx",
  "parquet",
  "jsonl",
  "json",
  "zip",
  "gz",
]);
export type SupportedFileFormat = z.infer<typeof SupportedFileFormatSchema>;

export const UploadModeSchema = z.enum(["multipart", "single", "local_dev"]);
export type UploadMode = z.infer<typeof UploadModeSchema>;

export const FileUploadStatusSchema = z.enum([
  "pending",
  "uploading",
  "completed",
  "aborted",
  "failed",
]);
export type FileUploadStatus = z.infer<typeof FileUploadStatusSchema>;

export const EventLevelSchema = z.enum(["info", "warning", "error", "metric"]);
export type EventLevel = z.infer<typeof EventLevelSchema>;

export const JobEventSchema = z.object({
  id: z.number().int().nonnegative(),
  jobId: z.string().min(1),
  stage: z.string().min(1),
  level: EventLevelSchema,
  message: z.string().min(1).max(1000),
  metrics: z.record(z.string(), z.union([z.number(), z.string(), z.boolean()])).optional(),
  createdAt: z.string().datetime(),
});
export type JobEvent = z.infer<typeof JobEventSchema>;

export const ManifestFileSchema = z.object({
  id: z.string().min(1),
  relativePath: z.string().min(1).max(512),
  fileName: z.string().min(1).max(255),
  contentType: z.string().min(1).max(128),
  fileFormat: SupportedFileFormatSchema,
  sizeBytes: z.number().int().nonnegative(),
  partSizeBytes: z.number().int().positive(),
  totalParts: z.number().int().positive(),
  objectKey: z.string().min(1),
  uploadMode: UploadModeSchema,
  status: FileUploadStatusSchema,
  uploadedBytes: z.number().int().nonnegative(),
  etag: z.string().nullable().optional(),
  clientSha256: z.string().regex(/^[a-f0-9]{64}$/).nullable().optional(),
  parentFileId: z.string().nullable().optional(),
  updatedAt: z.string().datetime(),
});
export type ManifestFile = z.infer<typeof ManifestFileSchema>;

export const JobSummarySchema = z.object({
  id: z.string().min(1),
  datasetName: z.string().min(1).max(160),
  mode: JobModeSchema,
  status: JobStatusSchema,
  stageProgress: z.number().int().min(0).max(100),
  totalFiles: z.number().int().nonnegative(),
  totalBytes: z.number().int().nonnegative(),
  uploadedFiles: z.number().int().nonnegative(),
  uploadedBytes: z.number().int().nonnegative(),
  qualityScoreBefore: z.number().min(0).max(100).nullable(),
  qualityScoreAfter: z.number().min(0).max(100).nullable(),
  anomaliesCaught: z.number().int().nonnegative(),
  piiFieldsDetected: z.number().int().nonnegative(),
  piiValuesMasked: z.number().int().nonnegative(),
  rowsInput: z.number().int().nonnegative().nullable(),
  rowsOutput: z.number().int().nonnegative().nullable(),
  rowsDeduplicated: z.number().int().nonnegative().nullable(),
  outputParquetBytes: z.number().int().nonnegative().nullable(),
  plannerMode: z.string().nullable(),
  llmPromptTokens: z.number().int().nonnegative(),
  llmCompletionTokens: z.number().int().nonnegative(),
  inputManifestSha256: z.string().nullable(),
  recipeSha256: z.string().nullable(),
  outputSha256: z.string().nullable(),
  errorCode: z.string().nullable(),
  errorMessage: z.string().nullable(),
  expiresAt: z.string().datetime(),
  createdAt: z.string().datetime(),
  updatedAt: z.string().datetime(),
});
export type JobSummary = z.infer<typeof JobSummarySchema>;

/** Sanitize user-provided relative paths against traversal and control characters. */
export function sanitizeRelativePath(rawPath: string): string {
  const normalized = rawPath.replace(/\\/g, "/").replace(/^\/+/, "").trim();
  if (!normalized || normalized.length > 512) {
    throw new Error("Invalid relative path length");
  }
  if (/[\x00-\x1f\x7f]/.test(normalized)) {
    throw new Error("Control characters are forbidden in file paths");
  }
  const segments = normalized.split("/").filter(Boolean);
  if (segments.length === 0) {
    throw new Error("Empty file path");
  }
  for (const seg of segments) {
    if (seg === "." || seg === "..") {
      throw new Error("Path traversal segments are forbidden");
    }
    if (seg.includes(":")) {
      throw new Error("Drive letters or colons are forbidden in relative paths");
    }
  }
  return segments.join("/");
}

export function detectFileFormat(fileName: string): SupportedFileFormat | null {
  const lower = fileName.toLowerCase();
  if (lower.endsWith(".zip")) return "zip";
  if (
    lower.endsWith(".csv.gz") ||
    lower.endsWith(".tsv.gz") ||
    lower.endsWith(".jsonl.gz") ||
    lower.endsWith(".ndjson.gz") ||
    lower.endsWith(".json.gz")
  ) {
    return "gz";
  }
  if (lower.endsWith(".csv")) return "csv";
  if (lower.endsWith(".tsv")) return "tsv";
  if (lower.endsWith(".xlsx")) return "xlsx";
  if (lower.endsWith(".parquet")) return "parquet";
  if (lower.endsWith(".jsonl") || lower.endsWith(".ndjson")) return "jsonl";
  if (lower.endsWith(".json")) return "json";
  return null;
}

/** R2 limits: min part size 5 MiB (except last), max 5 GiB, max 10,000 parts. */
export const R2_MIN_PART_SIZE = 5 * 1024 * 1024;
export const R2_DEFAULT_PART_SIZE = 8 * 1024 * 1024;
export const R2_LARGE_PART_SIZE = 64 * 1024 * 1024;
export const R2_XLARGE_PART_SIZE = 128 * 1024 * 1024;
export const R2_MAX_PARTS = 9_500;
export const R2_SINGLE_UPLOAD_THRESHOLD = 5 * 1024 * 1024;

export function computeAdaptivePartSize(fileSizeBytes: number): {
  partSizeBytes: number;
  totalParts: number;
} {
  if (fileSizeBytes <= 0) {
    return { partSizeBytes: R2_DEFAULT_PART_SIZE, totalParts: 1 };
  }
  let partSize = R2_DEFAULT_PART_SIZE;
  if (fileSizeBytes >= 10 * 1024 * 1024 * 1024) {
    partSize = R2_XLARGE_PART_SIZE;
  } else if (fileSizeBytes >= 1024 * 1024 * 1024) {
    partSize = R2_LARGE_PART_SIZE;
  }
  while (Math.ceil(fileSizeBytes / partSize) > R2_MAX_PARTS) {
    partSize *= 2;
  }
  const totalParts = Math.max(1, Math.ceil(fileSizeBytes / partSize));
  return { partSizeBytes: partSize, totalParts };
}
