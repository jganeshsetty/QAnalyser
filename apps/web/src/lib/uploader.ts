import {
  computeAdaptivePartSize,
  detectFileFormat,
  sanitizeRelativePath,
  type JobSummary,
  type ManifestFile,
  type SupportedFileFormat,
} from "@qanalysis/contracts";
import {
  abortFileUpload,
  ApiError,
  completeFileUpload,
  initFileUpload,
  isLocalDevJobUrl,
  listUploadedParts,
  signParts,
} from "./api";

export const SIGN_PARTS_BATCH_SIZE = 16;
export const MAX_CONCURRENT_FILES = 2;
export const MAX_CONCURRENT_PARTS_PER_FILE = 6;
export const MAX_PART_RETRIES = 3;
const RESUME_STORAGE_PREFIX = "qanalysis.upload.v1:";

interface PersistedUploadSession {
  jobId: string;
  fileId: string;
  uploadId: string;
  partSize: number;
}

function resumeStorageKey(jobId: string, fileId: string): string {
  return `${RESUME_STORAGE_PREFIX}${jobId}:${fileId}`;
}

function saveUploadSession(session: PersistedUploadSession): void {
  try {
    window.localStorage.setItem(
      resumeStorageKey(session.jobId, session.fileId),
      JSON.stringify(session),
    );
  } catch {
    // Ignore storage quota/disabled errors.
  }
}

function loadUploadSession(jobId: string, fileId: string): PersistedUploadSession | null {
  try {
    const raw = window.localStorage.getItem(resumeStorageKey(jobId, fileId));
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<PersistedUploadSession>;
    if (
      parsed.jobId === jobId &&
      parsed.fileId === fileId &&
      typeof parsed.uploadId === "string" &&
      parsed.uploadId.length > 0 &&
      typeof parsed.partSize === "number" &&
      parsed.partSize > 0
    ) {
      return parsed as PersistedUploadSession;
    }
  } catch {
    // Ignore corrupt entries.
  }
  return null;
}

function clearUploadSession(jobId: string, fileId: string): void {
  try {
    window.localStorage.removeItem(resumeStorageKey(jobId, fileId));
  } catch {
    // Ignore errors.
  }
}

const IGNORED_FILENAMES = new Set([
  ".ds_store",
  "thumbs.db",
  "desktop.ini",
  ".gitkeep",
]);

export interface SelectedLocalFile {
  id: string;
  file: File;
  relativePath: string;
  fileName: string;
  fileFormat: SupportedFileFormat;
  contentType: string;
  sizeBytes: number;
  partSizeBytes: number;
  totalParts: number;
}

export interface SkippedLocalFile {
  rawPath: string;
  reason: "hidden_system_file" | "unsupported_format" | "invalid_path" | "duplicate_path";
  detail: string;
}

export interface ManifestSelectionResult {
  files: SelectedLocalFile[];
  skipped: SkippedLocalFile[];
  totalBytes: number;
}

export interface PartByteRange {
  partNumber: number;
  start: number;
  end: number;
  sizeBytes: number;
}

export type QueueItemStatus =
  | "pending"
  | "initializing"
  | "uploading"
  | "completing"
  | "completed"
  | "failed"
  | "cancelled";

export interface UploadQueueItem {
  fileId: string;
  localId: string;
  relativePath: string;
  fileName: string;
  fileFormat: SupportedFileFormat;
  sizeBytes: number;
  partSizeBytes: number;
  totalParts: number;
  completedParts: number;
  uploadedBytes: number;
  bytesPerSecond: number;
  status: QueueItemStatus;
  errorMessage: string | null;
  activeChunkBytes: number;
}

export interface UploadPoolSnapshot {
  items: UploadQueueItem[];
  activeChunkBytesInMemory: number;
  peakChunkBytesInMemory: number;
  totalBytes: number;
  uploadedBytes: number;
  completedFiles: number;
  totalFiles: number;
  aggregateBytesPerSecond: number;
  allCompleted: boolean;
  hasFailures: boolean;
  isRunning: boolean;
}

export function planFileParts(fileSizeBytes: number): {
  partSizeBytes: number;
  totalParts: number;
} {
  return computeAdaptivePartSize(fileSizeBytes);
}

