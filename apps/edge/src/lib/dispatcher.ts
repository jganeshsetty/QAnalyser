import type { CleaningRecipe, DatasetFingerprint, JobMode, RecipeSource, SupportedFileFormat } from "@qanalysis/contracts";
import type { Env } from "../env.js";
import { parseBoundedInt, resolveEngineBaseUrl } from "./config.js";
import { computeHmacSha256Hex } from "./crypto.js";
import { markJobFailed } from "./db.js";
import { logJson } from "./http.js";

export interface DispatchFileEntry {
  fileId: string;
  relativePath: string;
  fileName: string;
  fileFormat: SupportedFileFormat;
  objectKey: string;
  sizeBytes: number;
  etag: string | null;
  clientSha256: string | null;
}

export interface ProfileDispatchPayload {
  jobId: string;
  datasetName: string;
  mode: JobMode;
  storageMode: "r2" | "local_dev";
  bucketName: string;
  inputPrefix: string;
  outputPrefix: string;
  artifactPrefix: string;
  inputManifestSha256: string;
  files: DispatchFileEntry[];
  callbackBaseUrl: string;
}

export interface ExecuteDispatchPayload {
  jobId: string;
  datasetName: string;
  storageMode: "r2" | "local_dev";
  bucketName: string;
  inputPrefix: string;
  outputPrefix: string;
  artifactPrefix: string;
  inputManifestSha256: string;
  recipeSha256: string;
  recipe: CleaningRecipe;
  fingerprint?: DatasetFingerprint;
  plannerSource?: RecipeSource;
  llmModel?: string | null;
  llmPromptTokens?: number;
  llmCompletionTokens?: number;
  files: DispatchFileEntry[];
  callbackBaseUrl: string;
}

export interface DispatchResult {
  dispatched: boolean;
  errorCode?: string;
  errorMessage?: string;
}

async function sendSignedEngineRequest(params: {
  env: Env;
  jobId: string;
  path: "/v1/jobs/profile" | "/v1/jobs/execute";
  payload: ProfileDispatchPayload | ExecuteDispatchPayload;
  fetchImpl?: typeof fetch;
}): Promise<DispatchResult> {
  const secret = params.env.WORKER_SHARED_SECRET?.trim() ?? "";
  if (!secret) {
    const errorCode = "ENGINE_SECRET_MISSING";
    const errorMessage = "WORKER_SHARED_SECRET is not configured for signed engine dispatch";
    logJson("error", "engine_dispatch_failed", {
      jobId: params.jobId,
      path: params.path,
      errorCode,
    });
    await markJobFailed(params.env.DB, {
      jobId: params.jobId,
      errorCode,
      errorMessage,
      now: new Date().toISOString(),
    });
    return { dispatched: false, errorCode, errorMessage };
  }

  let baseUrl: string;
  try {
    baseUrl = resolveEngineBaseUrl(params.env);
  } catch (error) {
    const errorCode = "INVALID_ENGINE_URL";
    const errorMessage = error instanceof Error ? error.message : "Invalid ENGINE_BASE_URL";
    logJson("error", "engine_dispatch_failed", {
      jobId: params.jobId,
      path: params.path,
      errorCode,
    });
    await markJobFailed(params.env.DB, {
      jobId: params.jobId,
      errorCode,
      errorMessage,
      now: new Date().toISOString(),
    });
    return { dispatched: false, errorCode, errorMessage };
  }

  const timeoutMs = parseBoundedInt(params.env.ENGINE_DISPATCH_TIMEOUT_MS, 15_000, 1_000, 60_000);
  const body = JSON.stringify(params.payload);
  const timestamp = String(Math.floor(Date.now() / 1000));
  const signature = await computeHmacSha256Hex(secret, timestamp, body);
  const fetchFn = params.fetchImpl ?? fetch;

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);

  try {
    const response = await fetchFn(`${baseUrl}${params.path}`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-QAnalysis-Timestamp": timestamp,
        "X-QAnalysis-Signature": signature,
      },
      body,
      signal: controller.signal,
    });

    if (!response.ok) {
      const errorCode = "ENGINE_REJECTED_JOB";
      const errorMessage = `Analytical engine returned HTTP ${response.status} for ${params.path}`;
      logJson("error", "engine_dispatch_failed", {
        jobId: params.jobId,
        path: params.path,
        status: response.status,
        errorCode,
      });
      await markJobFailed(params.env.DB, {
        jobId: params.jobId,
        errorCode,
        errorMessage,
        now: new Date().toISOString(),
      });
      return { dispatched: false, errorCode, errorMessage };
    }

    logJson("info", "engine_dispatch_ok", {
      jobId: params.jobId,
      path: params.path,
      status: response.status,
    });
    return { dispatched: true };
  } catch (error) {
    const errorCode = "ENGINE_UNREACHABLE";
    const isAbort = error instanceof Error && error.name === "AbortError";
    const errorMessage = isAbort
      ? `Analytical engine dispatch timed out after ${timeoutMs}ms`
      : `Failed to reach analytical engine at ${params.path}`;
    logJson("error", "engine_dispatch_failed", {
      jobId: params.jobId,
      path: params.path,
      errorCode,
      reason: error instanceof Error ? error.message : String(error),
    });
    await markJobFailed(params.env.DB, {
      jobId: params.jobId,
      errorCode,
      errorMessage,
      now: new Date().toISOString(),
    });
    return { dispatched: false, errorCode, errorMessage };
  } finally {
    clearTimeout(timer);
  }
}

export async function dispatchProfileJob(
  env: Env,
  payload: ProfileDispatchPayload,
  fetchImpl?: typeof fetch,
): Promise<DispatchResult> {
  return sendSignedEngineRequest({
    env,
    jobId: payload.jobId,
    path: "/v1/jobs/profile",
    payload,
    fetchImpl,
  });
}

export async function dispatchExecuteJob(
  env: Env,
  payload: ExecuteDispatchPayload,
  fetchImpl?: typeof fetch,
): Promise<DispatchResult> {
  return sendSignedEngineRequest({
    env,
    jobId: payload.jobId,
    path: "/v1/jobs/execute",
    payload,
    fetchImpl,
  });
}
