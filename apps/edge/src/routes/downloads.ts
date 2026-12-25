import { Hono } from "hono";
import type { AppEnv } from "../env.js";
import { isProduction, resolveStorageMode } from "../lib/config.js";
import { getJobAudit, parseAuditParquetFiles } from "../lib/db.js";
import {
  authorizeJobRequest,
  buildAttachmentContentDisposition,
  isObjectKeyWithinPrefix,
  jsonError,
} from "../lib/http.js";
import { signGetDownloadUrl } from "../lib/r2-signer.js";

const DOWNLOAD_URL_TTL_SECONDS = 900;

export const downloadsRouter = new Hono<AppEnv>();

export function encodeObjectKeyBase64Url(objectKey: string): string {
  const bytes = new TextEncoder().encode(objectKey);
  let binary = "";
  for (let i = 0; i < bytes.length; i += 1) {
    binary += String.fromCharCode(bytes[i] ?? 0);
  }
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
}

export function decodeObjectKeyBase64Url(encoded: string): string | null {
  if (!encoded || encoded.length > 1024 || !/^[A-Za-z0-9\-_]+$/.test(encoded)) {
    return null;
  }
  const padded = encoded.replace(/-/g, "+").replace(/_/g, "/");
  const mod = padded.length % 4;
  if (mod === 1) return null;
  const base64 = mod === 0 ? padded : padded + "=".repeat(4 - mod);
  try {
    const binary = atob(base64);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i += 1) {
      bytes[i] = binary.charCodeAt(i);
    }
    return new TextDecoder("utf-8", { fatal: true, ignoreBOM: false }).decode(bytes);
  } catch {
    return null;
  }
}

function isAllowedOutputKey(objectKey: string, jobId: string): boolean {
  return (
    isObjectKeyWithinPrefix(objectKey, `clean/${jobId}/`) ||
    isObjectKeyWithinPrefix(objectKey, `artifacts/${jobId}/`)
  );
}

downloadsRouter.get("/", async (c) => {
  const jobId = c.req.param("jobId") ?? "";
  const auth = await authorizeJobRequest(c, jobId);
  if (!auth.ok) return auth.response;

  if (auth.job.status !== "completed") {
    return jsonError(
      c,
      409,
      "JOB_NOT_COMPLETED",
      `Downloads are only available for completed jobs (current: ${auth.job.status})`,
    );
  }

  const auditRow = await getJobAudit(c.env.DB, jobId);
  if (!auditRow) {
    return jsonError(c, 404, "AUDIT_NOT_FOUND", "Audit manifest not found for completed job");
  }

  const parquetFiles = parseAuditParquetFiles(auditRow);
  const reportObjectKey = auditRow.report_object_key;
  if (!isObjectKeyWithinPrefix(reportObjectKey, `artifacts/${jobId}/`)) {
    return jsonError(c, 500, "INVALID_ARTIFACT_KEY", "Audit report object key is invalid");
  }

  const storageMode = resolveStorageMode(c.env);
  const origin = new URL(c.req.url).origin;

  if (storageMode === "local_dev") {
    const mappedParquet = parquetFiles.map((file) => {
      if (!isObjectKeyWithinPrefix(file.objectKey, `clean/${jobId}/`)) {
        throw new Error("Output Parquet object key escapes job prefix");
      }
      const encoded = encodeObjectKeyBase64Url(file.objectKey);
      return {
        fileName: file.fileName,
        objectKey: file.objectKey,
        sizeBytes: file.sizeBytes,
        rowCount: file.rowCount,
        sha256: file.sha256,
        downloadUrl: `${origin}/api/jobs/${encodeURIComponent(jobId)}/downloads/local/${encoded}`,
      };
    });

    const encodedReport = encodeObjectKeyBase64Url(reportObjectKey);
    return c.json({
      jobId,
      expiresInSeconds: DOWNLOAD_URL_TTL_SECONDS,
      parquetFiles: mappedParquet,
      auditReportUrl: `${origin}/api/jobs/${encodeURIComponent(jobId)}/downloads/local/${encodedReport}`,
    });
  }

  const mappedParquet = await Promise.all(
    parquetFiles.map(async (file) => {
      if (!isObjectKeyWithinPrefix(file.objectKey, `clean/${jobId}/`)) {
        throw new Error("Output Parquet object key escapes job prefix");
      }
      const signed = await signGetDownloadUrl({
        env: c.env,
        objectKey: file.objectKey,
        fileName: file.fileName,
        contentType: "application/vnd.apache.parquet",
        expiresInSeconds: DOWNLOAD_URL_TTL_SECONDS,
      });
      return {
        fileName: file.fileName,
        objectKey: file.objectKey,
        sizeBytes: file.sizeBytes,
        rowCount: file.rowCount,
        sha256: file.sha256,
        downloadUrl: signed.url,
      };
    }),
  );

  const reportFileName = reportObjectKey.split("/").pop() ?? "audit-report.json";
  const signedReport = await signGetDownloadUrl({
    env: c.env,
    objectKey: reportObjectKey,
    fileName: reportFileName,
    contentType: "application/json",
    expiresInSeconds: DOWNLOAD_URL_TTL_SECONDS,
  });

  return c.json({
    jobId,
    expiresInSeconds: DOWNLOAD_URL_TTL_SECONDS,
    parquetFiles: mappedParquet,
    auditReportUrl: signedReport.url,
  });
});