export function getPartByteRange(
  fileSizeBytes: number,
  partSizeBytes: number,
  partNumber: number,
): PartByteRange {
  if (partNumber < 1 || !Number.isInteger(partNumber)) {
    throw new Error(`Invalid partNumber: ${partNumber}`);
  }
  if (fileSizeBytes <= 0) {
    return { partNumber: 1, start: 0, end: 0, sizeBytes: 0 };
  }
  const start = (partNumber - 1) * partSizeBytes;
  const end = Math.min(fileSizeBytes, start + partSizeBytes);
  if (start >= fileSizeBytes) {
    throw new Error(`Part ${partNumber} exceeds file size ${fileSizeBytes}`);
  }
  return { partNumber, start, end, sizeBytes: end - start };
}

export function computeRetryDelayMs(
  attempt: number,
  baseMs = 400,
  maxMs = 8000,
  randomFn: () => number = Math.random,
): number {
  const safeAttempt = Math.max(0, attempt);
  const exp = Math.min(maxMs, baseMs * Math.pow(2, safeAttempt));
  const jitterFactor = 0.75 + 0.5 * Math.max(0, Math.min(1, randomFn()));
  return Math.round(exp * jitterFactor);
}

export function normalizeEtag(raw: string | null | undefined): string | null {
  if (!raw) return null;
  const trimmed = raw.trim();
  if (!trimmed) return null;
  // Preserve quotes stripped or keep inner token clean for S3/R2 XML completion.
  const unquoted = trimmed.replace(/^"+|"+$/g, "").trim();
  return unquoted.length > 0 ? unquoted : null;
}

function isHiddenOrSystemPath(rawPath: string): boolean {
  const normalized = rawPath.replace(/\\/g, "/");
  const segments = normalized.split("/").filter(Boolean);
  for (const seg of segments) {
    const lower = seg.toLowerCase();
    if (IGNORED_FILENAMES.has(lower) || lower === "__macosx") {
      return true;
    }
    if (seg.startsWith(".") && seg !== "." && seg !== "..") {
      return true;
    }
  }
  return false;
}

export function inferContentType(format: SupportedFileFormat): string {
  switch (format) {
    case "csv":
      return "text/csv";
    case "tsv":
      return "text/tab-separated-values";
    case "xlsx":
      return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
    case "parquet":
      return "application/vnd.apache.parquet";
    case "jsonl":
      return "application/x-ndjson";
    case "json":
      return "application/json";
    case "zip":
      return "application/zip";
    case "gz":
      return "application/gzip";
  }
}

export function buildManifestSelection(
  entries: ReadonlyArray<{ file: File; rawPath: string }>,
  existingPaths: ReadonlySet<string> = new Set(),
): ManifestSelectionResult {
  const files: SelectedLocalFile[] = [];
  const skipped: SkippedLocalFile[] = [];
  const seen = new Set<string>(existingPaths);
  let totalBytes = 0;

  for (const { file, rawPath } of entries) {
    const candidatePath = rawPath || file.name;
    if (isHiddenOrSystemPath(candidatePath)) {
      skipped.push({
        rawPath: candidatePath,
        reason: "hidden_system_file",
        detail: "Hidden or system metadata file ignored",
      });
      continue;
    }

    let safePath: string;
    try {
      safePath = sanitizeRelativePath(candidatePath);
    } catch (err) {
      skipped.push({
        rawPath: candidatePath,
        reason: "invalid_path",
        detail: err instanceof Error ? err.message : "Invalid relative path",
      });
      continue;
    }

    if (seen.has(safePath)) {
      skipped.push({
        rawPath: safePath,
        reason: "duplicate_path",
        detail: "Duplicate relative path already in manifest",
      });
      continue;
    }

    const fileName = safePath.split("/").pop() ?? file.name;
    const format = detectFileFormat(fileName);
    if (!format) {
      skipped.push({
        rawPath: safePath,
        reason: "unsupported_format",
        detail: "Priority formats: .csv, .zip (recommended) · Also supports .xlsx, .tsv, .parquet, .jsonl, .ndjson, .json, .gz",
      });
      continue;
    }

    const { partSizeBytes, totalParts } = planFileParts(file.size);
    const id = `${safePath}::${file.size}::${file.lastModified}`;
    seen.add(safePath);
    totalBytes += file.size;
    files.push({
      id,
      file,
      relativePath: safePath,
      fileName,
      fileFormat: format,
      contentType: file.type && file.type.length > 0 && file.type.length <= 128
        ? file.type
        : inferContentType(format),
      sizeBytes: file.size,
      partSizeBytes,
      totalParts,
    });
  }

  return { files, skipped, totalBytes };
}

