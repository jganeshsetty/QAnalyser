"""Thread-safe WAL SQLite metadata store for 100% AWS EC2 deployments (replaces D1).

SECURITY INVARIANT: Stores only metadata, sanitized fingerprints, whitelisted recipes,
SHA-256 lineage digests, and progress events. NEVER stores raw dataset rows or unmasked PII.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

from qengine.models import utc_now_iso

MAX_FILES_PER_JOB = 200
MAX_EVENTS_PAGE_SIZE = 100

_SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  token_hash TEXT NOT NULL,
  dataset_name TEXT NOT NULL,
  mode TEXT NOT NULL CHECK (mode IN ('auto_apply', 'review_rules')),
  status TEXT NOT NULL CHECK (status IN (
    'created', 'uploading', 'profiling', 'planning', 'awaiting_review',
    'cleaning', 'verifying', 'completed', 'failed', 'cancelled', 'expired'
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
  file_format TEXT NOT NULL CHECK (file_format IN ('csv', 'tsv', 'xlsx', 'parquet', 'jsonl', 'json', 'zip', 'gz')),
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
  parent_file_id TEXT,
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
  source TEXT NOT NULL CHECK (source IN (
    'llm_groq', 'llm_gemini', 'llm_openai_compatible', 'deterministic_fallback', 'user_edited'
  )),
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
"""

TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled", "expired"})


def map_job_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "datasetName": row["dataset_name"],
        "mode": row["mode"],
        "status": row["status"],
        "stageProgress": int(row["stage_progress"]),
        "totalFiles": int(row["total_files"]),
        "totalBytes": int(row["total_bytes"]),
        "uploadedFiles": int(row["uploaded_files"]),
        "uploadedBytes": int(row["uploaded_bytes"]),
        "qualityScoreBefore": row["quality_score_before"],
        "qualityScoreAfter": row["quality_score_after"],
        "anomaliesCaught": int(row["anomalies_caught"]),
        "piiFieldsDetected": int(row["pii_fields_detected"]),
        "piiValuesMasked": int(row["pii_values_masked"]),
        "rowsInput": row["rows_input"],
        "rowsOutput": row["rows_output"],
        "rowsDeduplicated": row["rows_deduplicated"],
        "outputParquetBytes": row["output_parquet_bytes"],
        "plannerMode": row["planner_mode"],
        "llmPromptTokens": int(row["llm_prompt_tokens"]),
        "llmCompletionTokens": int(row["llm_completion_tokens"]),
        "inputManifestSha256": row["input_manifest_sha256"],
        "recipeSha256": row["recipe_sha256"],
        "outputSha256": row["output_sha256"],
        "errorCode": row["error_code"],
        "errorMessage": row["error_message"],
        "expiresAt": row["expires_at"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def map_file_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "relativePath": row["relative_path"],
        "fileName": row["file_name"],
        "contentType": row["content_type"],
        "fileFormat": row["file_format"],
        "sizeBytes": int(row["size_bytes"]),
        "partSizeBytes": int(row["part_size_bytes"]),
        "totalParts": int(row["total_parts"]),
        "objectKey": row["object_key"],
        "uploadMode": row["upload_mode"],
        "status": row["status"],
        "uploadedBytes": int(row["uploaded_bytes"]),
        "etag": row["etag"],
        "clientSha256": row["client_sha256"],
        "parentFileId": row["parent_file_id"] if "parent_file_id" in row.keys() else None,
        "updatedAt": row["updated_at"],
    }


def map_event_row(row: sqlite3.Row) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": int(row["id"]),
        "jobId": row["job_id"],
        "stage": row["stage"],
        "level": row["level"],
        "message": row["message"],
        "createdAt": row["created_at"],
    }
    if row["metrics_json"]:
        try:
            parsed = json.loads(row["metrics_json"])
            if isinstance(parsed, dict):
                out["metrics"] = parsed
        except json.JSONDecodeError:
            pass
    return out


