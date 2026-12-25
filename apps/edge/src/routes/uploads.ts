import {
  AbortFileUploadRequestSchema,
  CompleteFileUploadRequestSchema,
  InitMultipartRequestSchema,
  SignPartsRequestSchema,
} from "@qanalysis/contracts";
import { Hono } from "hono";
import type { AppEnv } from "../env.js";
import {
  isProduction,
  resolveCallbackBaseUrl,
  resolveStorageMode,
} from "../lib/config.js";
import { canonicalJsonStringify, sha256Hex } from "../lib/crypto.js";
import {
  appendJobEvent,
  getJobFile,
  getJobRowById,
  isTerminalJobStatus,
  listJobFiles,
  mapFileRowToManifest,
  mapJobRowToSummary,
  markFileAborted,
  markFileCompleted,
  markFileUploading,
  markJobProfiling,
  updateJobUploadProgress,
} from "../lib/db.js";
import { dispatchProfileJob } from "../lib/dispatcher.js";
import {
  authorizeJobRequest,
  jsonError,
  logJson,
  parseBoundedJson,
} from "../lib/http.js";
import { signMultipartPartPutUrl, signSinglePutUrl } from "../lib/r2-signer.js";

const UPLOAD_URL_TTL_SECONDS = 3600;

export const uploadsRouter = new Hono<AppEnv>();

function getPartObjectKey(jobId: string, fileId: string, partNumber: number): string {
  return `raw/${jobId}/.parts/${fileId}/${partNumber}`;
}

function stripQuotes(etag: string): string {
  return etag.trim().replace(/^"+|"+$/g, "");
}

async function deletePartsPrefix(bucket: R2Bucket, jobId: string, fileId: string): Promise<void> {
  const prefix = `raw/${jobId}/.parts/${fileId}/`;
  let cursor: string | undefined;
  while (true) {
    const listed = await bucket.list({ prefix, cursor, limit: 1000 });
    const keys = listed.objects.map((obj) => obj.key);
    if (keys.length > 0) {
      await bucket.delete(keys);
    }
    if (!listed.truncated) {
      break;
    }
    cursor = listed.cursor;
  }
}

function createKnownLengthStream(totalBytes: number): {
  readable: ReadableStream<Uint8Array>;
  writable: WritableStream<Uint8Array>;
} {
  if (typeof FixedLengthStream === "function") {
    return new FixedLengthStream(totalBytes);
  }
  return new TransformStream<Uint8Array, Uint8Array>();
}

uploadsRouter.post("/init", async (c) => {
  const jobId = c.req.param("jobId") ?? "";
  const auth = await authorizeJobRequest(c, jobId);
  if (!auth.ok) return auth.response;

  if (isTerminalJobStatus(auth.job.status)) {
    return jsonError(
      c,
      409,
      "JOB_NOT_UPLOADABLE",
      `Cannot initialize uploads for job in terminal status "${auth.job.status}"`,
    );
  }

  const parsed = await parseBoundedJson(c, InitMultipartRequestSchema);
  if (!parsed.ok) return parsed.response;

  const file = await getJobFile(c.env.DB, jobId, parsed.data.fileId);
  if (!file) {
    return jsonError(c, 404, "FILE_NOT_FOUND", "File not found in job manifest");
  }
  if (file.status === "completed") {
    return jsonError(c, 409, "FILE_ALREADY_COMPLETED", "File upload is already completed");
  }

  const storageMode = resolveStorageMode(c.env);
  const now = new Date().toISOString();
  const origin = new URL(c.req.url).origin;

  if (storageMode === "local_dev") {
    await markFileUploading(c.env.DB, {
      jobId,
      fileId: file.id,
      uploadId: null,
      now,
    });
    const directPutUrl =
      file.total_parts === 1
        ? `${origin}/api/jobs/${encodeURIComponent(jobId)}/uploads/local/${encodeURIComponent(file.id)}/1`
        : null;

    return c.json({
      fileId: file.id,
      objectKey: file.object_key,
      uploadId: null,
      uploadMode: "local_dev" as const,
      partSizeBytes: file.part_size_bytes,
      totalParts: file.total_parts,
      directPutUrl,
      expiresInSeconds: UPLOAD_URL_TTL_SECONDS,
    });
  }

  if (file.upload_mode === "single") {
    const signed = await signSinglePutUrl({
      env: c.env,
      objectKey: file.object_key,
      contentType: file.content_type,
      expiresInSeconds: UPLOAD_URL_TTL_SECONDS,
    });
    await markFileUploading(c.env.DB, {
      jobId,
      fileId: file.id,
      uploadId: null,
      now,
    });
    return c.json({
      fileId: file.id,
      objectKey: file.object_key,
      uploadId: null,
      uploadMode: "single" as const,
      partSizeBytes: file.part_size_bytes,
      totalParts: file.total_parts,
      directPutUrl: signed.url,
      expiresInSeconds: signed.expiresInSeconds,
    });
  }

  const multipart = await c.env.DATASETS_BUCKET.createMultipartUpload(file.object_key, {
    httpMetadata: { contentType: file.content_type },
  });

  await markFileUploading(c.env.DB, {
    jobId,
    fileId: file.id,
    uploadId: multipart.uploadId,
    now,
  });

  return c.json({
    fileId: file.id,
    objectKey: file.object_key,
    uploadId: multipart.uploadId,
    uploadMode: "multipart" as const,
    partSizeBytes: file.part_size_bytes,
    totalParts: file.total_parts,
    directPutUrl: null,
    expiresInSeconds: UPLOAD_URL_TTL_SECONDS,
  });
});