export function extractEntriesFromFileList(
  fileList: FileList | File[],
): Array<{ file: File; rawPath: string }> {
  const result: Array<{ file: File; rawPath: string }> = [];
  for (const file of Array.from(fileList)) {
    const withRel = file as File & { webkitRelativePath?: string };
    const rawPath =
      withRel.webkitRelativePath && withRel.webkitRelativePath.length > 0
        ? withRel.webkitRelativePath
        : file.name;
    result.push({ file, rawPath });
  }
  return result;
}

interface FileSystemEntryLike {
  isFile: boolean;
  isDirectory: boolean;
  name: string;
  fullPath: string;
  file?: (success: (f: File) => void, error?: (err: unknown) => void) => void;
  createReader?: () => {
    readEntries: (
      success: (entries: FileSystemEntryLike[]) => void,
      error?: (err: unknown) => void,
    ) => void;
  };
}

async function readAllDirectoryEntries(
  reader: NonNullable<FileSystemEntryLike["createReader"]> extends () => infer R ? R : never,
): Promise<FileSystemEntryLike[]> {
  const all: FileSystemEntryLike[] = [];
  // Chrome returns entries in batches of up to 100; loop until empty.
  while (true) {
    const batch = await new Promise<FileSystemEntryLike[]>((resolve, reject) => {
      reader.readEntries(resolve, reject);
    });
    if (!batch.length) break;
    all.push(...batch);
  }
  return all;
}

async function traverseEntry(
  entry: FileSystemEntryLike,
  prefix: string,
  out: Array<{ file: File; rawPath: string }>,
): Promise<void> {
  if (entry.isFile && entry.file) {
    const file = await new Promise<File>((resolve, reject) => {
      entry.file?.(resolve, reject);
    });
    const relPath = prefix ? `${prefix}/${entry.name}` : entry.name;
    out.push({ file, rawPath: relPath });
    return;
  }
  if (entry.isDirectory && entry.createReader) {
    const reader = entry.createReader();
    const children = await readAllDirectoryEntries(reader);
    const nextPrefix = prefix ? `${prefix}/${entry.name}` : entry.name;
    for (const child of children) {
      await traverseEntry(child, nextPrefix, out);
    }
  }
}

export async function extractDroppedEntries(
  dataTransfer: DataTransfer,
): Promise<Array<{ file: File; rawPath: string }>> {
  const items = dataTransfer.items ? Array.from(dataTransfer.items) : [];
  const entries: FileSystemEntryLike[] = [];

  for (const item of items) {
    const withEntry = item as DataTransferItem & {
      webkitGetAsEntry?: () => FileSystemEntryLike | null;
    };
    if (typeof withEntry.webkitGetAsEntry === "function") {
      const entry = withEntry.webkitGetAsEntry();
      if (entry) entries.push(entry);
    }
  }

  if (entries.length === 0) {
    return extractEntriesFromFileList(dataTransfer.files);
  }

  const out: Array<{ file: File; rawPath: string }> = [];
  for (const entry of entries) {
    await traverseEntry(entry, "", out);
  }
  return out;
}

function sleepAbortable(ms: number, signal: AbortSignal): Promise<void> {
  if (signal.aborted) {
    return Promise.reject(new DOMException("Upload cancelled", "AbortError"));
  }
  return new Promise((resolve, reject) => {
    const timer = window.setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      window.clearTimeout(timer);
      reject(new DOMException("Upload cancelled", "AbortError"));
    };
    signal.addEventListener("abort", onAbort, { once: true });
  });
}

function isAbortError(err: unknown): boolean {
  return (
    (err instanceof DOMException && err.name === "AbortError") ||
    (err instanceof Error && err.name === "AbortError")
  );
}

interface PutPartResult {
  etag: string;
  status: number;
}

