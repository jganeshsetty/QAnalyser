import type { Env } from "../env.js";
import {
  listExpiredJobsForCleanup,
  listJobFiles,
  markJobExpired,
  type JobFileRow,
  type JobRow,
} from "./db.js";
import { logJson } from "./http.js";

export const ACTIVE_EXPIRY_HOURS = 12;
export const ACTIVE_EXPIRY_MS = ACTIVE_EXPIRY_HOURS * 60 * 60 * 1000;
const ALLOWED_R2_PREFIXES = ["raw/", "clean/", "artifacts/"] as const;

export function assertManagedR2Prefix(prefix: string): string {
  const normalized = prefix.trim();
  const valid = ALLOWED_R2_PREFIXES.some((allowed) => normalized.startsWith(allowed));
  if (!valid || normalized.includes("..") || normalized.includes("\\")) {
    throw new Error(`Refusing R2 operation outside managed prefixes: ${normalized}`);
  }
  return normalized.endsWith("/") ? normalized : `${normalized}/`;
}

export async function deleteAllObjectsWithPrefix(
  bucket: R2Bucket,
  prefix: string,
): Promise<number> {
  const safePrefix = assertManagedR2Prefix(prefix);
  let deleted = 0;
  let cursor: string | undefined;

  while (true) {
    const listed = await bucket.list({ prefix: safePrefix, cursor, limit: 1000 });
    const keys = listed.objects.map((obj) => obj.key);
    if (keys.length > 0) {
      await bucket.delete(keys);
      deleted += keys.length;
    }
    if (!listed.truncated) {
      break;
    }
    cursor = listed.cursor;
  }

  return deleted;
}

export async function purgeJobR2Resources(
  bucket: R2Bucket,
  job: Pick<JobRow, "id" | "input_prefix" | "output_prefix" | "artifact_prefix">,
  files: JobFileRow[],
): Promise<{ abortedUploads: number; deletedObjects: number }> {
  let abortedUploads = 0;

  for (const file of files) {
    if (file.upload_mode === "multipart" && file.upload_id) {
      try {
        const upload = bucket.resumeMultipartUpload(file.object_key, file.upload_id);
        await upload.abort();
        abortedUploads += 1;
      } catch (error) {
        logJson("warn", "multipart_abort_failed_during_purge", {
          jobId: job.id,
          fileId: file.id,
          error: error instanceof Error ? error.message : String(error),
        });
      }
    }
  }

  // Explicitly cover raw/{id}/, clean/{id}/, and artifacts/{id}/ (even if DB prefixes were legacy).
  const prefixes = new Set<string>([
    job.input_prefix || `raw/${job.id}/`,
    job.output_prefix || `clean/${job.id}/`,
    job.artifact_prefix || `artifacts/${job.id}/`,
    `raw/${job.id}/`,
    `clean/${job.id}/`,
    `artifacts/${job.id}/`,
  ]);

  let deletedObjects = 0;
  for (const prefix of prefixes) {
    deletedObjects += await deleteAllObjectsWithPrefix(bucket, prefix);
  }

  return { abortedUploads, deletedObjects };
}

export interface CronCleanupSummary {
  jobsScanned: number;
  jobsExpired: number;
  deletedObjects: number;
  abortedUploads: number;
  cutoffIso: string;
}

/**
 * Hourly scheduled cleanup (Cloudflare Cron Trigger "0 * * * *").
 * Finds jobs older than 12 hours (or past expires_at) in D1 with bounded LIMIT,
 * deletes all R2 objects under raw/, clean/, and artifacts/ via native binding
 * (free unlimited deletes), and marks those jobs `expired` in D1.
 */
export async function runScheduledExpiryCleanup(
  env: Env,
  nowDate: Date = new Date(),
  batchLimit = 50,
): Promise<CronCleanupSummary> {
  const nowIso = nowDate.toISOString();
  const cutoffIso = new Date(nowDate.getTime() - ACTIVE_EXPIRY_MS).toISOString();

  const expiredJobs = await listExpiredJobsForCleanup(env.DB, {
    nowIso,
    cutoff12hIso: cutoffIso,
    limit: batchLimit,
  });

  let jobsExpired = 0;
  let totalDeleted = 0;
  let totalAborted = 0;

  for (const job of expiredJobs) {
    try {
      const files = await listJobFiles(env.DB, job.id);
      const { abortedUploads, deletedObjects } = await purgeJobR2Resources(
        env.DATASETS_BUCKET,
        job,
        files,
      );
      await markJobExpired(env.DB, {
        jobId: job.id,
        deletedObjects,
        abortedUploads,
        now: nowIso,
      });
      jobsExpired += 1;
      totalDeleted += deletedObjects;
      totalAborted += abortedUploads;
    } catch (error) {
      logJson("error", "cron_job_purge_failed", {
        jobId: job.id,
        error: error instanceof Error ? error.message : String(error),
      });
    }
  }

  const summary: CronCleanupSummary = {
    jobsScanned: expiredJobs.length,
    jobsExpired,
    deletedObjects: totalDeleted,
    abortedUploads: totalAborted,
    cutoffIso,
  };
  logJson("info", "cron_expiry_cleanup", { ...summary });
  return summary;
}
