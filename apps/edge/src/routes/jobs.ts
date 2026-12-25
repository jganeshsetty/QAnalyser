import {
  ApproveRecipeRequestSchema,
  CleaningRecipeSchema,
  CreateJobRequestSchema,
  computeAdaptivePartSize,
  detectFileFormat,
  R2_SINGLE_UPLOAD_THRESHOLD,
  sanitizeRelativePath,
  type DatasetFingerprint,
  type JobSummary,
  type RecipeSource,
  type UploadMode,
} from "@qanalysis/contracts";
import { Hono } from "hono";
import { z } from "zod";
import type { AppEnv } from "../env.js";
import { resolveCallbackBaseUrl, resolveStorageMode } from "../lib/config.js";
import {
  canonicalJsonStringify,
  generateJobToken,
  sha256Hex,
  timingSafeEqualStrings,
} from "../lib/crypto.js";
import {
  appendJobEvent,
  createJobWithFiles,
  getJobDetail,
  getJobFingerprint,
  getJobRecipe,
  getJobRowById,
  listJobFiles,
  mapFileRowToManifest,
  mapJobRowToSummary,
  markJobCancelled,
  saveRecipeAndTransition,
} from "../lib/db.js";
import { dispatchExecuteJob } from "../lib/dispatcher.js";
import {
  authorizeJobRequest,
  jsonError,
  logJson,
  parseBoundedJson,
} from "../lib/http.js";
import { validateRecipeAgainstFingerprint } from "../lib/llm-planner.js";
import { ACTIVE_EXPIRY_MS, purgeJobR2Resources } from "../lib/r2-cleanup.js";

const MAX_BATCH_BYTES = 500 * 1024 * 1024 * 1024; // 500 GiB safety cap per job
const JOB_EXPIRY_MS = ACTIVE_EXPIRY_MS; // 12 hours (24h R2 lifecycle rule is fallback safety net)

const LookupJobsRequestSchema = z.object({
  credentials: z
    .array(
      z.object({
        jobId: z.string().min(1).max(128),
        jobToken: z.string().min(32).max(256),
      }),
    )
    .max(50),
});

export const jobsRouter = new Hono<AppEnv>();

jobsRouter.post("/", async (c) => {
  const storageMode = resolveStorageMode(c.env);
  const parsed = await parseBoundedJson(c, CreateJobRequestSchema);
  if (!parsed.ok) return parsed.response;

  const { datasetName, mode, files: inputFiles } = parsed.data;
  const seenPaths = new Set<string>();
  const preparedFiles: Array<{
    id: string;
    relativePath: string;
    fileName: string;
    contentType: string;
    fileFormat: "csv" | "tsv" | "parquet" | "jsonl" | "json";
    sizeBytes: number;
    partSizeBytes: number;
    totalParts: number;
    objectKey: string;
    uploadMode: UploadMode;
    clientSha256: string | null;
  }> = [];

  const jobId = crypto.randomUUID();
  let totalBytes = 0;

  for (const inputFile of inputFiles) {
    let sanitizedPath: string;
    try {
      sanitizedPath = sanitizeRelativePath(inputFile.relativePath);
    } catch (error) {
      return jsonError(
        c,
        400,
        "INVALID_FILE_PATH",
        error instanceof Error ? error.message : "Invalid file path",
      );
    }

    if (seenPaths.has(sanitizedPath)) {
      return jsonError(
        c,
        400,
        "DUPLICATE_FILE_PATH",
        `Duplicate relative path in job manifest: ${sanitizedPath}`,
      );
    }
    seenPaths.add(sanitizedPath);

    const fileFormat = detectFileFormat(sanitizedPath);
    if (!fileFormat) {
      return jsonError(
        c,
        400,
        "UNSUPPORTED_FILE_FORMAT",
        `Unsupported file format for "${sanitizedPath}". Supported: csv, tsv, parquet, jsonl, ndjson, json.`,
      );
    }

    totalBytes += inputFile.sizeBytes;
    if (totalBytes > MAX_BATCH_BYTES) {
      return jsonError(
        c,
        400,
        "BATCH_SIZE_EXCEEDED",
        "Total dataset size exceeds maximum job limit",
      );
    }

    const { partSizeBytes, totalParts } = computeAdaptivePartSize(inputFile.sizeBytes);
    const uploadMode: UploadMode =
      storageMode === "local_dev"
        ? "local_dev"
        : inputFile.sizeBytes < R2_SINGLE_UPLOAD_THRESHOLD
          ? "single"
          : "multipart";

    const fileName = sanitizedPath.split("/").pop() ?? sanitizedPath;
    preparedFiles.push({
      id: crypto.randomUUID(),
      relativePath: sanitizedPath,
      fileName: fileName.slice(0, 255),
      contentType: inputFile.contentType.slice(0, 128),
      fileFormat,
      sizeBytes: inputFile.sizeBytes,
      partSizeBytes,
      totalParts,
      objectKey: `raw/${jobId}/${sanitizedPath}`,
      uploadMode,
      clientSha256: inputFile.clientSha256 ?? null,
    });
  }

  const jobToken = generateJobToken(32);
  const tokenHash = await sha256Hex(jobToken);
  const nowDate = new Date();
  const now = nowDate.toISOString();
  const expiresAt = new Date(nowDate.getTime() + JOB_EXPIRY_MS).toISOString();

  await createJobWithFiles(c.env.DB, {
    id: jobId,
    tokenHash,
    datasetName,
    mode,
    totalFiles: preparedFiles.length,
    totalBytes,
    inputPrefix: `raw/${jobId}/`,
    outputPrefix: `clean/${jobId}/`,
    artifactPrefix: `artifacts/${jobId}/`,
    expiresAt,
    now,
    files: preparedFiles,
  });

  const [jobRow, fileRows] = await Promise.all([
    getJobRowById(c.env.DB, jobId),
    listJobFiles(c.env.DB, jobId),
  ]);
  if (!jobRow) {
    return jsonError(c, 500, "JOB_CREATE_READ_FAILED", "Created job could not be loaded");
  }

  logJson("info", "job_created", {
    jobId,
    mode,
    storageMode,
    totalFiles: preparedFiles.length,
    totalBytes,
  });

  return c.json(
    {
      job: mapJobRowToSummary(jobRow),
      jobToken,
      files: fileRows.map(mapFileRowToManifest),
      storageMode,
    },
    201,
  );
});