function putChunkWithXhr(
  url: string,
  chunk: Blob,
  contentType: string | null,
  authHeader: string | null,
  signal: AbortSignal,
  onProgress: (loadedBytes: number) => void,
): Promise<PutPartResult> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(new DOMException("Upload cancelled", "AbortError"));
      return;
    }

    const xhr = new XMLHttpRequest();
    xhr.open("PUT", url, true);
    if (authHeader) {
      xhr.setRequestHeader("Authorization", authHeader);
    }
    if (contentType) {
      xhr.setRequestHeader("Content-Type", contentType);
    }

    const onAbort = () => {
      xhr.abort();
    };
    signal.addEventListener("abort", onAbort, { once: true });

    const cleanup = () => {
      signal.removeEventListener("abort", onAbort);
    };

    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) {
        onProgress(Math.min(chunk.size, event.loaded));
      }
    };

    xhr.onload = () => {
      cleanup();
      if (xhr.status >= 200 && xhr.status < 300) {
        let etag = normalizeEtag(xhr.getResponseHeader("ETag"));
        if (!etag && authHeader && xhr.responseText) {
          // local_dev edge sink returns { etag } JSON as fallback.
          try {
            const parsed = JSON.parse(xhr.responseText) as Record<string, unknown>;
            if (typeof parsed.etag === "string") {
              etag = normalizeEtag(parsed.etag);
            }
          } catch {
            // Keep null.
          }
        }
        if (!etag) {
          reject(
            new ApiError(
              "Upload succeeded but the storage ETag header was hidden. Ensure bucket CORS includes ExposeHeaders: [\"ETag\"].",
              xhr.status,
              "missing_etag_cors",
            ),
          );
          return;
        }
        onProgress(chunk.size);
        resolve({ etag, status: xhr.status });
        return;
      }

      reject(
        new ApiError(
          `Part upload failed with HTTP ${xhr.status}`,
          xhr.status,
          xhr.status === 403 || xhr.status === 401 ? "url_expired" : "part_upload_failed",
        ),
      );
    };

    xhr.onerror = () => {
      cleanup();
      reject(
        new ApiError(
          "Network or CORS error while uploading chunk directly to storage.",
          0,
          "network_error",
        ),
      );
    };

    xhr.onabort = () => {
      cleanup();
      reject(new DOMException("Upload cancelled", "AbortError"));
    };

    xhr.send(chunk);
  });
}

export interface MultipartUploadManagerOptions {
  jobId: string;
  jobToken: string;
  localFiles: SelectedLocalFile[];
  manifestFiles: ManifestFile[];
  onSnapshot: (snapshot: UploadPoolSnapshot) => void;
  onJobUpdated?: (job: JobSummary, allFilesUploaded: boolean, triggered: boolean) => void;
}

interface InternalFileState {
  local: SelectedLocalFile;
  manifest: ManifestFile;
  item: UploadQueueItem;
  controller: AbortController | null;
  partProgress: Map<number, number>;
  completedEtags: Map<number, string>;
  urlCache: Map<number, string>;
  bytesWindow: Array<{ ts: number; bytes: number }>;
  lastLoadedSample: number;
}

export class MultipartUploadManager {
  private readonly jobId: string;
  private readonly jobToken: string;
  private readonly states: Map<string, InternalFileState> = new Map();
  private readonly onSnapshot: (snapshot: UploadPoolSnapshot) => void;
  private readonly onJobUpdated?: (
    job: JobSummary,
    allFilesUploaded: boolean,
    triggered: boolean,
  ) => void;

  private activeChunkBytesInMemory = 0;
  private peakChunkBytesInMemory = 0;
  private isRunning = false;
  private cancelledAll = false;
  private emitTimer: number | null = null;
  private lastEmitTs = 0;

  constructor(options: MultipartUploadManagerOptions) {
    this.jobId = options.jobId;
    this.jobToken = options.jobToken;
    this.onSnapshot = options.onSnapshot;
    this.onJobUpdated = options.onJobUpdated;

    const byPath = new Map<string, SelectedLocalFile>();
    for (const lf of options.localFiles) {
      byPath.set(lf.relativePath, lf);
    }

    for (const mf of options.manifestFiles) {
      const local = byPath.get(mf.relativePath);
      if (!local) continue;
      this.states.set(mf.id, {
        local,
        manifest: mf,
        item: {
          fileId: mf.id,
          localId: local.id,
          relativePath: mf.relativePath,
          fileName: mf.fileName,
          fileFormat: mf.fileFormat,
          sizeBytes: mf.sizeBytes,
          partSizeBytes: mf.partSizeBytes,
          totalParts: mf.totalParts,
          completedParts: 0,
          uploadedBytes: 0,
          bytesPerSecond: 0,
          status: mf.status === "completed" ? "completed" : "pending",
          errorMessage: null,
          activeChunkBytes: 0,
        },
        controller: null,
        partProgress: new Map(),
        completedEtags: new Map(),
        urlCache: new Map(),
        bytesWindow: [],
        lastLoadedSample: 0,
      });
    }
  }

