"""Environment-driven runtime configuration for the QAnalysis engine (Oracle Cloud ARM64 defaults)."""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from typing import Literal

StorageMode = Literal["r2", "local"]


def _parse_storage_mode(raw: str) -> StorageMode:
    normalized = raw.strip().lower()
    if normalized in ("local", "local_dev"):
        return "local"
    if normalized == "r2":
        return "r2"
    raise ValueError(f"Unsupported STORAGE_MODE: {raw!r} (expected 'r2' or 'local')")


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
    """Use /tmp/spill on Linux/Oracle containers, system temp dir elsewhere (e.g., Windows dev)."""
    env_tmp = os.getenv("TMPDIR", "").strip()
    if env_tmp:
        return env_tmp if env_tmp.rstrip("/\\").endswith("spill") else os.path.join(env_tmp, "spill")
    if os.name == "posix":
        return "/tmp/spill"
    return os.path.join(tempfile.gettempdir(), "qanalysis-spill")


@dataclass(frozen=True)
class EngineSettings:
    """Immutable engine settings loaded from environment variables."""

    r2_endpoint_url: str = ""
    r2_access_key_id: str = ""
    r2_secret_access_key: str = ""
    r2_bucket_name: str = ""
    storage_mode: StorageMode = "local"
    local_storage_dir: str = ".qanalysis-local"
    # Oracle Always Free Ampere A1 defaults (2 OCPUs, 12 GB RAM, 120 GB SSD spill volume).
    duckdb_memory_limit: str = "8GB"
    duckdb_temp_dir: str = os.path.join(tempfile.gettempdir(), "qanalysis-spill") if os.name != "posix" else "/tmp/spill"
    duckdb_max_temp_dir_size: str = "110GB"
    duckdb_threads: int = 2
    duckdb_row_group_size: int = 100_000
    max_concurrent_jobs: int = 1
    worker_shared_secret: str = ""
    pii_hash_salt_secret: str = ""
    edge_callback_base_url: str = ""
    engine_version: str = "0.2.0"
    max_object_expiry_hours: int = 12
    fingerprint_max_bytes: int = 24_000
    callback_timeout_seconds: float = 15.0

    @classmethod
    def from_env(cls) -> EngineSettings:
        """Load and validate engine settings from process environment variables."""
        storage_mode = _parse_storage_mode(os.getenv("STORAGE_MODE", "local"))
        temp_default = _default_temp_dir()
        return cls(
            r2_endpoint_url=os.getenv("R2_ENDPOINT_URL", "").strip().rstrip("/"),
            r2_access_key_id=os.getenv("R2_ACCESS_KEY_ID", "").strip(),
            r2_secret_access_key=os.getenv("R2_SECRET_ACCESS_KEY", "").strip(),
            r2_bucket_name=os.getenv("R2_BUCKET_NAME", "").strip(),
            storage_mode=storage_mode,
            local_storage_dir=os.getenv("LOCAL_STORAGE_DIR", ".qanalysis-local").strip(),
            duckdb_memory_limit=os.getenv("DUCKDB_MEMORY_LIMIT", "8GB").strip() or "8GB",
            duckdb_temp_dir=os.getenv("DUCKDB_TEMP_DIR", temp_default).strip() or temp_default,
            duckdb_max_temp_dir_size=os.getenv("DUCKDB_MAX_TEMP_DIR_SIZE", "110GB").strip() or "110GB",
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
            worker_shared_secret=os.getenv("WORKER_SHARED_SECRET", ""),
            pii_hash_salt_secret=os.getenv("PII_HASH_SALT_SECRET", ""),
            edge_callback_base_url=os.getenv("EDGE_CALLBACK_BASE_URL", "").strip().rstrip("/"),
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
            callback_timeout_seconds=float(
                os.getenv("CALLBACK_TIMEOUT_SECONDS", "15.0").strip() or "15.0"
            ),
        )

    def require_r2_credentials(self) -> None:
        missing = []
        if not self.r2_endpoint_url:
            missing.append("R2_ENDPOINT_URL")
        if not self.r2_access_key_id:
            missing.append("R2_ACCESS_KEY_ID")
        if not self.r2_secret_access_key:
            missing.append("R2_SECRET_ACCESS_KEY")
        if not self.r2_bucket_name:
            missing.append("R2_BUCKET_NAME")
        if missing:
            raise ValueError(
                f"STORAGE_MODE='r2' requires environment variables: {', '.join(missing)}"
            )
