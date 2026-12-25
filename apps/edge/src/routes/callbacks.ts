import {
  WorkerCompleteCallbackSchema,
  WorkerFailCallbackSchema,
  WorkerFingerprintCallbackSchema,
  WorkerProgressCallbackSchema,
} from "@qanalysis/contracts";
import { Hono } from "hono";
import type { ZodType } from "zod";
import type { AppEnv } from "../env.js";
import { resolveCallbackBaseUrl, resolveStorageMode } from "../lib/config.js";
import { canonicalJsonStringify, sha256Hex, verifyHmacSignature } from "../lib/crypto.js";
import {
  appendJobEvent,
  getJobRowById,
  isTerminalJobStatus,
  listJobFiles,
  markJobFailed,
  saveFingerprintAndStartPlanning,
  saveJobCompletion,
  saveRecipeAndTransition,
  updateJobProgress,
} from "../lib/db.js";
import { dispatchExecuteJob } from "../lib/dispatcher.js";
import {
  isObjectKeyWithinPrefix,
  jsonError,
  logJson,
  readBoundedText,
} from "../lib/http.js";
import {
  LlmPayloadSizeError,
  LlmPrivacyViolationError,
  planCleaningRecipe,
} from "../lib/llm-planner.js";

const MAX_CALLBACK_BYTES = 2 * 1024 * 1024; // 2 MiB max for metadata callbacks

export const callbacksRouter = new Hono<AppEnv>();

callbacksRouter.use("*", async (c, next) => {
  const secret = c.env.WORKER_SHARED_SECRET?.trim() ?? "";
  if (!secret) {
    return jsonError(
      c,
      503,
      "CALLBACK_SECRET_UNCONFIGURED",
      "WORKER_SHARED_SECRET is not configured",
    );
  }

  const bodyResult = await readBoundedText(c.req.raw, MAX_CALLBACK_BYTES);
  if (!bodyResult.ok) {
    return jsonError(c, 413, bodyResult.code, bodyResult.message);
  }

  const verification = await verifyHmacSignature({
    secret,
    timestampHeader: c.req.header("X-QAnalysis-Timestamp") ?? null,
    signatureHeader: c.req.header("X-QAnalysis-Signature") ?? null,
    rawBody: bodyResult.text,
  });

  if (!verification.valid) {
    logJson("warn", "callback_hmac_rejected", {
      path: c.req.path,
      reason: verification.reason ?? "invalid",
    });
    return jsonError(c, 401, "INVALID_SIGNATURE", "Callback HMAC signature verification failed");
  }

  c.set("verifiedRawBody", bodyResult.text);
  await next();
});

function parseVerifiedBody<T>(
  rawBody: string | undefined,
  schema: ZodType<T>,
): { ok: true; data: T } | { ok: false; code: string; message: string; details?: unknown } {
  if (rawBody === undefined) {
    return { ok: false, code: "MISSING_BODY", message: "Verified callback body missing" };
  }
  let parsedRaw: unknown;
  try {
    parsedRaw = JSON.parse(rawBody);
  } catch {
    return { ok: false, code: "INVALID_JSON", message: "Callback body must be valid JSON" };
  }
  const result = schema.safeParse(parsedRaw);
  if (!result.success) {
    return {
      ok: false,
      code: "VALIDATION_ERROR",
      message: "Callback payload failed schema validation",
      details: result.error.issues.slice(0, 10).map((issue) => ({
        path: issue.path.join("."),
        message: issue.message,
      })),
    };
  }
  return { ok: true, data: result.data };
}