  getSnapshot(): UploadPoolSnapshot {
    const items = Array.from(this.states.values()).map((s) => ({ ...s.item }));
    let totalBytes = 0;
    let uploadedBytes = 0;
    let completedFiles = 0;
    let hasFailures = false;
    let aggregateBytesPerSecond = 0;

    for (const item of items) {
      totalBytes += item.sizeBytes;
      uploadedBytes += item.uploadedBytes;
      if (item.status === "completed") completedFiles += 1;
      if (item.status === "failed") hasFailures = true;
      if (item.status === "uploading") {
        aggregateBytesPerSecond += item.bytesPerSecond;
      }
    }

    return {
      items,
      activeChunkBytesInMemory: this.activeChunkBytesInMemory,
      peakChunkBytesInMemory: this.peakChunkBytesInMemory,
      totalBytes,
      uploadedBytes,
      completedFiles,
      totalFiles: items.length,
      aggregateBytesPerSecond,
      allCompleted: items.length > 0 && completedFiles === items.length,
      hasFailures,
      isRunning: this.isRunning,
    };
  }

  private emit(force = false): void {
    const now = performance.now();
    if (force || now - this.lastEmitTs >= 140) {
      if (this.emitTimer !== null) {
        window.clearTimeout(this.emitTimer);
        this.emitTimer = null;
      }
      this.lastEmitTs = now;
      this.onSnapshot(this.getSnapshot());
      return;
    }
    if (this.emitTimer === null) {
      this.emitTimer = window.setTimeout(() => {
        this.emitTimer = null;
        this.lastEmitTs = performance.now();
        this.onSnapshot(this.getSnapshot());
      }, 150);
    }
  }

  private updateThroughput(state: InternalFileState, newTotalBytes: number): void {
    const now = performance.now();
    const delta = Math.max(0, newTotalBytes - state.lastLoadedSample);
    state.lastLoadedSample = newTotalBytes;
    if (delta > 0) {
      state.bytesWindow.push({ ts: now, bytes: delta });
    }
    const cutoff = now - 3000;
    while (state.bytesWindow.length > 0 && (state.bytesWindow[0]?.ts ?? 0) < cutoff) {
      state.bytesWindow.shift();
    }
    const sumBytes = state.bytesWindow.reduce((acc, s) => acc + s.bytes, 0);
    const oldestTs = state.bytesWindow[0]?.ts ?? now;
    const elapsedSec = Math.max(0.25, (now - oldestTs) / 1000);
    state.item.bytesPerSecond = state.item.status === "uploading" ? sumBytes / elapsedSec : 0;
  }

  private recomputeFileProgress(state: InternalFileState): void {
    let total = 0;
    for (const val of state.partProgress.values()) {
      total += val;
    }
    state.item.uploadedBytes = Math.min(state.item.sizeBytes, total);
    state.item.completedParts = state.completedEtags.size;
    this.updateThroughput(state, state.item.uploadedBytes);
  }

  private trackMemory(state: InternalFileState, deltaBytes: number): void {
    this.activeChunkBytesInMemory = Math.max(0, this.activeChunkBytesInMemory + deltaBytes);
    state.item.activeChunkBytes = Math.max(0, state.item.activeChunkBytes + deltaBytes);
    if (this.activeChunkBytesInMemory > this.peakChunkBytesInMemory) {
      this.peakChunkBytesInMemory = this.activeChunkBytesInMemory;
    }
  }

  async start(): Promise<UploadPoolSnapshot> {
    if (this.isRunning) return this.getSnapshot();
    this.isRunning = true;
    this.cancelledAll = false;
    this.emit(true);

    const queue = Array.from(this.states.values())
      .filter((s) => s.item.status === "pending" || s.item.status === "failed")
      .map((s) => s.item.fileId);

    await this.runQueue(queue);
    this.isRunning = false;
    this.emit(true);
    return this.getSnapshot();
  }

