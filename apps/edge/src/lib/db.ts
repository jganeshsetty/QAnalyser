import type {
  CleaningRecipe,
  ComplianceAuditReport,
  DatasetFingerprint,
  FileUploadStatus,
  JobDetailResponse,
  JobEvent,
  JobMode,
  JobStatus,
  JobSummary,
  ManifestFile,
  OutputArtifactFile,
  RecipeSource,
  SupportedFileFormat,
  UploadMode,
} from "@qanalysis/contracts";

export const MAX_FILES_PER_JOB = 200;
export const MAX_EVENTS_PAGE_SIZE = 100;

export interface JobRow {
  id: string;
  token_hash: string;
  dataset_name: string;
  mode: JobMode;
  status: JobStatus;
  stage_progress: number;
  total_files: number;
  total_bytes: number;
  uploaded_files: number;
  uploaded_bytes: number;
  input_prefix: string;
  output_prefix: string;
  artifact_prefix: string;
  quality_score_before: number | null;
  quality_score_after: number | null;
  anomalies_caught: number;
  pii_fields_detected: number;
  pii_values_masked: number;
  rows_input: number | null;
  rows_output: number | null;
  rows_deduplicated: number | null;
  output_parquet_bytes: number | null;
  planner_mode: string | null;
  llm_prompt_tokens: number;
  llm_completion_tokens: number;
  input_manifest_sha256: string | null;
  recipe_sha256: string | null;
  output_sha256: string | null;
  error_code: string | null;
  error_message: string | null;
  expires_at: string;
  created_at: string;
  updated_at: string;
}

export interface JobFileRow {
  id: string;
  job_id: string;
  relative_path: string;
  file_name: string;
  content_type: string;
  file_format: SupportedFileFormat;
  size_bytes: number;
  part_size_bytes: number;
  total_parts: number;
  object_key: string;
  upload_id: string | null;
  upload_mode: UploadMode;
  status: FileUploadStatus;
  uploaded_bytes: number;
  etag: string | null;
  client_sha256: string | null;
  created_at: string;
  updated_at: string;
}

export interface JobFingerprintRow {
  job_id: string;
  fingerprint_json: string;
  byte_size: number;
  column_count: number;
  drift_count: number;
  pii_column_count: number;
  created_at: string;
}

export interface JobRecipeRow {
  job_id: string;
  recipe_json: string;
  recipe_sha256: string;
  source: RecipeSource;
  approved: number;
  approved_at: string | null;
  llm_model: string | null;
  prompt_tokens: number;
  completion_tokens: number;
  created_at: string;
  updated_at: string;
}

export interface JobAuditRow {
  job_id: string;
  audit_json: string;
  input_manifest_sha256: string;
  recipe_sha256: string;
  output_sha256: string;
  report_object_key: string;
  parquet_manifest_json: string;
  created_at: string;
}

export interface JobEventRow {
  id: number;
  job_id: string;
  stage: string;
  level: "info" | "warning" | "error" | "metric";
  message: string;
  metrics_json: string | null;
  created_at: string;
}

export function mapJobRowToSummary(row: JobRow): JobSummary {
  return {
    id: row.id,
    datasetName: row.dataset_name,
    mode: row.mode,
    status: row.status,
    stageProgress: row.stage_progress,
    totalFiles: row.total_files,
    totalBytes: row.total_bytes,
    uploadedFiles: row.uploaded_files,
    uploadedBytes: row.uploaded_bytes,
    qualityScoreBefore: row.quality_score_before,
    qualityScoreAfter: row.quality_score_after,
    anomaliesCaught: row.anomalies_caught,
    piiFieldsDetected: row.pii_fields_detected,
    piiValuesMasked: row.pii_values_masked,
    rowsInput: row.rows_input,
    rowsOutput: row.rows_output,
    rowsDeduplicated: row.rows_deduplicated,
    outputParquetBytes: row.output_parquet_bytes,
    plannerMode: row.planner_mode,
    llmPromptTokens: row.llm_prompt_tokens,
    llmCompletionTokens: row.llm_completion_tokens,
    inputManifestSha256: row.input_manifest_sha256,
    recipeSha256: row.recipe_sha256,
    outputSha256: row.output_sha256,
    errorCode: row.error_code,
    errorMessage: row.error_message,
    expiresAt: row.expires_at,
    createdAt: row.created_at,
    updatedAt: row.updated_at,
  };
}

