import type {
  ApproveRecipeRequest,
  CompleteFileUploadRequest,
  CreateJobRequest,
  CreateJobResponse,
  DownloadUrlsResponse,
  InitMultipartResponse,
  JobDetailResponse,
  JobSummary,
  ListPartsResponse,
  ManifestFile,
  SignPartsResponse,
} from "@qanalysis/contracts";

export const JOBS_VAULT_STORAGE_KEY = "qanalysis.jobs.v1";
const MAX_VAULT_ENTRIES = 50;

export interface StoredJobCredential {
  jobId: string;
  jobToken: string;
  datasetName: string;
  createdAt: string;
}

export interface HealthResponse {
  status: string;
  environment: string;
  storageMode: "s3" | "local_dev";
  llmProvider: string;
  engineConfigured: boolean;
  freeTierPolicy: {
    r2StorageClass: "Standard";
    activeExpiryHours?: number;
    autoDeleteHours: 24;
    egressCostUsd: 0;
  };
}

/**
 * Resolve the configured QAnalysis AWS API base URL.
 * - Production on AWS Amplify: set VITE_API_BASE_URL=https://<ELASTIC_IP>.sslip.io
 * - Local dev (unset): returns "" so Vite proxies /api/* to http://127.0.0.1:8000 cleanly.
 */
export function resolveApiBaseUrl(explicitBase?: string): string {
  const raw =
    explicitBase !== undefined
      ? explicitBase
      : typeof import.meta !== "undefined" && import.meta.env?.VITE_API_BASE_URL
        ? import.meta.env.VITE_API_BASE_URL
        : "";
  return raw.trim().replace(/\/+$/, "");
}

export function buildApiUrl(path: string, baseUrlOverride?: string): string {
  const base = resolveApiBaseUrl(baseUrlOverride);
  const normalizedPath = path.startsWith("/") ? path : `/${path}`;
  return base ? `${base}${normalizedPath}` : normalizedPath;
}

export interface LookupJobsResponse {
  jobs: JobSummary[];
}

export interface CompleteFileUploadResponse {
  file: ManifestFile;
  job: JobSummary;
  allFilesUploaded: boolean;
  triggered: boolean;
}

export interface AbortFileUploadResponse {
  file: ManifestFile;
  aborted: boolean;
}

export interface CancelJobResponse {
  jobId: string;
  status: "cancelled";
  abortedUploads: number;
  deletedObjects: number;
}