  async retryFile(fileId: string): Promise<UploadPoolSnapshot> {
    const state = this.states.get(fileId);
    if (!state || state.item.status === "completed") {
      return this.getSnapshot();
    }
    const wasCancelled = state.item.status === "cancelled";
    state.item.status = "pending";
    state.item.errorMessage = null;
    state.item.bytesPerSecond = 0;
    state.bytesWindow = [];
    if (wasCancelled) {
      // Server aborted the previous multipart uploadId, so start fresh cleanly.
      state.completedEtags.clear();
      state.partProgress.clear();
      state.urlCache.clear();
      state.lastLoadedSample = 0;
      state.item.completedParts = 0;
      state.item.uploadedBytes = 0;
    }
    this.cancelledAll = false;

    const alreadyRunning = this.isRunning;
    this.isRunning = true;
    this.emit(true);
    await this.uploadSingleFile(state);
    if (!alreadyRunning) {
      this.isRunning = false;
    }
    this.emit(true);
    return this.getSnapshot();
  }

  cancelFile(fileId: string): void {
    const state = this.states.get(fileId);
    if (!state) return;
    if (state.item.status === "completed" || state.item.status === "cancelled") {
      return;
    }
    state.controller?.abort();
    clearUploadSession(this.jobId, fileId);
    state.item.status = "cancelled";
    state.item.bytesPerSecond = 0;
    state.item.errorMessage = "Cancelled by user";
    this.emit(true);
    void abortFileUpload(this.jobId, this.jobToken, fileId).catch(() => {
      // Best-effort abort cleanup on server.
    });
  }

  cancelAll(): void {
    this.cancelledAll = true;
    for (const state of this.states.values()) {
      if (state.item.status !== "completed" && state.item.status !== "cancelled") {
        this.cancelFile(state.item.fileId);
      }
    }
    this.isRunning = false;
    this.emit(true);
  }

  private async runQueue(fileIds: string[]): Promise<void> {
    let cursor = 0;
    const worker = async () => {
      while (!this.cancelledAll) {
        const idx = cursor++;
        if (idx >= fileIds.length) return;
        const fileId = fileIds[idx];
        if (!fileId) return;
        const state = this.states.get(fileId);
        if (!state || state.item.status === "completed" || state.item.status === "cancelled") {
          continue;
        }
        await this.uploadSingleFile(state);
      }
    };

    const workers = Array.from(
      { length: Math.min(MAX_CONCURRENT_FILES, Math.max(1, fileIds.length)) },
      () => worker(),
    );
    await Promise.all(workers);
  }

  private async ensureSignedUrl(
    state: InternalFileState,
    partNumber: number,
    pendingToSign: number[],
    forceRefresh: boolean,
    signal: AbortSignal,
  ): Promise<string> {
    if (!forceRefresh) {
      const cached = state.urlCache.get(partNumber);
      if (cached) return cached;
    }

    const batch = forceRefresh
      ? [partNumber]
      : pendingToSign.slice(0, SIGN_PARTS_BATCH_SIZE);
    if (!batch.includes(partNumber)) {
      batch.unshift(partNumber);
    }

    const response = await signParts(
      this.jobId,
      this.jobToken,
      state.item.fileId,
      batch.slice(0, SIGN_PARTS_BATCH_SIZE),
      signal,
    );
    for (const signed of response.parts) {
      state.urlCache.set(signed.partNumber, signed.url);
    }
    const resolved = state.urlCache.get(partNumber);
    if (!resolved) {
      throw new ApiError(`Missing presigned URL for part ${partNumber}`, 500, "sign_missing");
    }
    return resolved;
  }