export function mapFileRowToManifest(row: JobFileRow): ManifestFile {
  return {
    id: row.id,
    relativePath: row.relative_path,
    fileName: row.file_name,
    contentType: row.content_type,
    fileFormat: row.file_format,
    sizeBytes: row.size_bytes,
    partSizeBytes: row.part_size_bytes,
    totalParts: row.total_parts,
    objectKey: row.object_key,
    uploadMode: row.upload_mode,
    status: row.status,
    uploadedBytes: row.uploaded_bytes,
    etag: row.etag,
    clientSha256: row.client_sha256,
    updatedAt: row.updated_at,
  };
}

export function mapEventRow(row: JobEventRow): JobEvent {
  let metrics: JobEvent["metrics"] | undefined;
  if (row.metrics_json) {
    try {
      const parsed = JSON.parse(row.metrics_json) as unknown;
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        metrics = parsed as JobEvent["metrics"];
      }
    } catch {
      metrics = undefined;
    }
  }
  const event: JobEvent = {
    id: row.id,
    jobId: row.job_id,
    stage: row.stage,
    level: row.level,
    message: row.message,
    createdAt: row.created_at,
  };
  if (metrics !== undefined) {
    event.metrics = metrics;
  }
  return event;
}

export function isTerminalJobStatus(status: JobStatus): boolean {
  return (
    status === "completed" ||
    status === "failed" ||
    status === "cancelled" ||
    status === "expired"
  );
}

const JOB_SELECT_COLUMNS = `
  id, token_hash, dataset_name, mode, status, stage_progress,
  total_files, total_bytes, uploaded_files, uploaded_bytes,
  input_prefix, output_prefix, artifact_prefix,
  quality_score_before, quality_score_after,
  anomalies_caught, pii_fields_detected, pii_values_masked,
  rows_input, rows_output, rows_deduplicated, output_parquet_bytes,
  planner_mode, llm_prompt_tokens, llm_completion_tokens,
  input_manifest_sha256, recipe_sha256, output_sha256,
  error_code, error_message, expires_at, created_at, updated_at
`;

const JOB_FILE_SELECT_COLUMNS = `
  id, job_id, relative_path, file_name, content_type, file_format,
  size_bytes, part_size_bytes, total_parts, object_key, upload_id,
  upload_mode, status, uploaded_bytes, etag, client_sha256,
  created_at, updated_at
`;

export async function getJobRowById(db: D1Database, jobId: string): Promise<JobRow | null> {
  const row = await db
    .prepare(`SELECT ${JOB_SELECT_COLUMNS} FROM jobs WHERE id = ? LIMIT 1`)
    .bind(jobId)
    .first<JobRow>();
  return row ?? null;
}

export async function listJobFiles(db: D1Database, jobId: string): Promise<JobFileRow[]> {
  const result = await db
    .prepare(
      `SELECT ${JOB_FILE_SELECT_COLUMNS} FROM job_files WHERE job_id = ? ORDER BY relative_path ASC LIMIT ?`,
    )
    .bind(jobId, MAX_FILES_PER_JOB)
    .all<JobFileRow>();
  return result.results;
}

export async function getJobFile(
  db: D1Database,
  jobId: string,
  fileId: string,
): Promise<JobFileRow | null> {
  const row = await db
    .prepare(
      `SELECT ${JOB_FILE_SELECT_COLUMNS} FROM job_files WHERE job_id = ? AND id = ? LIMIT 1`,
    )
    .bind(jobId, fileId)
    .first<JobFileRow>();
  return row ?? null;
}

export async function getJobFingerprint(
  db: D1Database,
  jobId: string,
): Promise<JobFingerprintRow | null> {
  const row = await db
    .prepare(
      `SELECT job_id, fingerprint_json, byte_size, column_count, drift_count, pii_column_count, created_at
       FROM job_fingerprints WHERE job_id = ? LIMIT 1`,
    )
    .bind(jobId)
    .first<JobFingerprintRow>();
  return row ?? null;
}

export async function getJobRecipe(db: D1Database, jobId: string): Promise<JobRecipeRow | null> {
  const row = await db
    .prepare(
      `SELECT job_id, recipe_json, recipe_sha256, source, approved, approved_at,
              llm_model, prompt_tokens, completion_tokens, created_at, updated_at
       FROM job_recipes WHERE job_id = ? LIMIT 1`,
    )
    .bind(jobId)
    .first<JobRecipeRow>();
  return row ?? null;
}