jobsRouter.post("/lookup", async (c) => {
  const parsed = await parseBoundedJson(c, LookupJobsRequestSchema);
  if (!parsed.ok) return parsed.response;

  const jobs: JobSummary[] = [];
  const seenIds = new Set<string>();

  for (const credential of parsed.data.credentials) {
    if (seenIds.has(credential.jobId)) continue;
    seenIds.add(credential.jobId);

    const row = await getJobRowById(c.env.DB, credential.jobId);
    if (!row) continue;

    const providedHash = await sha256Hex(credential.jobToken);
    const valid = await timingSafeEqualStrings(providedHash, row.token_hash);
    if (valid) {
      jobs.push(mapJobRowToSummary(row));
    }
  }

  return c.json({ jobs });
});

jobsRouter.get("/:jobId", async (c) => {
  const jobId = c.req.param("jobId");
  const auth = await authorizeJobRequest(c, jobId);
  if (!auth.ok) return auth.response;

  const rawSince = c.req.query("sinceEventId");
  const parsedSince = rawSince ? Number.parseInt(rawSince, 10) : 0;
  const sinceEventId = Number.isFinite(parsedSince) && parsedSince >= 0 ? parsedSince : 0;

  const detail = await getJobDetail(c.env.DB, auth.job, sinceEventId);
  return c.json(detail);
});

jobsRouter.delete("/:jobId", async (c) => {
  const jobId = c.req.param("jobId");
  const auth = await authorizeJobRequest(c, jobId);
  if (!auth.ok) return auth.response;

  const files = await listJobFiles(c.env.DB, jobId);
  const { abortedUploads, deletedObjects } = await purgeJobR2Resources(
    c.env.DATASETS_BUCKET,
    auth.job,
    files,
  );

  const now = new Date().toISOString();
  await markJobCancelled(c.env.DB, { jobId, now });
  await appendJobEvent(c.env.DB, {
    jobId,
    stage: "cancelled",
    level: "info",
    message: `Job cancelled and ${deletedObjects} stored object(s) deleted.`,
    metrics: { abortedUploads, deletedObjects },
    createdAt: now,
  });

  logJson("info", "job_cancelled", { jobId, abortedUploads, deletedObjects });

  return c.json({
    jobId,
    status: "cancelled",
    abortedUploads,
    deletedObjects,
  });
});