  private async uploadSingleFile(state: InternalFileState): Promise<void> {
    const controller = new AbortController();
    state.controller = controller;
    const { signal } = controller;

    state.item.status = "initializing";
    state.item.errorMessage = null;
    this.emit(true);

    try {
      const init = await initFileUpload(this.jobId, this.jobToken, state.item.fileId, signal);
      state.manifest.partSizeBytes = init.partSizeBytes;
      state.manifest.totalParts = init.totalParts;
      state.item.partSizeBytes = init.partSizeBytes;
      state.item.totalParts = init.totalParts;

      // Persist {jobId, fileId, uploadId, partSize} and recover completed S3 parts on resume.
      if (init.uploadMode === "multipart" && init.uploadId) {
        const persisted = loadUploadSession(this.jobId, state.item.fileId);
        saveUploadSession({
          jobId: this.jobId,
          fileId: state.item.fileId,
          uploadId: init.uploadId,
          partSize: init.partSizeBytes,
        });
        if (
          state.completedEtags.size === 0 &&
          persisted &&
          persisted.uploadId === init.uploadId &&
          persisted.partSize === init.partSizeBytes
        ) {
          try {
            const existing = await listUploadedParts(
              this.jobId,
              this.jobToken,
              state.item.fileId,
              signal,
            );
            if (existing.uploadId === init.uploadId && existing.partSizeBytes === init.partSizeBytes) {
              for (const p of existing.parts) {
                const etag = normalizeEtag(p.etag);
                if (!etag) continue;
                state.completedEtags.set(p.partNumber, etag);
                state.partProgress.set(p.partNumber, p.sizeBytes);
              }
              this.recomputeFileProgress(state);
            }
          } catch {
            // Fall back cleanly to uploading missing parts from local state.
          }
        }
      }

      state.item.status = "uploading";
      this.emit(true);

      if (init.uploadMode === "single" && init.directPutUrl) {
        const chunkSize = state.local.file.size;
        this.trackMemory(state, chunkSize);
        try {
          const authHeader = isLocalDevJobUrl(init.directPutUrl, this.jobId, "uploads")
            ? `Bearer ${this.jobToken}`
            : null;
          const result = await this.uploadWithRetry(
            state,
            1,
            state.local.file,
            init.directPutUrl,
            authHeader,
            init.uploadMode,
            signal,
          );
          state.completedEtags.set(1, result.etag);
          state.partProgress.set(1, chunkSize);
          this.recomputeFileProgress(state);
        } finally {
          this.trackMemory(state, -chunkSize);
        }
      } else {
        const remainingParts: number[] = [];
        for (let p = 1; p <= init.totalParts; p++) {
          if (!state.completedEtags.has(p)) {
            remainingParts.push(p);
          }
        }

        let partCursor = 0;
        let signPromise: Promise<void> | null = null;

        const fetchUrlForPart = async (partNumber: number, forceRefresh: boolean): Promise<string> => {
          if (!forceRefresh) {
            const existing = state.urlCache.get(partNumber);
            if (existing) return existing;
          }
          // Serialize batch signing calls so parallel part workers share one pre-sign batch.
          while (signPromise) {
            await signPromise;
            if (!forceRefresh) {
              const afterWait = state.urlCache.get(partNumber);
              if (afterWait) return afterWait;
            }
          }
          const upcoming = remainingParts.filter(
            (p) => !state.completedEtags.has(p) && (forceRefresh ? p === partNumber : !state.urlCache.has(p)),
          );
          const task = (async () => {
            await this.ensureSignedUrl(state, partNumber, upcoming, forceRefresh, signal);
          })();
          signPromise = task;
          try {
            await task;
          } finally {
            signPromise = null;
          }
          const resolved = state.urlCache.get(partNumber);
          if (!resolved) {
            throw new ApiError(`Missing signed URL for part ${partNumber}`, 500, "sign_missing");
          }
          return resolved;
        };

        const runPartWorker = async () => {
          while (!signal.aborted) {
            const idx = partCursor++;
            if (idx >= remainingParts.length) return;
            const partNumber = remainingParts[idx];
            if (!partNumber) return;

            const range = getPartByteRange(state.local.file.size, init.partSizeBytes, partNumber);
            // Lazy slice immediately before uploading this part; never load full file into RAM.
            let chunk: Blob | null = state.local.file.slice(range.start, range.end);
            this.trackMemory(state, range.sizeBytes);
            this.emit();

            try {
              const result = await this.uploadMultipartPartWithRefresh(
                state,
                partNumber,
                chunk,
                init.uploadMode,
                fetchUrlForPart,
                signal,
              );
              state.completedEtags.set(partNumber, result.etag);
              state.partProgress.set(partNumber, range.sizeBytes);
              state.urlCache.delete(partNumber);
              this.recomputeFileProgress(state);
              this.emit();
            } finally {
              chunk = null;
              this.trackMemory(state, -range.sizeBytes);
              this.emit();
            }
          }
        };

        const partWorkers = Array.from(
          { length: Math.min(MAX_CONCURRENT_PARTS_PER_FILE, Math.max(1, remainingParts.length)) },
          () => runPartWorker(),
        );
        await Promise.all(partWorkers);
      }

      if (signal.aborted) {
        throw new DOMException("Upload cancelled", "AbortError");
      }

      state.item.status = "completing";
      state.item.bytesPerSecond = 0;
      this.emit(true);

      const parts = Array.from(state.completedEtags.entries())
        .sort((a, b) => a[0] - b[0])
        .map(([partNumber, etag]) => ({ partNumber, etag }));

      const completeRes = await completeFileUpload(
        this.jobId,
        this.jobToken,
        {
          fileId: state.item.fileId,
          parts,
        },
        signal,
      );

      state.manifest = completeRes.file;
      clearUploadSession(this.jobId, state.item.fileId);
      state.item.status = "completed";
      state.item.uploadedBytes = state.item.sizeBytes;
      state.item.completedParts = state.item.totalParts;
      state.item.bytesPerSecond = 0;
      this.onJobUpdated?.(completeRes.job, completeRes.allFilesUploaded, completeRes.triggered);
      this.emit(true);
    } catch (err) {
      if (isAbortError(err) || signal.aborted) {
        state.item.status = "cancelled";
        state.item.bytesPerSecond = 0;
        state.item.errorMessage = "Cancelled by user";
      } else {
        state.item.status = "failed";
        state.item.bytesPerSecond = 0;
        state.item.errorMessage =
          err instanceof Error ? err.message : "Upload failed unexpectedly";
      }
      this.emit(true);
    } finally {
      state.controller = null;
    }
  }