class SqliteJobStore:
    """Thread-safe SQLite metadata store using WAL mode for low-RAM single-node EC2."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA busy_timeout = 5000")
            self._conn.execute("PRAGMA synchronous = NORMAL")
            self._conn.executescript(_SCHEMA_SQL)
            self._migrate_job_files_if_needed()
            self._conn.commit()

    def _migrate_job_files_if_needed(self) -> None:
        """Back up DB (.bak) and transactionally rebuild job_files if CHECK lacks 'zip'/'gz' or parent_file_id."""
        row = self._conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'job_files'"
        ).fetchone()
        if not row or not row["sql"]:
            return
        ddl = str(row["sql"])
        has_zip = "'zip'" in ddl
        has_gz = "'gz'" in ddl
        has_parent = "parent_file_id" in ddl
        if has_zip and has_gz and has_parent:
            return

        # WAL-safe online backup before destructive table rebuild.
        if self.db_path.is_file() and self.db_path.stat().st_size > 0:
            import time

            bak_path = self.db_path.with_name(f"{self.db_path.name}.bak.{int(time.time())}")
            bak_conn = sqlite3.connect(str(bak_path))
            try:
                self._conn.backup(bak_conn)
            finally:
                bak_conn.close()

        cols_existing = {str(r[1]) for r in self._conn.execute("PRAGMA table_info(job_files)").fetchall()}
        parent_select = "parent_file_id" if "parent_file_id" in cols_existing else "NULL"
        self._conn.execute("PRAGMA foreign_keys = OFF")
        self._conn.execute("BEGIN")
        try:
            self._conn.execute(
                """
                CREATE TABLE job_files_new (
                  id TEXT PRIMARY KEY,
                  job_id TEXT NOT NULL,
                  relative_path TEXT NOT NULL,
                  file_name TEXT NOT NULL,
                  content_type TEXT NOT NULL,
                  file_format TEXT NOT NULL CHECK (file_format IN ('csv', 'tsv', 'xlsx', 'parquet', 'jsonl', 'json', 'zip', 'gz')),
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
                  parent_file_id TEXT,
                  created_at TEXT NOT NULL,
                  updated_at TEXT NOT NULL,
                  FOREIGN KEY (job_id) REFERENCES jobs(id) ON DELETE CASCADE,
                  UNIQUE (job_id, relative_path)
                )
                """
            )
            self._conn.execute(
                f"""
                INSERT INTO job_files_new (
                  id, job_id, relative_path, file_name, content_type, file_format,
                  size_bytes, part_size_bytes, total_parts, object_key, upload_id,
                  upload_mode, status, uploaded_bytes, etag, client_sha256,
                  parent_file_id, created_at, updated_at
                )
                SELECT
                  id, job_id, relative_path, file_name, content_type, file_format,
                  size_bytes, part_size_bytes, total_parts, object_key, upload_id,
                  upload_mode, status, uploaded_bytes, etag, client_sha256,
                  {parent_select}, created_at, updated_at
                FROM job_files
                """
            )
            self._conn.execute("DROP TABLE job_files")
            self._conn.execute("ALTER TABLE job_files_new RENAME TO job_files")
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_job_files_job_status ON job_files (job_id, status)"
            )
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise
        finally:
            self._conn.execute("PRAGMA foreign_keys = ON")

    def register_zip_child_files(
        self,
        job_id: str,
        parent_file_id: str,
        children: list[dict[str, Any]],
    ) -> None:
        """Persist validated inner entries of a multi-file ZIP archive as tracked child records."""
        if not children:
            return
        now = utc_now_iso()
        with self._lock:
            for ch in children:
                self._conn.execute(
                    """
                    INSERT INTO job_files (
                      id, job_id, relative_path, file_name, content_type, file_format,
                      size_bytes, part_size_bytes, total_parts, object_key, upload_mode,
                      status, uploaded_bytes, etag, client_sha256, parent_file_id,
                      created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, 1, ?, ?, 'completed', ?, NULL, NULL, ?, ?, ?)
                    ON CONFLICT(job_id, relative_path) DO NOTHING
                    """,
                    (
                        ch["id"], job_id, ch["relativePath"], ch["fileName"], ch["contentType"],
                        ch["fileFormat"], int(ch["sizeBytes"]), ch["objectKey"], ch["uploadMode"],
                        int(ch["sizeBytes"]), parent_file_id, now, now,
                    ),
                )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def create_job_with_files(
        self,
        *,
        job_id: str,
        token_hash: str,
        dataset_name: str,
        mode: str,
        total_files: int,
        total_bytes: int,
        input_prefix: str,
        output_prefix: str,
        artifact_prefix: str,
        expires_at: str,
        now: str,
        files: list[dict[str, Any]],
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO jobs (
                  id, token_hash, dataset_name, mode, status, stage_progress,
                  total_files, total_bytes, input_prefix, output_prefix, artifact_prefix,
                  expires_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'created', 0, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id, token_hash, dataset_name, mode, total_files, total_bytes,
                    input_prefix, output_prefix, artifact_prefix, expires_at, now, now,
                ),
            )
            for f in files:
                self._conn.execute(
                    """
                    INSERT INTO job_files (
                      id, job_id, relative_path, file_name, content_type, file_format,
                      size_bytes, part_size_bytes, total_parts, object_key, upload_mode,
                      status, uploaded_bytes, client_sha256, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?, ?)
                    """,
                    (
                        f["id"], job_id, f["relativePath"], f["fileName"], f["contentType"],
                        f["fileFormat"], int(f["sizeBytes"]), int(f["partSizeBytes"]),
                        int(f["totalParts"]), f["objectKey"], f["uploadMode"],
                        f.get("clientSha256"), now, now,
                    ),
                )
            self._conn.execute(
                """
                INSERT INTO job_events (job_id, stage, level, message, created_at)
                VALUES (?, 'created', 'info', ?, ?)
                """,
                (job_id, f"Initialized job for {total_files} file(s).", now),
            )
            self._conn.commit()

    def get_job_row(self, job_id: str) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(
                "SELECT * FROM jobs WHERE id = ? LIMIT 1", (job_id,)
            ).fetchone()

    def list_job_files(self, job_id: str) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(
                "SELECT * FROM job_files WHERE job_id = ? ORDER BY relative_path ASC LIMIT ?",
                (job_id, MAX_FILES_PER_JOB),
            ).fetchall()

    def get_job_file(self, job_id: str, file_id: str) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(
                "SELECT * FROM job_files WHERE job_id = ? AND id = ? LIMIT 1",
                (job_id, file_id),
            ).fetchone()

    def mark_file_uploading(self, job_id: str, file_id: str, upload_id: str | None) -> None:
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                UPDATE job_files
                SET status = 'uploading', upload_id = ?, updated_at = ?
                WHERE job_id = ? AND id = ?
                """,
                (upload_id, now, job_id, file_id),
            )
            self._conn.execute(
                """
                UPDATE jobs
                SET status = CASE WHEN status = 'created' THEN 'uploading' ELSE status END,
                    stage_progress = CASE WHEN stage_progress < 5 THEN 5 ELSE stage_progress END,
                    updated_at = ?
                WHERE id = ? AND status IN ('created', 'uploading')
                """,
                (now, job_id),
            )
            self._conn.commit()

    def mark_file_completed(
        self,
        job_id: str,
        file_id: str,
        uploaded_bytes: int,
        etag: str,
        client_sha256: str | None,
    ) -> None:
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                UPDATE job_files
                SET status = 'completed', uploaded_bytes = ?, etag = ?,
                    client_sha256 = COALESCE(?, client_sha256), updated_at = ?
                WHERE job_id = ? AND id = ?
                """,
                (int(uploaded_bytes), etag, client_sha256, now, job_id, file_id),
            )
            self._conn.commit()

    def mark_file_aborted(self, job_id: str, file_id: str) -> None:
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                UPDATE job_files
                SET status = 'aborted', upload_id = NULL, updated_at = ?
                WHERE job_id = ? AND id = ?
                """,
                (now, job_id, file_id),
            )
            self._conn.commit()

    def update_job_upload_progress(
        self, job_id: str, uploaded_files: int, uploaded_bytes: int, stage_progress: int
    ) -> None:
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                UPDATE jobs
                SET status = 'uploading', uploaded_files = ?, uploaded_bytes = ?,
                    stage_progress = ?, updated_at = ?
                WHERE id = ? AND status IN ('created', 'uploading')
                """,
                (int(uploaded_files), int(uploaded_bytes), int(stage_progress), now, job_id),
            )
            self._conn.commit()

    def mark_job_profiling(
        self, job_id: str, input_manifest_sha256: str, uploaded_files: int, uploaded_bytes: int
    ) -> bool:
        now = utc_now_iso()
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE jobs
                SET status = 'profiling', stage_progress = 15,
                    input_manifest_sha256 = ?, uploaded_files = ?, uploaded_bytes = ?,
                    updated_at = ?
                WHERE id = ? AND status IN ('created', 'uploading')
                """,
                (input_manifest_sha256, int(uploaded_files), int(uploaded_bytes), now, job_id),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def update_job_progress(
        self, job_id: str, *, status: str | None = None, stage_progress: int
    ) -> None:
        now = utc_now_iso()
        with self._lock:
            if status:
                self._conn.execute(
                    """
                    UPDATE jobs
                    SET status = ?, stage_progress = ?, updated_at = ?
                    WHERE id = ? AND status NOT IN ('completed', 'failed', 'cancelled', 'expired')
                    """,
                    (status, max(0, min(100, int(stage_progress))), now, job_id),
                )
            else:
                self._conn.execute(
                    """
                    UPDATE jobs
                    SET stage_progress = ?, updated_at = ?
                    WHERE id = ? AND status NOT IN ('completed', 'failed', 'cancelled', 'expired')
                    """,
                    (max(0, min(100, int(stage_progress))), now, job_id),
                )
            self._conn.commit()

    def save_fingerprint(
        self,
        job_id: str,
        *,
        fingerprint_json: str,
        byte_size: int,
        column_count: int,
        drift_count: int,
        pii_column_count: int,
        quality_score_before: float,
        anomalies_caught: int,
        rows_input: int,
    ) -> None:
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO job_fingerprints (
                  job_id, fingerprint_json, byte_size, column_count, drift_count, pii_column_count, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                  fingerprint_json = excluded.fingerprint_json,
                  byte_size = excluded.byte_size,
                  column_count = excluded.column_count,
                  drift_count = excluded.drift_count,
                  pii_column_count = excluded.pii_column_count
                """,
                (job_id, fingerprint_json, byte_size, column_count, drift_count, pii_column_count, now),
            )
            self._conn.execute(
                """
                UPDATE jobs
                SET quality_score_before = ?, anomalies_caught = ?,
                    pii_fields_detected = ?, rows_input = ?, updated_at = ?
                WHERE id = ?
                """,
                (float(quality_score_before), int(anomalies_caught), int(pii_column_count), int(rows_input), now, job_id),
            )
            self._conn.commit()

    def get_fingerprint_json(self, job_id: str) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT fingerprint_json FROM job_fingerprints WHERE job_id = ? LIMIT 1",
                (job_id,),
            ).fetchone()
            return str(row["fingerprint_json"]) if row else None

    def save_recipe(
        self,
        job_id: str,
        *,
        recipe_json: str,
        recipe_sha256: str,
        source: str,
        approved: bool,
        next_status: str,
        next_progress: int,
        llm_model: str | None = None,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
    ) -> None:
        now = utc_now_iso()
        approved_int = 1 if approved else 0
        approved_at = now if approved else None
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO job_recipes (
                  job_id, recipe_json, recipe_sha256, source, approved, approved_at,
                  llm_model, prompt_tokens, completion_tokens, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                  recipe_json = excluded.recipe_json,
                  recipe_sha256 = excluded.recipe_sha256,
                  source = excluded.source,
                  approved = excluded.approved,
                  approved_at = COALESCE(excluded.approved_at, job_recipes.approved_at),
                  llm_model = excluded.llm_model,
                  prompt_tokens = excluded.prompt_tokens,
                  completion_tokens = excluded.completion_tokens,
                  updated_at = excluded.updated_at
                """,
                (
                    job_id, recipe_json, recipe_sha256, source, approved_int, approved_at,
                    llm_model, int(prompt_tokens), int(completion_tokens), now, now,
                ),
            )
            self._conn.execute(
                """
                UPDATE jobs
                SET status = ?, stage_progress = ?, recipe_sha256 = ?, planner_mode = ?,
                    llm_prompt_tokens = ?, llm_completion_tokens = ?, updated_at = ?
                WHERE id = ? AND status NOT IN ('completed', 'failed', 'cancelled', 'expired')
                """,
                (
                    next_status, int(next_progress), recipe_sha256, source,
                    int(prompt_tokens), int(completion_tokens), now, job_id,
                ),
            )
            self._conn.commit()

    def get_recipe_row(self, job_id: str) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(
                "SELECT * FROM job_recipes WHERE job_id = ? LIMIT 1", (job_id,)
            ).fetchone()

    def save_audit_completed(
        self,
        job_id: str,
        *,
        audit_json: str,
        input_manifest_sha256: str,
        recipe_sha256: str,
        output_sha256: str,
        report_object_key: str,
        parquet_manifest_json: str,
        quality_score_before: float,
        quality_score_after: float,
        pii_fields_detected: int,
        pii_values_masked: int,
        rows_input: int,
        rows_output: int,
        rows_deduplicated: int,
        output_parquet_bytes: int,
    ) -> None:
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO job_audits (
                  job_id, audit_json, input_manifest_sha256, recipe_sha256, output_sha256,
                  report_object_key, parquet_manifest_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                  audit_json = excluded.audit_json,
                  input_manifest_sha256 = excluded.input_manifest_sha256,
                  recipe_sha256 = excluded.recipe_sha256,
                  output_sha256 = excluded.output_sha256,
                  report_object_key = excluded.report_object_key,
                  parquet_manifest_json = excluded.parquet_manifest_json
                """,
                (
                    job_id, audit_json, input_manifest_sha256, recipe_sha256,
                    output_sha256, report_object_key, parquet_manifest_json, now,
                ),
            )
            self._conn.execute(
                """
                UPDATE jobs
                SET status = 'completed', stage_progress = 100,
                    quality_score_before = ?, quality_score_after = ?,
                    pii_fields_detected = ?, pii_values_masked = ?,
                    rows_input = ?, rows_output = ?, rows_deduplicated = ?,
                    output_parquet_bytes = ?, input_manifest_sha256 = ?,
                    recipe_sha256 = ?, output_sha256 = ?,
                    error_code = NULL, error_message = NULL, updated_at = ?
                WHERE id = ?
                """,
                (
                    float(quality_score_before), float(quality_score_after),
                    int(pii_fields_detected), int(pii_values_masked),
                    int(rows_input), int(rows_output), int(rows_deduplicated),
                    int(output_parquet_bytes), input_manifest_sha256,
                    recipe_sha256, output_sha256, now, job_id,
                ),
            )
            self._conn.commit()

    def get_audit_row(self, job_id: str) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(
                "SELECT * FROM job_audits WHERE job_id = ? LIMIT 1", (job_id,)
            ).fetchone()

    def mark_job_failed(self, job_id: str, error_code: str, error_message: str) -> None:
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                UPDATE jobs
                SET status = 'failed', error_code = ?, error_message = ?, updated_at = ?
                WHERE id = ? AND status NOT IN ('completed', 'cancelled', 'expired')
                """,
                (error_code[:64], error_message[:1000], now, job_id),
            )
            self._conn.execute(
                """
                INSERT INTO job_events (job_id, stage, level, message, created_at)
                VALUES (?, 'failed', 'error', ?, ?)
                """,
                (job_id, error_message[:600], now),
            )
            self._conn.commit()

    def mark_job_cancelled(self, job_id: str) -> None:
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                "UPDATE jobs SET status = 'cancelled', updated_at = ? WHERE id = ?",
                (now, job_id),
            )
            self._conn.commit()

    def fail_interrupted_active_jobs(self) -> int:
        """Mark interrupted local/EC2 worker jobs as failed on server restart so polling never hangs."""
        now = utc_now_iso()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT j.id FROM jobs j
                WHERE j.status IN ('profiling', 'planning', 'cleaning', 'verifying')
                  AND NOT EXISTS (
                      SELECT 1 FROM job_events e
                      WHERE e.job_id = j.id AND e.message LIKE '%AWS Batch Spot%'
                  )
                """
            ).fetchall()
            if not rows:
                return 0
            msg = "Engine container restarted while this job was running; please upload and run again."
            for r in rows:
                jid = str(r["id"])
                self._conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'failed', error_code = 'SERVER_RESTARTED', error_message = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (msg, now, jid),
                )
                self._conn.execute(
                    """
                    INSERT INTO job_events (job_id, stage, level, message, created_at)
                    VALUES (?, 'failed', 'error', ?, ?)
                    """,
                    (jid, msg, now),
                )
            self._conn.commit()
            return len(rows)

    def list_expired_jobs(self, now_iso: str, limit: int = 50) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(
                """
                SELECT * FROM jobs
                WHERE expires_at <= ?
                  AND status NOT IN ('expired', 'uploading', 'profiling', 'planning', 'cleaning', 'verifying')
                ORDER BY expires_at ASC LIMIT ?
                """,
                (now_iso, int(limit)),
            ).fetchall()

    def extend_job_expiry(self, job_id: str, new_expires_at: str) -> None:
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                UPDATE jobs
                SET expires_at = CASE WHEN expires_at < ? THEN ? ELSE expires_at END,
                    updated_at = ?
                WHERE id = ? AND status NOT IN ('cancelled', 'expired')
                """,
                (new_expires_at, new_expires_at, now, job_id),
            )
            self._conn.commit()

    def mark_job_expired(self, job_id: str) -> None:
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                "UPDATE jobs SET status = 'expired', updated_at = ? WHERE id = ?",
                (now, job_id),
            )
            self._conn.execute(
                """
                INSERT INTO job_events (job_id, stage, level, message, created_at)
                VALUES (?, 'expired', 'info', 'Temporary cloud artifacts purged after retention window.', ?)
                """,
                (job_id, now),
            )
            self._conn.commit()

    def append_event(
        self,
        job_id: str,
        stage: str,
        level: str,
        message: str,
        metrics: dict[str, Any] | None = None,
    ) -> None:
        now = utc_now_iso()
        metrics_json = json.dumps(metrics, separators=(",", ":")) if metrics else None
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO job_events (job_id, stage, level, message, metrics_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (job_id, stage[:64], level, message[:1000], metrics_json, now),
            )
            self._conn.commit()

    def get_job_detail(self, job_id: str, since_event_id: int = 0) -> dict[str, Any] | None:
        with self._lock:
            job = self._conn.execute(
                "SELECT * FROM jobs WHERE id = ? LIMIT 1", (job_id,)
            ).fetchone()
            if not job:
                return None
            files = self._conn.execute(
                "SELECT * FROM job_files WHERE job_id = ? ORDER BY relative_path ASC LIMIT ?",
                (job_id, MAX_FILES_PER_JOB),
            ).fetchall()
            fp_row = self._conn.execute(
                "SELECT fingerprint_json FROM job_fingerprints WHERE job_id = ? LIMIT 1",
                (job_id,),
            ).fetchone()
            recipe_row = self._conn.execute(
                "SELECT * FROM job_recipes WHERE job_id = ? LIMIT 1", (job_id,)
            ).fetchone()
            audit_row = self._conn.execute(
                "SELECT audit_json FROM job_audits WHERE job_id = ? LIMIT 1", (job_id,)
            ).fetchone()
            event_rows = self._conn.execute(
                """
                SELECT * FROM job_events
                WHERE job_id = ? AND id > ?
                ORDER BY id ASC LIMIT ?
                """,
                (job_id, max(0, int(since_event_id)), MAX_EVENTS_PAGE_SIZE),
            ).fetchall()

        events = [map_event_row(r) for r in event_rows]
        last_event_id = events[-1]["id"] if events else max(0, int(since_event_id))

        recipe_obj = None
        if recipe_row is not None:
            recipe_obj = {
                "recipe": json.loads(recipe_row["recipe_json"]),
                "recipeSha256": recipe_row["recipe_sha256"],
                "source": recipe_row["source"],
                "approved": bool(recipe_row["approved"]),
                "approvedAt": recipe_row["approved_at"],
                "llmModel": recipe_row["llm_model"],
                "promptTokens": int(recipe_row["prompt_tokens"]),
                "completionTokens": int(recipe_row["completion_tokens"]),
            }

        return {
            "job": map_job_row(job),
            "files": [map_file_row(f) for f in files],
            "fingerprint": json.loads(fp_row["fingerprint_json"]) if fp_row else None,
            "recipe": recipe_obj,
            "audit": json.loads(audit_row["audit_json"]) if audit_row else None,
            "events": events,
            "lastEventId": last_event_id,
        }