jobsRouter.post("/:jobId/recipe/approve", async (c) => {
  const jobId = c.req.param("jobId");
  const auth = await authorizeJobRequest(c, jobId);
  if (!auth.ok) return auth.response;

  if (auth.job.status !== "awaiting_review") {
    return jsonError(
      c,
      409,
      "INVALID_JOB_STATE",
      `Recipe can only be approved while job is awaiting_review (current: ${auth.job.status})`,
    );
  }

  const parsed = await parseBoundedJson(c, ApproveRecipeRequestSchema);
  if (!parsed.ok) return parsed.response;

  const [fingerprintRow, existingRecipeRow, fileRows] = await Promise.all([
    getJobFingerprint(c.env.DB, jobId),
    getJobRecipe(c.env.DB, jobId),
    listJobFiles(c.env.DB, jobId),
  ]);

  if (!fingerprintRow) {
    return jsonError(c, 409, "FINGERPRINT_MISSING", "Job fingerprint is not yet available");
  }

  const fingerprint = JSON.parse(fingerprintRow.fingerprint_json) as DatasetFingerprint;
  const existingRecipe = existingRecipeRow
    ? (JSON.parse(existingRecipeRow.recipe_json) as { summary?: string; rules?: unknown })
    : null;

  const candidateRecipe = {
    schemaVersion: "1.0" as const,
    jobId,
    summary:
      existingRecipe?.summary && existingRecipe.summary.length >= 4
        ? existingRecipe.summary
        : `User-approved cleaning recipe containing ${parsed.data.rules.length} whitelisted rule(s).`,
    rules: parsed.data.rules,
    outputCompression: "zstd" as const,
    outputFormat: "parquet" as const,
    safetyGuarantee: {
      containsRawSql: false as const,
      whitelistedOpsOnly: true as const,
    },
  };

  const validatedSchema = CleaningRecipeSchema.safeParse(candidateRecipe);
  if (!validatedSchema.success) {
    return jsonError(
      c,
      400,
      "INVALID_RECIPE",
      "Approved recipe failed strict CleaningRecipeSchema validation",
      validatedSchema.error.issues.slice(0, 10).map((issue) => ({
        path: issue.path.join("."),
        message: issue.message,
      })),
    );
  }

  const columnValidation = validateRecipeAgainstFingerprint(validatedSchema.data, fingerprint);
  if (!columnValidation.valid) {
    return jsonError(
      c,
      400,
      "INVALID_RECIPE_RULES",
      "Approved recipe contains invalid operations or unknown columns",
      columnValidation.errors.slice(0, 10),
    );
  }

  const recipeJson = canonicalJsonStringify(validatedSchema.data);
  const recipeSha256 = await sha256Hex(recipeJson);
  const unchanged =
    existingRecipeRow !== null && existingRecipeRow.recipe_sha256 === recipeSha256;
  const source: RecipeSource =
    existingRecipeRow !== null && existingRecipeRow.recipe_sha256 === recipeSha256
      ? existingRecipeRow.source
      : "user_edited";

  const now = new Date().toISOString();
  await saveRecipeAndTransition(c.env.DB, {
    jobId,
    recipe: validatedSchema.data,
    recipeJson: JSON.stringify(validatedSchema.data),
    recipeSha256,
    source,
    approved: true,
    llmModel: existingRecipeRow?.llm_model ?? null,
    promptTokens: existingRecipeRow?.prompt_tokens ?? 0,
    completionTokens: existingRecipeRow?.completion_tokens ?? 0,
    nextStatus: "cleaning",
    nextProgress: 45,
    now,
  });

  await appendJobEvent(c.env.DB, {
    jobId,
    stage: "approved",
    level: "info",
    message: `Approved ${validatedSchema.data.rules.filter((r) => r.enabled).length} enabled cleaning rule(s) (${recipeSha256.slice(0, 12)}).`,
    metrics: {
      totalRules: validatedSchema.data.rules.length,
      enabledRules: validatedSchema.data.rules.filter((r) => r.enabled).length,
      userEdited: !unchanged,
    },
    createdAt: now,
  });

  const storageMode = resolveStorageMode(c.env);
  const callbackBaseUrl = resolveCallbackBaseUrl(c.env, new URL(c.req.url).origin);

  const dispatchResult = await dispatchExecuteJob(c.env, {
    jobId,
    datasetName: auth.job.dataset_name,
    storageMode,
    bucketName: c.env.R2_BUCKET_NAME,
    inputPrefix: auth.job.input_prefix,
    outputPrefix: auth.job.output_prefix,
    artifactPrefix: auth.job.artifact_prefix,
    inputManifestSha256: auth.job.input_manifest_sha256 ?? "",
    recipeSha256,
    recipe: validatedSchema.data,
    fingerprint,
    plannerSource: source,
    llmModel: existingRecipeRow?.llm_model ?? null,
    llmPromptTokens: existingRecipeRow?.prompt_tokens ?? 0,
    llmCompletionTokens: existingRecipeRow?.completion_tokens ?? 0,
    files: fileRows.map((file) => ({
      fileId: file.id,
      relativePath: file.relative_path,
      fileName: file.file_name,
      fileFormat: file.file_format,
      objectKey: file.object_key,
      sizeBytes: file.size_bytes,
      etag: file.etag,
      clientSha256: file.client_sha256,
    })),
    callbackBaseUrl,
  });

  const refreshedJob = await getJobRowById(c.env.DB, jobId);
  if (!refreshedJob) {
    return jsonError(c, 500, "JOB_LOAD_FAILED", "Job could not be loaded after recipe approval");
  }

  return c.json({
    job: mapJobRowToSummary(refreshedJob),
    recipeSha256,
    approved: true as const,
    dispatched: dispatchResult.dispatched,
  });
});
