-- =============================================================================
-- QAnalysis D1 Database Schema (Migration 0001)
-- Optimized for Cloudflare D1 Free Tier daily row-read/write enforcement.
-- Every hot query uses an explicit covering index and bounded LIMIT.
-- No raw dataset rows or unmasked PII are EVER stored in D1.
-- =============================================================================

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  token_hash TEXT NOT NULL,
  dataset_name TEXT NOT NULL,
  mode TEXT NOT NULL CHECK (mode IN ('auto_apply', 'review_rules')),
  status TEXT NOT NULL CHECK (status IN (
    'created',
    'uploading',
    'profiling',
    'planning',
    'awaiting_review',
    'cleaning',
    'verifying',
    'completed',
    'failed',
    'cancelled',
    'expired'
  )),
  stage_progress INTEGER NOT NULL DEFAULT 0 CHECK (stage_progress >= 0 AND stage_progress <= 100),
  total_files INTEGER NOT NULL DEFAULT 0,
  total_bytes INTEGER NOT NULL DEFAULT 0,
  uploaded_files INTEGER NOT NULL DEFAULT 0,
  uploaded_bytes INTEGER NOT NULL DEFAULT 0,
  input_prefix TEXT NOT NULL,
  output_prefix TEXT NOT NULL,
  artifact_prefix TEXT NOT NULL,
  quality_score_before REAL,
  quality_score_after REAL,
  anomalies_caught INTEGER NOT NULL DEFAULT 0,
  pii_fields_detected INTEGER NOT NULL DEFAULT 0,
  pii_values_masked INTEGER NOT NULL DEFAULT 0,
  rows_input INTEGER,
  rows_output INTEGER,
  rows_deduplicated INTEGER,
  output_parquet_bytes INTEGER,
  planner_mode TEXT,
  llm_prompt_tokens INTEGER NOT NULL DEFAULT 0,
  llm_completion_tokens INTEGER NOT NULL DEFAULT 0,
  input_manifest_sha256 TEXT,
  recipe_sha256 TEXT,
  output_sha256 TEXT,
  error_code TEXT,
  error_message TEXT,
  expires_at TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_jobs_created_at ON jobs (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_status_updated ON jobs (status, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_expires_at ON jobs (expires_at);

CREATE TABLE IF NOT EXISTS job_files (
  id TEXT PRIMARY KEY,
  job_id TEXT NOT NULL,
  relative_path TEXT NOT NULL,
  file_name TEXT NOT NULL,
  content_type TEXT NOT NULL,
  file_format TEXT NOT NULL CHECK (file_format IN ('csv', 'tsv', 'parquet', 'jsonl', 'json')),
  size_bytes INTEGER NOT NULL,
  part_size_bytes INTEGER NOT NULL,
  total_parts INTEGER NOT NULL,
  object_key TEXT NOT NULL,
  upload_id TEXT,
  upload_mode TEXT NOT NULL CHECK (upload_mode IN ('multipart', 'single', 'local_dev')),
  status TEXT NOT NULL CHECK (status IN ('pending', 'uploading', 'completed', 'aborted', 'failed')),
  uploaded_bytes INTEGER NOT NULL DEFAULT 0,
  etag TEXT,
  client_sha256 TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  FOREIGN KEY (job_id) REFERENCES jobs(id) ON DELETE CASCADE,
  UNIQUE (job_id, relative_path)
);

CREATE INDEX IF NOT EXISTS idx_job_files_job_status ON job_files (job_id, status);

CREATE TABLE IF NOT EXISTS job_fingerprints (
  job_id TEXT PRIMARY KEY,
  fingerprint_json TEXT NOT NULL,
  byte_size INTEGER NOT NULL,
  column_count INTEGER NOT NULL,
  drift_count INTEGER NOT NULL,
  pii_column_count INTEGER NOT NULL,
  created_at TEXT NOT NULL,
  FOREIGN KEY (job_id) REFERENCES jobs(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS job_recipes (
  job_id TEXT PRIMARY KEY,
  recipe_json TEXT NOT NULL,
  recipe_sha256 TEXT NOT NULL,
  source TEXT NOT NULL CHECK (source IN ('llm_groq', 'llm_gemini', 'llm_openai_compatible', 'deterministic_fallback', 'user_edited')),
  approved INTEGER NOT NULL DEFAULT 0,
  approved_at TEXT,
  llm_model TEXT,
  prompt_tokens INTEGER NOT NULL DEFAULT 0,
  completion_tokens INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  FOREIGN KEY (job_id) REFERENCES jobs(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS job_audits (
  job_id TEXT PRIMARY KEY,
  audit_json TEXT NOT NULL,
  input_manifest_sha256 TEXT NOT NULL,
  recipe_sha256 TEXT NOT NULL,
  output_sha256 TEXT NOT NULL,
  report_object_key TEXT NOT NULL,
  parquet_manifest_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  FOREIGN KEY (job_id) REFERENCES jobs(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS job_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id TEXT NOT NULL,
  stage TEXT NOT NULL,
  level TEXT NOT NULL CHECK (level IN ('info', 'warning', 'error', 'metric')),
  message TEXT NOT NULL,
  metrics_json TEXT,
  created_at TEXT NOT NULL,
  FOREIGN KEY (job_id) REFERENCES jobs(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_job_events_job_cursor ON job_events (job_id, id ASC);