uploadsRouter.post("/sign-parts", async (c) => {
  const jobId = c.req.param("jobId") ?? "";
  const auth = await authorizeJobRequest(c, jobId);
  if (!auth.ok) return auth.response;
  if (isTerminalJobStatus(auth.job.status)) {
    return jsonError(
      c,
      409,
      "JOB_NOT_UPLOADABLE",
      `Cannot sign upload parts while job is ${auth.job.status}`,
    );
  }

  const parsed = await parseBoundedJson(c, SignPartsRequestSchema);
  if (!parsed.ok) return parsed.response;

  const file = await getJobFile(c.env.DB, jobId, parsed.data.fileId);
  if (!file) {
    return jsonError(c, 404, "FILE_NOT_FOUND", "File not found in job manifest");
  }
  if (file.status === "completed") {
    return jsonError(c, 409, "FILE_ALREADY_COMPLETED", "File upload is already completed");
  }

  for (const partNumber of parsed.data.partNumbers) {
    if (partNumber < 1 || partNumber > file.total_parts) {
      return jsonError(
        c,
        400,
        "INVALID_PART_NUMBER",
        `Part number ${partNumber} is outside valid range 1..${file.total_parts}`,
      );
    }
  }

  const storageMode = resolveStorageMode(c.env);
  const origin = new URL(c.req.url).origin;

  if (storageMode === "local_dev") {
    const parts = parsed.data.partNumbers.map((partNumber) => ({
      partNumber,
      url: `${origin}/api/jobs/${encodeURIComponent(jobId)}/uploads/local/${encodeURIComponent(file.id)}/${partNumber}`,
      method: "PUT" as const,
      expiresInSeconds: UPLOAD_URL_TTL_SECONDS,
    }));
    return c.json({ fileId: file.id, parts });
  }

  if (file.upload_mode !== "multipart" || !file.upload_id) {
    return jsonError(
      c,
      409,
      "MULTIPART_NOT_INITIALIZED",
      "Multipart upload must be initialized before signing parts",
    );
  }

  const uploadId = file.upload_id;
  const parts = await Promise.all(
    parsed.data.partNumbers.map(async (partNumber) => {
      const signed = await signMultipartPartPutUrl({
        env: c.env,
        objectKey: file.object_key,
        uploadId,
        partNumber,
        expiresInSeconds: UPLOAD_URL_TTL_SECONDS,
      });
      return {
        partNumber,
        url: signed.url,
        method: "PUT" as const,
        expiresInSeconds: signed.expiresInSeconds,
      };
    }),
  );

  return c.json({ fileId: file.id, parts });
});

