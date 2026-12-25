"""Environment-driven runtime configuration for the QAnalysis AWS engine."""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from typing import Literal

StorageMode = Literal["s3", "local"]


def _parse_storage_mode(raw: str) -> StorageMode:
    normalized = raw.strip().lower()
    if normalized in ("local", "local_dev"):
        return "local"
    if normalized == "s3":
        return "s3"
    raise ValueError(f"Unsupported STORAGE_MODE: {raw!r} (expected 's3' or 'local')")


def _parse_positive_int(raw: str, default: int, name: str) -> int:
    value_str = raw.strip()
    if not value_str:
        return default
    try:
        value = int(value_str)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc
    if value <= 0:
        raise ValueError(f"{name} must be positive, got {value}")
    return value


def _default_temp_dir() -> str:
    """Use /tmp/spill inside Linux containers, system temp dir elsewhere (e.g., Windows dev)."""
    env_tmp = os.getenv("TMPDIR", "").strip()
    if env_tmp:
        return env_tmp if env_tmp.rstrip("/\\").endswith("spill") else os.path.join(env_tmp, "spill")
    if os.name == "posix":
        return "/tmp/spill"
    return os.path.join(tempfile.gettempdir(), "qanalysis-spill")


def _default_sqlite_path() -> str:
    if os.name == "posix" and os.path.isdir("/var/lib/qanalysis-data") and os.access("/var/lib/qanalysis-data", os.W_OK):
        return "/var/lib/qanalysis-data/qanalysis.db"
    return os.path.join(".qanalysis-local", "qanalysis.db")


@dataclass(frozen=True)
class EngineSettings:
    """Immutable engine settings loaded from environment variables."""

    environment: str = "development"
    allowed_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    aws_region: str = "us-east-1"
    s3_bucket_name: str = ""
    s3_endpoint_url: str = ""
    sqlite_db_path: str = _default_sqlite_path()
    storage_mode: StorageMode = "local"
    local_storage_dir: str = ".qanalysis-local"
    # AWS EC2 t4g.micro ARM64 defaults (2 vCPU, 1 GiB RAM + 2 GB swap, 20 GB gp3 EBS).
    duckdb_memory_limit: str = "512MB"
    duckdb_temp_dir: str = _default_temp_dir()
    duckdb_max_temp_dir_size: str = "12GB"
    duckdb_threads: int = 2
    duckdb_row_group_size: int = 100_000
    max_concurrent_jobs: int = 1
    pii_hash_salt_secret: str = ""
    engine_version: str = "0.2.0"
    max_object_expiry_hours: int = 12
    fingerprint_max_bytes: int = 24_000

    @classmethod
    def from_env(cls) -> EngineSettings:
        """Load and validate engine settings from process environment variables."""
        storage_mode = _parse_storage_mode(os.getenv("STORAGE_MODE", "local"))
        temp_default = _default_temp_dir()
        db_default = _default_sqlite_path()
        return cls(
            environment=os.getenv("ENVIRONMENT", "development").strip().lower() or "development",
            allowed_origins=os.getenv(
                "ALLOWED_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
            ).strip(),
            aws_region=(
                os.getenv("AWS_REGION", "").strip()
                or os.getenv("AWS_DEFAULT_REGION", "").strip()
                or "us-east-1"
            ),
            s3_bucket_name=os.getenv("S3_BUCKET_NAME", "").strip(),
            s3_endpoint_url=os.getenv("S3_ENDPOINT_URL", "").strip().rstrip("/"),
            sqlite_db_path=os.getenv("SQLITE_DB_PATH", db_default).strip() or db_default,
            storage_mode=storage_mode,
            local_storage_dir=os.getenv("LOCAL_STORAGE_DIR", ".qanalysis-local").strip(),
            duckdb_memory_limit=os.getenv("DUCKDB_MEMORY_LIMIT", "512MB").strip() or "512MB",
            duckdb_temp_dir=os.getenv("DUCKDB_TEMP_DIR", temp_default).strip() or temp_default,
            duckdb_max_temp_dir_size=os.getenv("DUCKDB_MAX_TEMP_DIR_SIZE", "12GB").strip() or "12GB",
            duckdb_threads=_parse_positive_int(
                os.getenv("DUCKDB_THREADS", "2"), 2, "DUCKDB_THREADS"
            ),
            duckdb_row_group_size=_parse_positive_int(
                os.getenv("DUCKDB_ROW_GROUP_SIZE", "100000"),
                100_000,
                "DUCKDB_ROW_GROUP_SIZE",
            ),
            max_concurrent_jobs=_parse_positive_int(
                os.getenv("MAX_CONCURRENT_JOBS", "1"),
                1,
                "MAX_CONCURRENT_JOBS",
            ),
            pii_hash_salt_secret=os.getenv("PII_HASH_SALT_SECRET", ""),
            engine_version=os.getenv("ENGINE_VERSION", "0.2.0").strip() or "0.2.0",
            max_object_expiry_hours=_parse_positive_int(
                os.getenv("MAX_OBJECT_EXPIRY_HOURS", "12"),
                12,
                "MAX_OBJECT_EXPIRY_HOURS",
            ),
            fingerprint_max_bytes=_parse_positive_int(
                os.getenv("LLM_MAX_FINGERPRINT_BYTES", "24000"),
                24_000,
                "LLM_MAX_FINGERPRINT_BYTES",
            ),
        )

    def require_s3_config(self) -> None:
        if not self.s3_bucket_name:
            raise ValueError("STORAGE_MODE='s3' requires S3_BUCKET_NAME")
        if not self.aws_region:
            raise ValueError("STORAGE_MODE='s3' requires AWS_REGION")
