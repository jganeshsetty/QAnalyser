"""Unified local/R2 storage backend and out-of-core DuckDB connection bootstrap."""

from __future__ import annotations

import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from urllib.parse import urlparse

import duckdb

from qengine.config import EngineSettings
from qengine.models import SupportedFileFormat


class StorageSecurityError(ValueError):
    """Raised when an object key attempts path traversal or uses unsafe characters."""


def sanitize_object_key(raw_key: str) -> str:
    """Validate and normalize a logical storage key against traversal attacks."""
    if not raw_key or "\x00" in raw_key:
        raise StorageSecurityError("Empty or null-byte storage key")
    normalized = raw_key.replace("\\", "/").strip()
    if normalized.startswith("/"):
        raise StorageSecurityError(f"Absolute storage keys are forbidden: {raw_key!r}")
    parts = [p for p in normalized.split("/") if p]
    if not parts:
        raise StorageSecurityError(f"Empty storage key: {raw_key!r}")
    for part in parts:
        if part in (".", "..") or ":" in part:
            raise StorageSecurityError(f"Path traversal forbidden in key: {raw_key!r}")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in part):
            raise StorageSecurityError(f"Control characters forbidden in key: {raw_key!r}")
    return "/".join(parts)


def quote_sql_literal(value: str) -> str:
    """Escape a trusted internal string literal for DuckDB DDL/COPY/table-function syntax."""
    return "'" + value.replace("'", "''") + "'"


def quote_ident_readonly(name: str) -> str:
    """Quote a column identifier for read-only Pass 1 observation of arbitrary dirty files."""
    if "\x00" in name:
        raise ValueError("Null byte in column name")
    return '"' + name.replace('"', '""') + '"'


class StorageBackend(Protocol):
    mode: str

    def duckdb_uri_for_key(self, object_key: str) -> str: ...
    def put_file(self, local_path: Path, object_key: str, content_type: str) -> None: ...
    def put_bytes(self, data: bytes, object_key: str, content_type: str) -> None: ...
    def configure_duckdb(self, conn: duckdb.DuckDBPyConnection) -> None: ...