uploadsRouter.put("/local/:fileId/:partNumber", async (c) => {
  const storageMode = resolveStorageMode(c.env);
  if (isProduction(c.env) || storageMode !== "local_dev") {
    return jsonError(
      c,
      403,
      "LOCAL_UPLOAD_FORBIDDEN",
      "Local upload proxy endpoint is disabled outside local_dev mode",
    );
  }

  const jobId = c.req.param("jobId") ?? "";
  const auth = await authorizeJobRequest(c, jobId);
  if (!auth.ok) return auth.response;
  if (isTerminalJobStatus(auth.job.status)) {
    return jsonError(
      c,
      409,
      "JOB_NOT_UPLOADABLE",
      `Cannot upload parts while job is ${auth.job.status}`,
    );
  }

  const fileId = c.req.param("fileId");
  const partNumberRaw = c.req.param("partNumber");
  if (!/^\d+$/.test(partNumberRaw)) {
    return jsonError(c, 400, "INVALID_PART_NUMBER", "Part number must be a positive integer");
  }
  const partNumber = Number.parseInt(partNumberRaw, 10);

  const file = await getJobFile(c.env.DB, jobId, fileId);
  if (!file) {
    return jsonError(c, 404, "FILE_NOT_FOUND", "File not found in job manifest");
  }
  if (partNumber < 1 || partNumber > file.total_parts) {
    return jsonError(
      c,
      400,
      "INVALID_PART_NUMBER",
      `Part number ${partNumber} is outside valid range 1..${file.total_parts}`,
    );
  }

  const maxAllowedPartBytes = file.part_size_bytes + 1024;
  const contentLengthRaw = c.req.header("Content-Length");
  const declaredLength =
    contentLengthRaw !== undefined ? Number.parseInt(contentLengthRaw, 10) : null;

  if (declaredLength !== null && (!Number.isFinite(declaredLength) || declaredLength < 0)) {
    return jsonError(c, 400, "INVALID_CONTENT_LENGTH", "Content-Length header is invalid");
  }
  if (declaredLength !== null && declaredLength > maxAllowedPartBytes) {
    return jsonError(
      c,
      413,
      "PART_TOO_LARGE",
      `Part size exceeds allowed limit of ${file.part_size_bytes} bytes`,
    );
  }

  const partKey = getPartObjectKey(jobId, file.id, partNumber);
  let stored: R2Object | null;

  if (declaredLength === 0 || c.req.raw.body === null) {
    stored = await c.env.DATASETS_BUCKET.put(partKey, new Uint8Array(0));
  } else if (declaredLength !== null && typeof FixedLengthStream === "function") {
    const fixed = new FixedLengthStream(declaredLength);
    const pipePromise = c.req.raw.body.pipeTo(fixed.writable);
    const [putResult] = await Promise.all([
      c.env.DATASETS_BUCKET.put(partKey, fixed.readable),
      pipePromise,
    ]);
    stored = putResult;
  } else {
    stored = await c.env.DATASETS_BUCKET.put(partKey, c.req.raw.body);
  }

  if (!stored) {
    return jsonError(c, 500, "PART_STORE_FAILED", "Failed to store uploaded part");
  }

  const cleanEtag = stripQuotes(stored.etag);
  c.header("ETag", `"${cleanEtag}"`);

  return c.json(
    {
      partNumber,
      etag: cleanEtag,
      sizeBytes: stored.size,
    },
    200,
  );
});