callbacksRouter.post("/progress", async (c) => {
  const parsed = parseVerifiedBody(c.get("verifiedRawBody"), WorkerProgressCallbackSchema);
  if (!parsed.ok) {
    return jsonError(c, 400, parsed.code, parsed.message, parsed.details);
  }

  const job = await getJobRowById(c.env.DB, parsed.data.jobId);
  if (!job) {
    return jsonError(c, 404, "JOB_NOT_FOUND", "Job not found");
  }
  if (isTerminalJobStatus(job.status)) {
    return c.json({ accepted: false, reason: "terminal_status" });
  }

  await updateJobProgress(c.env.DB, {
    jobId: parsed.data.jobId,
    status: parsed.data.status,
    stageProgress: parsed.data.stageProgress,
    stage: parsed.data.stage,
    level: parsed.data.level,
    message: parsed.data.message,
    metrics: parsed.data.metrics,
    now: new Date().toISOString(),
  });

  return c.json({ accepted: true });
});

callbacksRouter.post("/fingerprint", async (c) => {
  const parsed = parseVerifiedBody(c.get("verifiedRawBody"), WorkerFingerprintCallbackSchema);
  if (!parsed.ok) {
    return jsonError(c, 400, parsed.code, parsed.message, parsed.details);
  }

  const { jobId, fingerprint } = parsed.data;
  if (fingerprint.jobId !== jobId) {
    return jsonError(
      c,
      400,
      "JOB_ID_MISMATCH",
      "Fingerprint jobId does not match callback jobId",
    );
  }

  const job = await getJobRowById(c.env.DB, jobId);
  if (!job) {
    return jsonError(c, 404, "JOB_NOT_FOUND", "Job not found");
  }
  if (isTerminalJobStatus(job.status)) {
    return c.json({ accepted: false, reason: "terminal_status" });
  }

  const fingerprintJson = JSON.stringify(fingerprint);
  const fingerprintBytes = new TextEncoder().encode(fingerprintJson).byteLength;
  const now = new Date().toISOString();

  await saveFingerprintAndStartPlanning(c.env.DB, {
    jobId,
    fingerprint,
    fingerprintJson,
    byteSize: fingerprintBytes,
    now,
  });

  let planResult;
  try {
    planResult = await planCleaningRecipe(fingerprint, c.env);
  } catch (error) {
    if (error instanceof LlmPrivacyViolationError || error instanceof LlmPayloadSizeError) {
      await markJobFailed(c.env.DB, {
        jobId,
        errorCode: error.code,
        errorMessage: error.message,
        now: new Date().toISOString(),
      });
      return jsonError(c, 422, error.code, error.message);
    }
    throw error;
  }

  const recipeSha256 = await sha256Hex(canonicalJsonStringify(planResult.recipe));
  const autoApply = job.mode === "auto_apply";
  const nextStatus = autoApply ? "cleaning" : "awaiting_review";
  const nextProgress = autoApply ? 45 : 40;
  const planNow = new Date().toISOString();

  await saveRecipeAndTransition(c.env.DB, {
    jobId,
    recipe: planResult.recipe,
    recipeJson: JSON.stringify(planResult.recipe),
    recipeSha256,
    source: planResult.source,
    approved: autoApply,
    llmModel: planResult.llmModel,
    promptTokens: planResult.promptTokens,
    completionTokens: planResult.completionTokens,
    nextStatus,
    nextProgress,
    now: planNow,
  });

  await appendJobEvent(c.env.DB, {
    jobId,
    stage: autoApply ? "cleaning" : "awaiting_review",
    level: "metric",
    message: autoApply
      ? `Planned ${planResult.recipe.rules.length} rule(s) via ${planResult.source}; auto-applying.`
      : `Planned ${planResult.recipe.rules.length} rule(s) via ${planResult.source}; awaiting review.`,
    metrics: {
      plannerSource: planResult.source,
      ruleCount: planResult.recipe.rules.length,
      fingerprintBytes: planResult.fingerprintBytes,
      promptTokens: planResult.promptTokens,
      completionTokens: planResult.completionTokens,
    },
    createdAt: planNow,
  });

  let dispatched = false;
  if (autoApply) {
    const fileRows = await listJobFiles(c.env.DB, jobId);
    const storageMode = resolveStorageMode(c.env);
    const callbackBaseUrl = resolveCallbackBaseUrl(c.env, new URL(c.req.url).origin);
    const dispatchResult = await dispatchExecuteJob(c.env, {
      jobId,
      datasetName: job.dataset_name,
      storageMode,
      bucketName: c.env.R2_BUCKET_NAME,
      inputPrefix: job.input_prefix,
      outputPrefix: job.output_prefix,
      artifactPrefix: job.artifact_prefix,
      inputManifestSha256: job.input_manifest_sha256 ?? "",
      recipeSha256,
      recipe: planResult.recipe,
      fingerprint,
      plannerSource: planResult.source,
      llmModel: planResult.llmModel,
      llmPromptTokens: planResult.promptTokens,
      llmCompletionTokens: planResult.completionTokens,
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
    dispatched = dispatchResult.dispatched;
  }

  return c.json({
    accepted: true,
    status: nextStatus,
    plannerSource: planResult.source,
    recipeSha256,
    ruleCount: planResult.recipe.rules.length,
    dispatched,
  });
});

callbacksRouter.post("/complete", async (c) => {
  const parsed = parseVerifiedBody(c.get("verifiedRawBody"), WorkerCompleteCallbackSchema);
  if (!parsed.ok) {
    return jsonError(c, 400, parsed.code, parsed.message, parsed.details);
  }

  const { jobId, audit, reportObjectKey } = parsed.data;
  if (audit.jobId !== jobId) {
    return jsonError(c, 400, "JOB_ID_MISMATCH", "Audit jobId does not match callback jobId");
  }
  if (!isObjectKeyWithinPrefix(reportObjectKey, `artifacts/${jobId}/`)) {
    return jsonError(
      c,
      400,
      "INVALID_REPORT_KEY",
      "reportObjectKey must reside inside job artifacts prefix",
    );
  }
  for (const outputFile of audit.outputFiles) {
    if (!isObjectKeyWithinPrefix(outputFile.objectKey, `clean/${jobId}/`)) {
      return jsonError(
        c,
        400,
        "INVALID_OUTPUT_KEY",
        "All output Parquet object keys must reside inside job clean prefix",
      );
    }
  }

  const job = await getJobRowById(c.env.DB, jobId);
  if (!job) {
    return jsonError(c, 404, "JOB_NOT_FOUND", "Job not found");
  }
  if (job.status === "cancelled") {
    return c.json({ accepted: false, reason: "cancelled" });
  }

  await saveJobCompletion(c.env.DB, {
    jobId,
    audit,
    auditJson: JSON.stringify(audit),
    reportObjectKey,
    parquetManifestJson: JSON.stringify(audit.outputFiles),
    now: new Date().toISOString(),
  });

  logJson("info", "job_completed", {
    jobId,
    rowsInput: audit.metrics.rowsInput,
    rowsOutput: audit.metrics.rowsOutput,
    qualityScoreBefore: audit.metrics.qualityScoreBefore,
    qualityScoreAfter: audit.metrics.qualityScoreAfter,
  });

  return c.json({ accepted: true, status: "completed" });
});

callbacksRouter.post("/fail", async (c) => {
  const parsed = parseVerifiedBody(c.get("verifiedRawBody"), WorkerFailCallbackSchema);
  if (!parsed.ok) {
    return jsonError(c, 400, parsed.code, parsed.message, parsed.details);
  }

  const job = await getJobRowById(c.env.DB, parsed.data.jobId);
  if (!job) {
    return jsonError(c, 404, "JOB_NOT_FOUND", "Job not found");
  }

  await markJobFailed(c.env.DB, {
    jobId: parsed.data.jobId,
    errorCode: parsed.data.errorCode,
    errorMessage: parsed.data.errorMessage,
    now: new Date().toISOString(),
  });

  logJson("error", "job_failed_callback", {
    jobId: parsed.data.jobId,
    errorCode: parsed.data.errorCode,
  });

  return c.json({ accepted: true, status: "failed" });
});