downloadsRouter.get("/local/:encodedKey", async (c) => {
  const storageMode = resolveStorageMode(c.env);
  if (isProduction(c.env) || storageMode !== "local_dev") {
    return jsonError(
      c,
      403,
      "LOCAL_DOWNLOAD_FORBIDDEN",
      "Local download proxy endpoint is disabled outside local_dev mode",
    );
  }

  const jobId = c.req.param("jobId") ?? "";
  const auth = await authorizeJobRequest(c, jobId);
  if (!auth.ok) return auth.response;

  const encodedKey = c.req.param("encodedKey");
  const decodedKey = decodeObjectKeyBase64Url(encodedKey);
  if (!decodedKey || !isAllowedOutputKey(decodedKey, jobId)) {
    return jsonError(c, 403, "FORBIDDEN_OBJECT_KEY", "Requested download key is invalid");
  }

  const auditRow = await getJobAudit(c.env.DB, jobId);
  if (!auditRow) {
    return jsonError(c, 404, "AUDIT_NOT_FOUND", "Job audit record not found");
  }

  const parquetFiles = parseAuditParquetFiles(auditRow);
  const matchingParquet = parquetFiles.find((file) => file.objectKey === decodedKey);
  const isReport = auditRow.report_object_key === decodedKey;
  if (!matchingParquet && !isReport) {
    return jsonError(c, 404, "ARTIFACT_NOT_FOUND", "Requested artifact is not part of this job");
  }

  const object = await c.env.DATASETS_BUCKET.get(decodedKey);
  if (!object) {
    return jsonError(c, 404, "OBJECT_NOT_FOUND", "Artifact object not found in storage");
  }

  const fileName = matchingParquet?.fileName ?? decodedKey.split("/").pop() ?? "audit-report.json";
  const contentType =
    object.httpMetadata?.contentType ??
    (isReport ? "application/json; charset=utf-8" : "application/vnd.apache.parquet");

  const headers = new Headers();
  headers.set("Content-Type", contentType);
  headers.set("Content-Length", String(object.size));
  headers.set("Content-Disposition", buildAttachmentContentDisposition(fileName));
  headers.set("Cache-Control", "no-store");
  headers.set("X-Content-Type-Options", "nosniff");
  headers.set("Referrer-Policy", "no-referrer");
  headers.set("X-Frame-Options", "DENY");

  // Stream object.body directly without buffering bytes in Worker memory.
  return new Response(object.body, {
    status: 200,
    headers,
  });
});