uploadsRouter.post("/complete", async (c) => {
  const jobId = c.req.param("jobId") ?? "";
  const auth = await authorizeJobRequest(c, jobId);
  if (!auth.ok) return auth.response;
  if (isTerminalJobStatus(auth.job.status)) {
    return jsonError(
      c,
      409,
      "JOB_NOT_UPLOADABLE",
      `Cannot complete uploads while job is ${auth.job.status}`,
    );
  }

  const parsed = await parseBoundedJson(c, CompleteFileUploadRequestSchema);
  if (!parsed.ok) return parsed.response;

  const file = await getJobFile(c.env.DB, jobId, parsed.data.fileId);
  if (!file) {
    return jsonError(c, 404, "FILE_NOT_FOUND", "File not found in job manifest");
  }
  if (file.status === "completed") {
    const allFiles = await listJobFiles(c.env.DB, jobId);
    const refreshedJob = await getJobRowById(c.env.DB, jobId);
    if (!refreshedJob) {
      return jsonError(c, 500, "JOB_LOAD_FAILED", "Job could not be loaded");
    }
    return c.json({
      file: mapFileRowToManifest(file),
      job: mapJobRowToSummary(refreshedJob),
      allFilesUploaded: allFiles.every((entry) => entry.status === "completed"),
      triggered: refreshedJob.status !== "created" && refreshedJob.status !== "uploading",
    });
  }

  const storageMode = resolveStorageMode(c.env);
  let actualSizeBytes = 0;
  let finalEtag = "";

  if (storageMode === "local_dev") {
    const sortedParts = [...parsed.data.parts].sort((a, b) => a.partNumber - b.partNumber);
    const uniqueParts = new Set(sortedParts.map((part) => part.partNumber));
    if (sortedParts.length !== uniqueParts.size) {
      return jsonError(c, 400, "DUPLICATE_PARTS", "Duplicate part numbers in complete request");
    }
    if (file.size_bytes > 0 && sortedParts.length === 0) {
      return jsonError(c, 400, "MISSING_PARTS", "At least one uploaded part is required");
    }

    if (sortedParts.length === 0) {
      const putEmpty = await c.env.DATASETS_BUCKET.put(file.object_key, new Uint8Array(0), {
        httpMetadata: { contentType: file.content_type },
      });
      if (!putEmpty) {
        return jsonError(c, 500, "ASSEMBLE_FAILED", "Failed to store empty file");
      }
      actualSizeBytes = putEmpty.size;
      finalEtag = stripQuotes(putEmpty.etag);
    } else {
      // Measure part lengths first via head() so we can stream-concatenate with zero buffering.
      let totalBytes = 0;
      const partKeys: string[] = [];
      for (const part of sortedParts) {
        const key = getPartObjectKey(jobId, file.id, part.partNumber);
        const head = await c.env.DATASETS_BUCKET.head(key);
        if (!head) {
          return jsonError(
            c,
            400,
            "MISSING_UPLOADED_PART",
            `Uploaded part ${part.partNumber} was not found`,
          );
        }
        totalBytes += head.size;
        partKeys.push(key);
      }

      if (totalBytes !== file.size_bytes) {
        return jsonError(
          c,
          400,
          "SIZE_MISMATCH",
          `Uploaded byte count (${totalBytes}) does not match declared size (${file.size_bytes})`,
        );
      }

      if (partKeys.length === 1 && partKeys[0]) {
        const onlyPart = await c.env.DATASETS_BUCKET.get(partKeys[0]);
        if (!onlyPart) {
          return jsonError(c, 400, "MISSING_UPLOADED_PART", "Uploaded part 1 disappeared");
        }
        let putObj: R2Object | null;
        if (onlyPart.size === 0) {
          putObj = await c.env.DATASETS_BUCKET.put(file.object_key, new Uint8Array(0), {
            httpMetadata: { contentType: file.content_type },
          });
        } else if (typeof FixedLengthStream === "function") {
          const fixed = new FixedLengthStream(onlyPart.size);
          const pipePromise = onlyPart.body.pipeTo(fixed.writable);
          const [stored] = await Promise.all([
            c.env.DATASETS_BUCKET.put(file.object_key, fixed.readable, {
              httpMetadata: { contentType: file.content_type },
            }),
            pipePromise,
          ]);
          putObj = stored;
        } else {
          putObj = await c.env.DATASETS_BUCKET.put(file.object_key, onlyPart.body, {
            httpMetadata: { contentType: file.content_type },
          });
        }
        if (!putObj) {
          return jsonError(c, 500, "ASSEMBLE_FAILED", "Failed to assemble local_dev file");
        }
        actualSizeBytes = putObj.size;
        finalEtag = stripQuotes(putObj.etag);
      } else {
        const { readable, writable } = createKnownLengthStream(totalBytes);
        const pumpPromise = (async () => {
          for (const key of partKeys) {
            const partObj = await c.env.DATASETS_BUCKET.get(key);
            if (!partObj) {
              throw new Error(`Missing part object during assembly: ${key}`);
            }
            await partObj.body.pipeTo(writable, { preventClose: true });
          }
          await writable.close();
        })();

        const [putObj] = await Promise.all([
          c.env.DATASETS_BUCKET.put(file.object_key, readable, {
            httpMetadata: { contentType: file.content_type },
          }),
          pumpPromise,
        ]);
        if (!putObj) {
          return jsonError(c, 500, "ASSEMBLE_FAILED", "Failed to assemble multipart local_dev file");
        }
        actualSizeBytes = putObj.size;
        finalEtag = stripQuotes(putObj.etag);
      }

      await deletePartsPrefix(c.env.DATASETS_BUCKET, jobId, file.id);
    }
  } else if (file.upload_mode === "single") {
    const head = await c.env.DATASETS_BUCKET.head(file.object_key);
    if (!head) {
      return jsonError(c, 400, "OBJECT_NOT_FOUND", "Uploaded object was not found in R2");
    }
    if (head.size !== file.size_bytes) {
      return jsonError(
        c,
        400,
        "SIZE_MISMATCH",
        `Uploaded object size (${head.size}) does not match declared size (${file.size_bytes})`,
      );
    }
    actualSizeBytes = head.size;
    finalEtag = stripQuotes(head.etag);
  } else {
    if (!file.upload_id) {
      return jsonError(c, 409, "MULTIPART_NOT_INITIALIZED", "No active multipart upload ID found");
    }
    const sortedParts = [...parsed.data.parts].sort((a, b) => a.partNumber - b.partNumber);
    if (sortedParts.length === 0) {
      return jsonError(c, 400, "MISSING_PARTS", "Multipart completion requires at least one part");
    }
    const seenPartNumbers = new Set<number>();
    for (const part of sortedParts) {
      if (part.partNumber < 1 || part.partNumber > file.total_parts) {
        return jsonError(
          c,
          400,
          "INVALID_PART_NUMBER",
          `Part number ${part.partNumber} is outside valid range 1..${file.total_parts}`,
        );
      }
      if (seenPartNumbers.has(part.partNumber)) {
        return jsonError(
          c,
          400,
          "DUPLICATE_PART_NUMBER",
          `Duplicate part number ${part.partNumber} supplied`,
        );
      }
      seenPartNumbers.add(part.partNumber);
    }
    const upload = c.env.DATASETS_BUCKET.resumeMultipartUpload(file.object_key, file.upload_id);
    const completed = await upload.complete(
      sortedParts.map((part) => ({ partNumber: part.partNumber, etag: part.etag })),
    );
    if (completed.size !== file.size_bytes) {
      return jsonError(
        c,
        400,
        "SIZE_MISMATCH",
        `Uploaded object size (${completed.size}) does not match declared size (${file.size_bytes})`,
      );
    }
    actualSizeBytes = completed.size;
    finalEtag = stripQuotes(completed.etag);
  }

  const now = new Date().toISOString();
  await markFileCompleted(c.env.DB, {
    jobId,
    fileId: file.id,
    uploadedBytes: actualSizeBytes,
    etag: finalEtag,
    clientSha256: parsed.data.clientSha256 ?? null,
    now,
  });

  const allFiles = await listJobFiles(c.env.DB, jobId);
  const completedFiles = allFiles.filter((entry) => entry.status === "completed");
  const uploadedFiles = completedFiles.length;
  const uploadedBytes = completedFiles.reduce((sum, entry) => sum + entry.uploaded_bytes, 0);
  const allFilesUploaded = allFiles.length > 0 && uploadedFiles === allFiles.length;
  let triggered = false;

  if (allFilesUploaded) {
    const manifestEntries = [...allFiles]
      .sort((a, b) => (a.relative_path < b.relative_path ? -1 : a.relative_path > b.relative_path ? 1 : 0))
      .map((entry) => {
        const item: Record<string, string | number> = {
          fileFormat: entry.file_format,
          relativePath: entry.relative_path,
          sizeBytes: entry.uploaded_bytes,
        };
        if (entry.client_sha256) {
          item.clientSha256 = entry.client_sha256;
        }
        return item;
      });
    const inputManifestSha256 = await sha256Hex(canonicalJsonStringify(manifestEntries));

    const transitioned = await markJobProfiling(c.env.DB, {
      jobId,
      inputManifestSha256,
      uploadedFiles,
      uploadedBytes,
      now,
    });
    if (transitioned) {
      await appendJobEvent(c.env.DB, {
        jobId,
        stage: "profiling",
        level: "info",
        message: `All ${allFiles.length} file(s) uploaded. Manifest SHA-256 ${inputManifestSha256.slice(0, 12)}. Starting Pass 1 profiling.`,
        metrics: { uploadedFiles, uploadedBytes },
        createdAt: now,
      });

      const callbackBaseUrl = resolveCallbackBaseUrl(c.env, new URL(c.req.url).origin);
      const dispatchResult = await dispatchProfileJob(c.env, {
        jobId,
        datasetName: auth.job.dataset_name,
        mode: auth.job.mode,
        storageMode,
        bucketName: c.env.R2_BUCKET_NAME,
        inputPrefix: auth.job.input_prefix,
        outputPrefix: auth.job.output_prefix,
        artifactPrefix: auth.job.artifact_prefix,
        inputManifestSha256,
        files: allFiles.map((entry) => ({
          fileId: entry.id,
          relativePath: entry.relative_path,
          fileName: entry.file_name,
          fileFormat: entry.file_format,
          objectKey: entry.object_key,
          sizeBytes: entry.uploaded_bytes,
          etag: entry.etag,
          clientSha256: entry.client_sha256,
        })),
        callbackBaseUrl,
      });
      triggered = dispatchResult.dispatched;
    }
  } else {
    const ratio = auth.job.total_bytes > 0 ? uploadedBytes / auth.job.total_bytes : uploadedFiles / allFiles.length;
    const progress = Math.min(14, Math.max(5, Math.floor(5 + ratio * 9)));
    await updateJobUploadProgress(c.env.DB, {
      jobId,
      uploadedFiles,
      uploadedBytes,
      stageProgress: progress,
      now,
    });
  }

  const [updatedFile, updatedJob] = await Promise.all([
    getJobFile(c.env.DB, jobId, file.id),
    getJobRowById(c.env.DB, jobId),
  ]);
  if (!updatedFile || !updatedJob) {
    return jsonError(c, 500, "JOB_LOAD_FAILED", "Updated upload state could not be loaded");
  }

  return c.json({
    file: mapFileRowToManifest(updatedFile),
    job: mapJobRowToSummary(updatedJob),
    allFilesUploaded,
    triggered,
  });
});