export async function getJobAudit(db: D1Database, jobId: string): Promise<JobAuditRow | null> {
  const row = await db
    .prepare(
      `SELECT job_id, audit_json, input_manifest_sha256, recipe_sha256, output_sha256,
              report_object_key, parquet_manifest_json, created_at
       FROM job_audits WHERE job_id = ? LIMIT 1`,
    )
    .bind(jobId)
    .first<JobAuditRow>();
  return row ?? null;
}

export async function listJobEvents(
  db: D1Database,
  jobId: string,
  sinceEventId = 0,
  limit = MAX_EVENTS_PAGE_SIZE,
): Promise<JobEvent[]> {
  const safeSince = Number.isFinite(sinceEventId) && sinceEventId >= 0 ? Math.floor(sinceEventId) : 0;
  const safeLimit = Math.min(MAX_EVENTS_PAGE_SIZE, Math.max(1, Math.floor(limit)));
  const result = await db
    .prepare(
      `SELECT id, job_id, stage, level, message, metrics_json, created_at
       FROM job_events
       WHERE job_id = ? AND id > ?
       ORDER BY id ASC
       LIMIT ?`,
    )
    .bind(jobId, safeSince, safeLimit)
    .all<JobEventRow>();
  return result.results.map(mapEventRow);
}

export async function appendJobEvent(
  db: D1Database,
  params: {
    jobId: string;
    stage: string;
    level: "info" | "warning" | "error" | "metric";
    message: string;
    metrics?: Record<string, number | string | boolean>;
    createdAt?: string;
  },
): Promise<void> {
  const safeMessage = params.message.slice(0, 1000);
  const safeStage = params.stage.slice(0, 64);
  const metricsJson = params.metrics ? JSON.stringify(params.metrics) : null;
  const timestamp = params.createdAt ?? new Date().toISOString();
  await db
    .prepare(
      `INSERT INTO job_events (job_id, stage, level, message, metrics_json, created_at)
       VALUES (?, ?, ?, ?, ?, ?)`,
    )
    .bind(params.jobId, safeStage, params.level, safeMessage, metricsJson, timestamp)
    .run();
}

export interface CreateJobDbInput {
  id: string;
  tokenHash: string;
  datasetName: string;
  mode: JobMode;
  totalFiles: number;
  totalBytes: number;
  inputPrefix: string;
  outputPrefix: string;
  artifactPrefix: string;
  expiresAt: string;
  now: string;
  files: Array<{
    id: string;
    relativePath: string;
    fileName: string;
    contentType: string;
    fileFormat: SupportedFileFormat;
    sizeBytes: number;
    partSizeBytes: number;
    totalParts: number;
    objectKey: string;
    uploadMode: UploadMode;
    clientSha256: string | null;
  }>;
}

export async function createJobWithFiles(
  db: D1Database,
  input: CreateJobDbInput,
): Promise<void> {
  const statements: D1PreparedStatement[] = [
    db
      .prepare(
        `INSERT INTO jobs (
          id, token_hash, dataset_name, mode, status, stage_progress,
          total_files, total_bytes, uploaded_files, uploaded_bytes,
          input_prefix, output_prefix, artifact_prefix,
          expires_at, created_at, updated_at
        ) VALUES (?, ?, ?, ?, 'created', 0, ?, ?, 0, 0, ?, ?, ?, ?, ?, ?)`,
      )
      .bind(
        input.id,
        input.tokenHash,
        input.datasetName,
        input.mode,
        input.totalFiles,
        input.totalBytes,
        input.inputPrefix,
        input.outputPrefix,
        input.artifactPrefix,
        input.expiresAt,
        input.now,
        input.now,
      ),
  ];

  for (const file of input.files) {
    statements.push(
      db
        .prepare(
          `INSERT INTO job_files (
            id, job_id, relative_path, file_name, content_type, file_format,
            size_bytes, part_size_bytes, total_parts, object_key, upload_id,
            upload_mode, status, uploaded_bytes, etag, client_sha256,
            created_at, updated_at
          ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, 'pending', 0, NULL, ?, ?, ?)`,
        )
        .bind(
          file.id,
          input.id,
          file.relativePath,
          file.fileName,
          file.contentType,
          file.fileFormat,
          file.sizeBytes,
          file.partSizeBytes,
          file.totalParts,
          file.objectKey,
          file.uploadMode,
          file.clientSha256,
          input.now,
          input.now,
        ),
    );
  }

  statements.push(
    db
      .prepare(
        `INSERT INTO job_events (job_id, stage, level, message, metrics_json, created_at)
         VALUES (?, 'created', 'info', ?, ?, ?)`,
      )
      .bind(
        input.id,
        `Job created for ${input.totalFiles} file(s). Auto-deletion scheduled in 24 hours.`,
        JSON.stringify({ totalFiles: input.totalFiles, totalBytes: input.totalBytes }),
        input.now,
      ),
  );

  // D1 batch is atomic and handles up to 500+ statements; chunk safely if very large
  const CHUNK_SIZE = 100;
  for (let i = 0; i < statements.length; i += CHUNK_SIZE) {
    await db.batch(statements.slice(i, i + CHUNK_SIZE));
  }
}