@dataclass
class LocalStorageBackend:
    """Local filesystem storage backend with strict root containment."""

    root_dir: Path
    mode: str = "local"

    def __post_init__(self) -> None:
        self.root_dir = self.root_dir.resolve()
        self.root_dir.mkdir(parents=True, exist_ok=True)

    def resolve_path(self, object_key: str) -> Path:
        clean_key = sanitize_object_key(object_key)
        candidate = (self.root_dir / clean_key).resolve()
        if not candidate.is_relative_to(self.root_dir):
            raise StorageSecurityError(f"Resolved path escapes storage root: {object_key!r}")
        return candidate

    def duckdb_uri_for_key(self, object_key: str) -> str:
        return self.resolve_path(object_key).as_posix()

    def put_file(self, local_path: Path, object_key: str, content_type: str) -> None:
        del content_type
        dest = self.resolve_path(object_key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if local_path.resolve() != dest:
            shutil.copy2(local_path, dest)

    def put_bytes(self, data: bytes, object_key: str, content_type: str) -> None:
        del content_type
        dest = self.resolve_path(object_key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)

    def configure_duckdb(self, conn: duckdb.DuckDBPyConnection) -> None:
        del conn


class R2StorageBackend:
    """Cloudflare R2 S3-compatible storage backend (Standard class only)."""

    def __init__(self, settings: EngineSettings) -> None:
        import boto3

        settings.require_r2_credentials()
        self.mode = "r2"
        self.bucket = settings.r2_bucket_name
        self.endpoint_url = settings.r2_endpoint_url
        self._access_key_id = settings.r2_access_key_id
        self._secret_access_key = settings.r2_secret_access_key
        self._client = boto3.client(
            "s3",
            endpoint_url=self.endpoint_url,
            aws_access_key_id=self._access_key_id,
            aws_secret_access_key=self._secret_access_key,
            region_name="auto",
        )

    def duckdb_uri_for_key(self, object_key: str) -> str:
        clean_key = sanitize_object_key(object_key)
        return f"s3://{self.bucket}/{clean_key}"

    def put_file(self, local_path: Path, object_key: str, content_type: str) -> None:
        clean_key = sanitize_object_key(object_key)
        self._client.upload_file(
            Filename=str(local_path),
            Bucket=self.bucket,
            Key=clean_key,
            ExtraArgs={"ContentType": content_type},
        )

    def put_bytes(self, data: bytes, object_key: str, content_type: str) -> None:
        clean_key = sanitize_object_key(object_key)
        self._client.put_object(
            Bucket=self.bucket,
            Key=clean_key,
            Body=data,
            ContentType=content_type,
        )

    def configure_duckdb(self, conn: duckdb.DuckDBPyConnection) -> None:
        try:
            conn.execute("LOAD httpfs")
        except duckdb.Error:
            conn.execute("INSTALL httpfs")
            conn.execute("LOAD httpfs")

        parsed = urlparse(self.endpoint_url)
        endpoint_host = parsed.netloc or parsed.path.strip("/")
        use_ssl = parsed.scheme.lower() != "http"
        ssl_sql = "true" if use_ssl else "false"

        conn.execute(
            "CREATE OR REPLACE SECRET r2_secret ("
            "TYPE S3, "
            f"KEY_ID {quote_sql_literal(self._access_key_id)}, "
            f"SECRET {quote_sql_literal(self._secret_access_key)}, "
            f"ENDPOINT {quote_sql_literal(endpoint_host)}, "
            "REGION 'auto', "
            "URL_STYLE 'path', "
            f"USE_SSL {ssl_sql}"
            ")"
        )


def build_storage_backend(settings: EngineSettings) -> StorageBackend:
    """Instantiate the configured storage backend."""
    if settings.storage_mode == "r2":
        return R2StorageBackend(settings)
    return LocalStorageBackend(Path(settings.local_storage_dir))


def build_reader_sql(uri: str, file_format: SupportedFileFormat, *, all_varchar: bool = True) -> str:
    """Return a DuckDB table function SQL expression for reading one source file."""
    lit = quote_sql_literal(uri)
    if file_format == "csv":
        if all_varchar:
            return (
                f"read_csv({lit}, header=true, all_varchar=true, "
                "null_padding=true, ignore_errors=false, auto_detect=true)"
            )
        return (
            f"read_csv_auto({lit}, header=true, null_padding=true, ignore_errors=false)"
        )
    if file_format == "tsv":
        if all_varchar:
            return (
                f"read_csv({lit}, delim='\\t', header=true, all_varchar=true, "
                "null_padding=true, ignore_errors=false, auto_detect=true)"
            )
        return (
            f"read_csv_auto({lit}, delim='\\t', header=true, null_padding=true, ignore_errors=false)"
        )
    if file_format == "parquet":
        return f"read_parquet({lit})"
    if file_format == "jsonl":
        return f"read_json_auto({lit}, format='newline_delimited', union_by_name=true)"
    if file_format == "json":
        return f"read_json_auto({lit}, union_by_name=true)"
    raise ValueError(f"Unsupported file format: {file_format!r}")


def get_spill_disk_status(temp_dir: str | Path) -> dict[str, str | int | float]:
    """Return available and total disk space for DuckDB's spill directory."""
    target = Path(temp_dir)
    probe = target
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        usage = shutil.disk_usage(probe)
        return {
            "path": str(target),
            "totalBytes": int(usage.total),
            "usedBytes": int(usage.used),
            "freeBytes": int(usage.free),
            "freeGb": round(usage.free / (1024**3), 2),
        }
    except OSError:
        return {
            "path": str(target),
            "totalBytes": 0,
            "usedBytes": 0,
            "freeBytes": 0,
            "freeGb": 0.0,
        }


class DuckDBSession:
    """Managed out-of-core DuckDB session with per-job spill directory tracking."""

    def __init__(self, settings: EngineSettings, storage: StorageBackend, job_id: str) -> None:
        self.settings = settings
        self.storage = storage
        base_temp = Path(settings.duckdb_temp_dir)
        base_temp.mkdir(parents=True, exist_ok=True)
        safe_job = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in job_id)[:48]
        self.temp_dir = Path(tempfile.mkdtemp(prefix=f"qjob_{safe_job}_", dir=str(base_temp)))
        self.conn = duckdb.connect(database=":memory:")
        self._spill_detected = False

        # Configure bounded out-of-core execution for Oracle ARM64 (12 GB RAM, 120 GB SSD spill).
        self.conn.execute(f"SET memory_limit = {quote_sql_literal(settings.duckdb_memory_limit)}")
        self.conn.execute(f"SET temp_directory = {quote_sql_literal(self.temp_dir.as_posix())}")
        self.conn.execute(
            f"SET max_temp_directory_size = {quote_sql_literal(settings.duckdb_max_temp_dir_size)}"
        )
        self.conn.execute(f"SET threads = {int(settings.duckdb_threads)}")
        self.conn.execute("SET preserve_insertion_order = false")
        storage.configure_duckdb(self.conn)

    def check_spill(self) -> bool:
        """Check whether DuckDB created temporary spill files during execution."""
        if self._spill_detected:
            return True
        try:
            if any(os.scandir(self.temp_dir)):
                self._spill_detected = True
        except OSError:
            pass
        return self._spill_detected

    def close(self) -> None:
        self.check_spill()
        try:
            self.conn.close()
        finally:
            shutil.rmtree(self.temp_dir, ignore_errors=True)

    def __enter__(self) -> DuckDBSession:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        del exc_type, exc, tb
        self.close()