uploadsRouter.post("/abort", async (c) => {
  const jobId = c.req.param("jobId") ?? "";
  const auth = await authorizeJobRequest(c, jobId);
  if (!auth.ok) return auth.response;

  const parsed = await parseBoundedJson(c, AbortFileUploadRequestSchema);
  if (!parsed.ok) return parsed.response;

  const file = await getJobFile(c.env.DB, jobId, parsed.data.fileId);
  if (!file) {
    return jsonError(c, 404, "FILE_NOT_FOUND", "File not found in job manifest");
  }

  let aborted = false;
  if (file.upload_mode === "multipart" && file.upload_id) {
    try {
      const upload = c.env.DATASETS_BUCKET.resumeMultipartUpload(file.object_key, file.upload_id);
      await upload.abort();
      aborted = true;
    } catch (error) {
      logJson("warn", "multipart_abort_failed", {
        jobId,
        fileId: file.id,
        error: error instanceof Error ? error.message : String(error),
      });
    }
  } else if (file.upload_mode === "local_dev") {
    await deletePartsPrefix(c.env.DATASETS_BUCKET, jobId, file.id);
    aborted = true;
  }

  const now = new Date().toISOString();
  await markFileAborted(c.env.DB, { jobId, fileId: file.id, now });

  const updatedFile = await getJobFile(c.env.DB, jobId, file.id);
  if (!updatedFile) {
    return jsonError(c, 500, "FILE_LOAD_FAILED", "Updated file record could not be loaded");
  }

  return c.json({
    file: mapFileRowToManifest(updatedFile),
    aborted,
  });
});