export async function markFileUploading(
  db: D1Database,
  params: {
    jobId: string;
    fileId: string;
    uploadId: string | null;
    now: string;
  },
): Promise<void> {
  await db.batch([
    db
      .prepare(
        `UPDATE job_files
         SET status = 'uploading', upload_id = ?, updated_at = ?
         WHERE job_id = ? AND id = ?`,
      )
      .bind(params.uploadId, params.now, params.jobId, params.fileId),
    db
      .prepare(
        `UPDATE jobs
         SET status = CASE WHEN status = 'created' THEN 'uploading' ELSE status END,
             stage_progress = CASE WHEN stage_progress < 5 THEN 5 ELSE stage_progress END,
             updated_at = ?
         WHERE id = ?`,
      )
      .bind(params.now, params.jobId),
  ]);
}

export async function markFileCompleted(
  db: D1Database,
  params: {
    jobId: string;
    fileId: string;
    uploadedBytes: number;
    etag: string;
    clientSha256: string | null;
    now: string;
  },
): Promise<void> {
  await db
    .prepare(
      `UPDATE job_files
       SET status = 'completed',
           uploaded_bytes = ?,
           etag = ?,
           client_sha256 = COALESCE(?, client_sha256),
           upload_id = NULL,
           updated_at = ?
       WHERE job_id = ? AND id = ?`,
    )
    .bind(
      params.uploadedBytes,
      params.etag,
      params.clientSha256,
      params.now,
      params.jobId,
      params.fileId,
    )
    .run();
}

export async function markFileAborted(
  db: D1Database,
  params: { jobId: string; fileId: string; now: string },
): Promise<void> {
  await db
    .prepare(
      `UPDATE job_files
       SET status = 'aborted', upload_id = NULL, updated_at = ?
       WHERE job_id = ? AND id = ?`,
    )
    .bind(params.now, params.jobId, params.fileId)
    .run();
}

export async function updateJobUploadProgress(
  db: D1Database,
  params: {
    jobId: string;
    uploadedFiles: number;
    uploadedBytes: number;
    stageProgress: number;
    now: string;
  },
): Promise<void> {
  await db
    .prepare(
      `UPDATE jobs
       SET uploaded_files = ?,
           uploaded_bytes = ?,
           stage_progress = CASE WHEN stage_progress < ? THEN ? ELSE stage_progress END,
           updated_at = ?
       WHERE id = ?`,
    )
    .bind(
      params.uploadedFiles,
      params.uploadedBytes,
      params.stageProgress,
      params.stageProgress,
      params.now,
      params.jobId,
    )
    .run();
}

export async function markJobProfiling(
  db: D1Database,
  params: {
    jobId: string;
    inputManifestSha256: string;
    uploadedFiles: number;
    uploadedBytes: number;
    now: string;
  },
): Promise<boolean> {
  const result = await db
    .prepare(
      `UPDATE jobs
       SET status = 'profiling',
           stage_progress = 15,
           uploaded_files = ?,
           uploaded_bytes = ?,
           input_manifest_sha256 = ?,
           updated_at = ?
       WHERE id = ? AND status IN ('created', 'uploading')`,
    )
    .bind(
      params.uploadedFiles,
      params.uploadedBytes,
      params.inputManifestSha256,
      params.now,
      params.jobId,
    )
    .run();
  return Number(result.meta.changes ?? 0) === 1;
}

export async function markJobCancelled(
  db: D1Database,
  params: { jobId: string; now: string },
): Promise<void> {
  await db
    .prepare(
      `UPDATE jobs
       SET status = 'cancelled',
           updated_at = ?
       WHERE id = ?`,
    )
    .bind(params.now, params.jobId)
    .run();
}