export interface ApproveRecipeResponse {
  job: JobSummary;
  recipeSha256: string;
  approved: true;
  dispatched: boolean;
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(message: string, status: number, code = "api_error") {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

export function loadStoredCredentials(): StoredJobCredential[] {
  try {
    const raw = window.localStorage.getItem(JOBS_VAULT_STORAGE_KEY);
    if (!raw) return [];
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    const valid: StoredJobCredential[] = [];
    for (const item of parsed) {
      if (
        item &&
        typeof item === "object" &&
        typeof (item as Record<string, unknown>).jobId === "string" &&
        typeof (item as Record<string, unknown>).jobToken === "string" &&
        typeof (item as Record<string, unknown>).datasetName === "string" &&
        typeof (item as Record<string, unknown>).createdAt === "string"
      ) {
        valid.push(item as StoredJobCredential);
      }
    }
    return valid
      .sort((a, b) => Date.parse(b.createdAt) - Date.parse(a.createdAt))
      .slice(0, MAX_VAULT_ENTRIES);
  } catch {
    return [];
  }
}

function persistCredentials(entries: StoredJobCredential[]): void {
  try {
    window.localStorage.setItem(
      JOBS_VAULT_STORAGE_KEY,
      JSON.stringify(entries.slice(0, MAX_VAULT_ENTRIES)),
    );
  } catch {
    // Ignore storage quota or private mode failures.
  }
}

export function saveStoredCredential(entry: StoredJobCredential): StoredJobCredential[] {
  const existing = loadStoredCredentials().filter((x) => x.jobId !== entry.jobId);
  const next = [entry, ...existing].slice(0, MAX_VAULT_ENTRIES);
  persistCredentials(next);
  return next;
}

export function removeStoredCredential(jobId: string): StoredJobCredential[] {
  const next = loadStoredCredentials().filter((x) => x.jobId !== jobId);
  persistCredentials(next);
  return next;
}

export function getStoredToken(jobId: string): string | null {
  return loadStoredCredentials().find((x) => x.jobId === jobId)?.jobToken ?? null;
}

/**
 * Determine if an upload/download URL targets our own local_dev API sink (either
 * the current page origin or the explicitly configured VITE_API_BASE_URL origin).
 * Authorization headers MUST NEVER be attached to cross-origin presigned S3 URLs.
 */
export function isLocalDevJobUrl(
  url: string,
  jobId: string,
  segment: "uploads" | "downloads",
  apiBaseUrlOverride?: string,
): boolean {
  try {
    const pageOrigin = typeof window !== "undefined" ? window.location.origin : "http://localhost";
    const parsed = new URL(url, pageOrigin);
    const allowedOrigins = new Set<string>([pageOrigin]);
    const configuredBase = resolveApiBaseUrl(apiBaseUrlOverride);
    if (configuredBase) {
      allowedOrigins.add(new URL(configuredBase).origin);
    }
    if (!allowedOrigins.has(parsed.origin)) {
      return false;
    }
    return parsed.pathname.startsWith(`/api/jobs/${encodeURIComponent(jobId)}/${segment}/local/`);
  } catch {
    return false;
  }
}

async function requestJson<T>(
  path: string,
  options: {
    method?: string;
    body?: unknown;
    jobToken?: string;
    signal?: AbortSignal;
  } = {},
): Promise<T> {
  const headers: Record<string, string> = {
    Accept: "application/json",
  };
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
  }
  if (options.jobToken) {
    headers["Authorization"] = `Bearer ${options.jobToken}`;
  }

  const targetUrl = buildApiUrl(path);
  let response: Response;
  try {
    response = await fetch(targetUrl, {
      method: options.method ?? "GET",
      headers,
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
      signal: options.signal,
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      throw err;
    }
    throw new ApiError(
      "Unable to reach QAnalysis API. Verify the edge service is running.",
      0,
      "network_error",
    );
  }

  const text = await response.text();
  let parsed: unknown = null;
  if (text) {
    try {
      parsed = JSON.parse(text);
    } catch {
      parsed = null;
    }
  }

  if (!response.ok) {
    const errObj =
      parsed && typeof parsed === "object" ? (parsed as Record<string, unknown>) : null;
    const nestedErr =
      errObj?.error && typeof errObj.error === "object"
        ? (errObj.error as Record<string, unknown>)
        : null;
    const message =
      (typeof nestedErr?.message === "string" && nestedErr.message) ||
      (typeof errObj?.message === "string" && errObj.message) ||
      (typeof errObj?.error === "string" && errObj.error) ||
      `Request failed (${response.status})`;
    const code =
      (typeof nestedErr?.code === "string" && nestedErr.code) ||
      (typeof errObj?.code === "string" && errObj.code) ||
      (typeof errObj?.errorCode === "string" && errObj.errorCode) ||
      `http_${response.status}`;
    throw new ApiError(message, response.status, code);
  }

  return parsed as T;
}

export function getHealth(signal?: AbortSignal): Promise<HealthResponse> {
  return requestJson<HealthResponse>("/api/health", { signal });
}

export function createJob(
  payload: CreateJobRequest,
  signal?: AbortSignal,
): Promise<CreateJobResponse> {
  return requestJson<CreateJobResponse>("/api/jobs", {
    method: "POST",
    body: payload,
    signal,
  });
}

export function lookupJobs(
  credentials: Array<{ jobId: string; jobToken: string }>,
  signal?: AbortSignal,
): Promise<LookupJobsResponse> {
  return requestJson<LookupJobsResponse>("/api/jobs/lookup", {
    method: "POST",
    body: { credentials: credentials.slice(0, MAX_VAULT_ENTRIES) },
    signal,
  });
}

export function getJobDetail(
  jobId: string,
  jobToken: string,
  sinceEventId = 0,
  signal?: AbortSignal,
): Promise<JobDetailResponse> {
  const qs = sinceEventId > 0 ? `?sinceEventId=${encodeURIComponent(String(sinceEventId))}` : "";
  return requestJson<JobDetailResponse>(`/api/jobs/${encodeURIComponent(jobId)}${qs}`, {
    jobToken,
    signal,
  });
}

export function cancelJob(
  jobId: string,
  jobToken: string,
  signal?: AbortSignal,
): Promise<CancelJobResponse> {
  return requestJson<CancelJobResponse>(`/api/jobs/${encodeURIComponent(jobId)}`, {
    method: "DELETE",
    jobToken,
    signal,
  });
}

export function initFileUpload(
  jobId: string,
  jobToken: string,
  fileId: string,
  signal?: AbortSignal,
): Promise<InitMultipartResponse> {
  return requestJson<InitMultipartResponse>(
    `/api/jobs/${encodeURIComponent(jobId)}/uploads/init`,
    {
      method: "POST",
      body: { fileId },
      jobToken,
      signal,
    },
  );
}

export function signParts(
  jobId: string,
  jobToken: string,
  fileId: string,
  partNumbers: number[],
  signal?: AbortSignal,
): Promise<SignPartsResponse> {
  return requestJson<SignPartsResponse>(
    `/api/jobs/${encodeURIComponent(jobId)}/uploads/sign-parts`,
    {
      method: "POST",
      body: { fileId, partNumbers },
      jobToken,
      signal,
    },
  );
}

export function listUploadedParts(
  jobId: string,
  jobToken: string,
  fileId: string,
  signal?: AbortSignal,
): Promise<ListPartsResponse> {
  return requestJson<ListPartsResponse>(
    `/api/jobs/${encodeURIComponent(jobId)}/uploads/${encodeURIComponent(fileId)}/parts`,
    {
      method: "GET",
      jobToken,
      signal,
    },
  );
}

export function completeFileUpload(
  jobId: string,
  jobToken: string,
  payload: CompleteFileUploadRequest,
  signal?: AbortSignal,
): Promise<CompleteFileUploadResponse> {
  return requestJson<CompleteFileUploadResponse>(
    `/api/jobs/${encodeURIComponent(jobId)}/uploads/complete`,
    {
      method: "POST",
      body: payload,
      jobToken,
      signal,
    },
  );
}

export function abortFileUpload(
  jobId: string,
  jobToken: string,
  fileId: string,
  signal?: AbortSignal,
): Promise<AbortFileUploadResponse> {
  return requestJson<AbortFileUploadResponse>(
    `/api/jobs/${encodeURIComponent(jobId)}/uploads/abort`,
    {
      method: "POST",
      body: { fileId },
      jobToken,
      signal,
    },
  );
}

export function approveRecipe(
  jobId: string,
  jobToken: string,
  payload: ApproveRecipeRequest,
  signal?: AbortSignal,
): Promise<ApproveRecipeResponse> {
  return requestJson<ApproveRecipeResponse>(
    `/api/jobs/${encodeURIComponent(jobId)}/recipe/approve`,
    {
      method: "POST",
      body: payload,
      jobToken,
      signal,
    },
  );
}

export function getDownloadUrls(
  jobId: string,
  jobToken: string,
  signal?: AbortSignal,
): Promise<DownloadUrlsResponse> {
  return requestJson<DownloadUrlsResponse>(
    `/api/jobs/${encodeURIComponent(jobId)}/downloads`,
    {
      jobToken,
      signal,
    },
  );
}

function triggerAnchorDownload(href: string, fileName: string): void {
  const link = document.createElement("a");
  link.href = href;
  link.download = fileName;
  link.rel = "noopener noreferrer";
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
}

/**
 * Download an output artifact safely:
 * - local_dev edge URLs: fetch with Authorization Bearer header, then save as Blob (no tokens in query strings).
 * - presigned R2 URLs: open direct download without attaching any Authorization header.
 */
export async function downloadArtifact(
  url: string,
  fileName: string,
  jobId: string,
  jobToken: string,
): Promise<void> {
  if (!isLocalDevJobUrl(url, jobId, "downloads")) {
    triggerAnchorDownload(url, fileName);
    return;
  }

  const response = await fetch(url, {
    method: "GET",
    headers: {
      Authorization: `Bearer ${jobToken}`,
    },
  });
  if (!response.ok) {
    throw new ApiError(
      `Download failed (${response.status}). Links expire automatically; try refreshing.`,
      response.status,
      "download_failed",
    );
  }
  const blob = await response.blob();
  const objectUrl = URL.createObjectURL(blob);
  try {
    triggerAnchorDownload(objectUrl, fileName);
  } finally {
    window.setTimeout(() => URL.revokeObjectURL(objectUrl), 10_000);
  }
}