  private async uploadWithRetry(
    state: InternalFileState,
    partNumber: number,
    chunk: Blob,
    url: string,
    authHeader: string | null,
    uploadMode: "multipart" | "single" | "local_dev",
    signal: AbortSignal,
  ): Promise<PutPartResult> {
    let lastError: unknown;
    const contentType = uploadMode === "single" ? state.local.contentType : null;
    for (let attempt = 0; attempt <= MAX_PART_RETRIES; attempt++) {
      try {
        return await putChunkWithXhr(url, chunk, contentType, authHeader, signal, (loaded) => {
          state.partProgress.set(partNumber, loaded);
          this.recomputeFileProgress(state);
          this.emit();
        });
      } catch (err) {
        if (isAbortError(err)) throw err;
        lastError = err;
        if (attempt === MAX_PART_RETRIES) break;
        await sleepAbortable(computeRetryDelayMs(attempt), signal);
      }
    }
    throw lastError;
  }

  private async uploadMultipartPartWithRefresh(
    state: InternalFileState,
    partNumber: number,
    chunk: Blob,
    _uploadMode: "multipart" | "single" | "local_dev",
    fetchUrl: (partNumber: number, forceRefresh: boolean) => Promise<string>,
    signal: AbortSignal,
  ): Promise<PutPartResult> {
    let lastError: unknown;
    let forceRefresh = false;

    for (let attempt = 0; attempt <= MAX_PART_RETRIES; attempt++) {
      try {
        const url = await fetchUrl(partNumber, forceRefresh);
        forceRefresh = false;
        const authHeader = isLocalDevJobUrl(url, this.jobId, "uploads")
          ? `Bearer ${this.jobToken}`
          : null;
        return await putChunkWithXhr(url, chunk, null, authHeader, signal, (loaded) => {
          state.partProgress.set(partNumber, loaded);
          this.recomputeFileProgress(state);
          this.emit();
        });
      } catch (err) {
        if (isAbortError(err)) throw err;
        lastError = err;
        if (err instanceof ApiError && (err.status === 403 || err.status === 401 || err.code === "url_expired")) {
          forceRefresh = true;
          state.urlCache.delete(partNumber);
        }
        if (attempt === MAX_PART_RETRIES) break;
        await sleepAbortable(computeRetryDelayMs(attempt), signal);
      }
    }
    throw lastError;
  }
}