export async function markJobFailed(
  db: D1Database,
  params: {
    jobId: string;
    errorCode: string;
    errorMessage: string;
    now: string;
  },
): Promise<void> {
  const safeCode = params.errorCode.slice(0, 64);
  const safeMessage = params.errorMessage.slice(0, 1000);
  await db.batch([
    db
      .prepare(
        `UPDATE jobs
         SET status = 'failed',
             error_code = ?,
             error_message = ?,
             updated_at = ?
         WHERE id = ? AND status NOT IN ('cancelled', 'completed')`,
      )
      .bind(safeCode, safeMessage, params.now, params.jobId),
    db
      .prepare(
        `INSERT INTO job_events (job_id, stage, level, message, metrics_json, created_at)
         VALUES (?, 'error', 'error', ?, ?, ?)`,
      )
      .bind(
        params.jobId,
        `${safeCode}: ${safeMessage}`,
        JSON.stringify({ errorCode: safeCode }),
        params.now,
      ),
  ]);
}

export async function saveFingerprintAndStartPlanning(
  db: D1Database,
  params: {
    jobId: string;
    fingerprint: DatasetFingerprint;
    fingerprintJson: string;
    byteSize: number;
    now: string;
  },
): Promise<void> {
  await db.batch([
    db
      .prepare(
        `INSERT INTO job_fingerprints (
          job_id, fingerprint_json, byte_size, column_count, drift_count, pii_column_count, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(job_id) DO UPDATE SET
          fingerprint_json = excluded.fingerprint_json,
          byte_size = excluded.byte_size,
          column_count = excluded.column_count,
          drift_count = excluded.drift_count,
          pii_column_count = excluded.pii_column_count,
          created_at = excluded.created_at`,
      )
      .bind(
        params.jobId,
        params.fingerprintJson,
        params.byteSize,
        params.fingerprint.unifiedColumnCount,
        params.fingerprint.schemaDrift.length,
        params.fingerprint.piiColumnCount,
        params.now,
      ),
    db
      .prepare(
        `UPDATE jobs
         SET status = 'planning',
             stage_progress = 30,
             quality_score_before = ?,
             anomalies_caught = ?,
             pii_fields_detected = ?,
             rows_input = ?,
             updated_at = ?
         WHERE id = ? AND status NOT IN ('cancelled', 'completed', 'failed', 'expired')`,
      )
      .bind(
        params.fingerprint.qualityScoreBefore,
        params.fingerprint.anomaliesCount,
        params.fingerprint.piiColumnCount,
        params.fingerprint.unifiedRowCount,
        params.now,
        params.jobId,
      ),
  ]);
}

export async function saveRecipeAndTransition(
  db: D1Database,
  params: {
    jobId: string;
    recipe: CleaningRecipe;
    recipeJson: string;
    recipeSha256: string;
    source: RecipeSource;
    approved: boolean;
    llmModel: string | null;
    promptTokens: number;
    completionTokens: number;
    nextStatus: "awaiting_review" | "cleaning";
    nextProgress: number;
    now: string;
  },
): Promise<void> {
  const approvedFlag = params.approved ? 1 : 0;
  const approvedAt = params.approved ? params.now : null;
  await db.batch([
    db
      .prepare(
        `INSERT INTO job_recipes (
          job_id, recipe_json, recipe_sha256, source, approved, approved_at,
          llm_model, prompt_tokens, completion_tokens, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(job_id) DO UPDATE SET
          recipe_json = excluded.recipe_json,
          recipe_sha256 = excluded.recipe_sha256,
          source = excluded.source,
          approved = excluded.approved,
          approved_at = excluded.approved_at,
          llm_model = excluded.llm_model,
          prompt_tokens = excluded.prompt_tokens,
          completion_tokens = excluded.completion_tokens,
          updated_at = excluded.updated_at`,
      )
      .bind(
        params.jobId,
        params.recipeJson,
        params.recipeSha256,
        params.source,
        approvedFlag,
        approvedAt,
        params.llmModel,
        params.promptTokens,
        params.completionTokens,
        params.now,
        params.now,
      ),
    db
      .prepare(
        `UPDATE jobs
         SET status = ?,
             stage_progress = ?,
             planner_mode = ?,
             llm_prompt_tokens = ?,
             llm_completion_tokens = ?,
             recipe_sha256 = ?,
             updated_at = ?
         WHERE id = ? AND status NOT IN ('cancelled', 'completed', 'failed', 'expired')`,
      )
      .bind(
        params.nextStatus,
        params.nextProgress,
        params.source,
        params.promptTokens,
        params.completionTokens,
        params.recipeSha256,
        params.now,
        params.jobId,
      ),
  ]);
}

export async function updateJobProgress(
  db: D1Database,
  params: {
    jobId: string;
    status?: "profiling" | "planning" | "awaiting_review" | "cleaning" | "verifying";
    stageProgress: number;
    stage: string;
    level: "info" | "warning" | "error" | "metric";
    message: string;
    metrics?: Record<string, number | string | boolean>;
    now: string;
  },
): Promise<void> {
  const safeProgress = Math.min(99, Math.max(0, Math.floor(params.stageProgress)));
  const metricsJson = params.metrics ? JSON.stringify(params.metrics) : null;
  const statements: D1PreparedStatement[] = [];
  if (params.status) {
    statements.push(
      db
        .prepare(
          `UPDATE jobs
           SET status = ?,
               stage_progress = ?,
               updated_at = ?
           WHERE id = ? AND status NOT IN ('cancelled', 'completed', 'failed', 'expired')`,
        )
        .bind(params.status, safeProgress, params.now, params.jobId),
    );
  } else {
    statements.push(
      db
        .prepare(
          `UPDATE jobs
           SET stage_progress = ?,
               updated_at = ?
           WHERE id = ? AND status NOT IN ('cancelled', 'completed', 'failed', 'expired')`,
        )
        .bind(safeProgress, params.now, params.jobId),
    );
  }
  statements.push(
    db
      .prepare(
        `INSERT INTO job_events (job_id, stage, level, message, metrics_json, created_at)
         VALUES (?, ?, ?, ?, ?, ?)`,
      )
      .bind(
        params.jobId,
        params.stage.slice(0, 64),
        params.level,
        params.message.slice(0, 1000),
        metricsJson,
        params.now,
      ),
  );
  await db.batch(statements);
}

export async function saveJobCompletion(
  db: D1Database,
  params: {
    jobId: string;
    audit: ComplianceAuditReport;
    auditJson: string;
    reportObjectKey: string;
    parquetManifestJson: string;
    now: string;
  },
): Promise<void> {
  const { audit } = params;
  await db.batch([
    db
      .prepare(
        `INSERT INTO job_audits (
          job_id, audit_json, input_manifest_sha256, recipe_sha256, output_sha256,
          report_object_key, parquet_manifest_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(job_id) DO UPDATE SET
          audit_json = excluded.audit_json,
          input_manifest_sha256 = excluded.input_manifest_sha256,
          recipe_sha256 = excluded.recipe_sha256,
          output_sha256 = excluded.output_sha256,
          report_object_key = excluded.report_object_key,
          parquet_manifest_json = excluded.parquet_manifest_json,
          created_at = excluded.created_at`,
      )
      .bind(
        params.jobId,
        params.auditJson,
        audit.lineage.inputManifestSha256,
        audit.lineage.recipeSha256,
        audit.lineage.outputSha256,
        params.reportObjectKey,
        params.parquetManifestJson,
        params.now,
      ),
    db
      .prepare(
        `UPDATE jobs
         SET status = 'completed',
             stage_progress = 100,
             quality_score_before = ?,
             quality_score_after = ?,
             anomalies_caught = ?,
             pii_fields_detected = ?,
             pii_values_masked = ?,
             rows_input = ?,
             rows_output = ?,
             rows_deduplicated = ?,
             output_parquet_bytes = ?,
             input_manifest_sha256 = ?,
             recipe_sha256 = ?,
             output_sha256 = ?,
             error_code = NULL,
             error_message = NULL,
             updated_at = ?
         WHERE id = ? AND status NOT IN ('cancelled')`,
      )
      .bind(
        audit.metrics.qualityScoreBefore,
        audit.metrics.qualityScoreAfter,
        audit.metrics.anomaliesCaught,
        audit.metrics.piiFieldsDetected,
        audit.metrics.piiValuesMasked,
        audit.metrics.rowsInput,
        audit.metrics.rowsOutput,
        audit.metrics.rowsDeduplicated,
        audit.metrics.bytesOutputParquet,
        audit.lineage.inputManifestSha256,
        audit.lineage.recipeSha256,
        audit.lineage.outputSha256,
        params.now,
        params.jobId,
      ),
    db
      .prepare(
        `INSERT INTO job_events (job_id, stage, level, message, metrics_json, created_at)
         VALUES (?, 'completed', 'metric', ?, ?, ?)`,
      )
      .bind(
        params.jobId,
        `Pipeline completed. Quality ${audit.metrics.qualityScoreBefore.toFixed(1)} -> ${audit.metrics.qualityScoreAfter.toFixed(1)}.`,
        JSON.stringify({
          rowsOutput: audit.metrics.rowsOutput,
          bytesOutputParquet: audit.metrics.bytesOutputParquet,
          qualityScoreAfter: audit.metrics.qualityScoreAfter,
          piiValuesMasked: audit.metrics.piiValuesMasked,
        }),
        params.now,
      ),
  ]);
}

export async function getJobDetail(
  db: D1Database,
  jobRow: JobRow,
  sinceEventId = 0,
): Promise<JobDetailResponse> {
  const [fileRows, fingerprintRow, recipeRow, auditRow, events] = await Promise.all([
    listJobFiles(db, jobRow.id),
    getJobFingerprint(db, jobRow.id),
    getJobRecipe(db, jobRow.id),
    getJobAudit(db, jobRow.id),
    listJobEvents(db, jobRow.id, sinceEventId, MAX_EVENTS_PAGE_SIZE),
  ]);

  const fingerprint = fingerprintRow
    ? (JSON.parse(fingerprintRow.fingerprint_json) as DatasetFingerprint)
    : null;
  const recipe = recipeRow
    ? {
        recipe: JSON.parse(recipeRow.recipe_json) as CleaningRecipe,
        recipeSha256: recipeRow.recipe_sha256,
        source: recipeRow.source,
        approved: recipeRow.approved === 1,
        approvedAt: recipeRow.approved_at,
        llmModel: recipeRow.llm_model,
        promptTokens: recipeRow.prompt_tokens,
        completionTokens: recipeRow.completion_tokens,
      }
    : null;
  const audit = auditRow
    ? (JSON.parse(auditRow.audit_json) as ComplianceAuditReport)
    : null;

  const lastEvent = events.at(-1);
  const lastEventId = lastEvent ? lastEvent.id : Math.max(0, Math.floor(sinceEventId));

  return {
    job: mapJobRowToSummary(jobRow),
    files: fileRows.map(mapFileRowToManifest),
    fingerprint,
    recipe,
    audit,
    events,
    lastEventId,
  };
}

export function parseAuditParquetFiles(auditRow: JobAuditRow): OutputArtifactFile[] {
  const parsed = JSON.parse(auditRow.parquet_manifest_json) as unknown;
  if (!Array.isArray(parsed)) return [];
  return parsed as OutputArtifactFile[];
}

export async function listExpiredJobsForCleanup(
  db: D1Database,
  params: { nowIso: string; cutoff12hIso: string; limit?: number },
): Promise<JobRow[]> {
  const limit = Math.min(200, Math.max(1, Math.floor(params.limit ?? 50)));
  const result = await db
    .prepare(
      `SELECT *
       FROM jobs
       WHERE status != 'expired'
         AND (expires_at <= ? OR created_at <= ?)
       ORDER BY expires_at ASC
       LIMIT ?`,
    )
    .bind(params.nowIso, params.cutoff12hIso, limit)
    .all<JobRow>();
  return result.results ?? [];
}

export async function markJobExpired(
  db: D1Database,
  params: {
    jobId: string;
    deletedObjects: number;
    abortedUploads: number;
    now: string;
  },
): Promise<void> {
  await db.batch([
    db
      .prepare(
        `UPDATE jobs
         SET status = 'expired',
             updated_at = ?
         WHERE id = ? AND status != 'expired'`,
      )
      .bind(params.now, params.jobId),
    db
      .prepare(
        `INSERT INTO job_events (job_id, stage, level, message, metrics_json, created_at)
         VALUES (?, 'expired', 'info', ?, ?, ?)`,
      )
      .bind(
        params.jobId,
        `12-hour retention policy purged ${params.deletedObjects} R2 object(s) and aborted ${params.abortedUploads} open upload(s).`,
        JSON.stringify({
          deletedObjects: params.deletedObjects,
          abortedUploads: params.abortedUploads,
        }),
        params.now,
      ),
  ]);
}
