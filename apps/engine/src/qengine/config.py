"""Environment-driven runtime configuration for the QAnalysis AWS engine."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

StorageMode = Literal["s3", "local"]

_OS_RESERVE_BYTES = 320 * 1024 * 1024
_MIN_DUCKDB_BYTES = 256 * 1024 * 1024
_MIN_TEMP_BYTES = 512 * 1024 * 1024
_SINGLE_THREAD_THRESHOLD_BYTES = 2 * 1024 * 1024 * 1024
_CGROUP_V1_SENTINEL = 1 << 50


def parse_memory_limit_bytes(raw: str) -> int:
    """Parse DuckDB memory_limit strings like '448MB', '11GB', '42GiB' into bytes."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(b|kb|kib|mb|mib|gb|gib|tb|tib)?\s*", raw, re.IGNORECASE)
    if not m:
        return 512 * 1024 * 1024
    num = float(m.group(1))
    unit = (m.group(2) or "b").lower()
    mult = {
        "b": 1,
        "kb": 1000,
        "kib": 1024,
        "mb": 1000**2,
        "mib": 1024**2,
        "gb": 1000**3,
        "gib": 1024**3,
        "tb": 1000**4,
        "tib": 1024**4,
    }[unit]
    return max(1, int(num * mult))


def _read_host_ram_bytes() -> int | None:
    try:
        meminfo = Path("/proc/meminfo")
        if meminfo.is_file():
            for line in meminfo.read_text(encoding="ascii", errors="ignore").splitlines():
                if line.startswith("MemTotal:"):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        return int(parts[1]) * 1024
    except OSError:
        pass
    try:
        if hasattr(os, "sysconf") and "SC_PAGE_SIZE" in os.sysconf_names and "SC_PHYS_PAGES" in os.sysconf_names:
            return int(os.sysconf("SC_PAGE_SIZE")) * int(os.sysconf("SC_PHYS_PAGES"))
    except (OSError, ValueError):
        pass
    return None


def _detect_effective_ram_bytes(ram_override_bytes: int | None = None) -> int:
    """Detect container/host RAM safely, handling cgroups v2 'max' and v1 huge sentinels."""
    if ram_override_bytes is not None and ram_override_bytes > 0:
        return int(ram_override_bytes)
    host_ram = _read_host_ram_bytes()

    # cgroups v2
    cg2 = Path("/sys/fs/cgroup/memory.max")
    if cg2.is_file():
        try:
            raw = cg2.read_text(encoding="ascii", errors="ignore").strip().lower()
            if raw and raw != "max" and raw.isdigit():
                val = int(raw)
                if val > 0 and val < _CGROUP_V1_SENTINEL and (host_ram is None or val <= host_ram):
                    return val
        except OSError:
            pass

    # cgroups v1
    cg1 = Path("/sys/fs/cgroup/memory/memory.limit_in_bytes")
    if cg1.is_file():
        try:
            raw = cg1.read_text(encoding="ascii", errors="ignore").strip()
            if raw.isdigit():
                val = int(raw)
                if val > 0 and val < _CGROUP_V1_SENTINEL and (host_ram is None or val <= host_ram):
                    return val
        except OSError:
            pass

    if host_ram is not None and host_ram > 0:
        return host_ram
    return 1024 * 1024 * 1024  # Safe 1 GiB fallback


def _detect_free_disk_bytes(temp_dir: str | Path, disk_free_override_bytes: int | None = None) -> int:
    if disk_free_override_bytes is not None and disk_free_override_bytes > 0:
        return int(disk_free_override_bytes)
    probe = Path(temp_dir)
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        return int(shutil.disk_usage(probe).free)
    except OSError:
        return 12 * 1024 * 1024 * 1024


def format_mib_or_gib(num_bytes: int) -> str:
    if num_bytes >= 2 * 1024 * 1024 * 1024 and num_bytes % (1024 * 1024 * 1024) == 0:
        return f"{num_bytes // (1024 * 1024 * 1024)}GB"
    if num_bytes >= 1024 * 1024 * 1024:
        return f"{max(1, num_bytes // (1024 * 1024 * 1024))}GB"
    return f"{max(256, num_bytes // (1024 * 1024))}MB"


@dataclass(frozen=True)
class AutoTunedDuckDB:
    ram_bytes: int
    memory_limit_bytes: int
    memory_limit: str
    max_temp_dir_size: str
    threads: int
    row_group_size: int
    row_group_size_bytes: str
    single_thread_copy: bool
    s3_upload_concurrency: int
    s3_multipart_chunk_bytes: int


def auto_tune_duckdb_settings(
    temp_dir: str | Path,
    *,
    ram_override_bytes: int | None = None,
    disk_free_override_bytes: int | None = None,
    cpu_count_override: int | None = None,
) -> AutoTunedDuckDB:
    """Compute crash-proof DuckDB limits using a fixed 320 MiB OS/Python reserve."""
    ram_bytes = _detect_effective_ram_bytes(ram_override_bytes)
    free_disk = _detect_free_disk_bytes(temp_dir, disk_free_override_bytes)

    duckdb_bytes = max(
        _MIN_DUCKDB_BYTES,
        min(int(ram_bytes * 0.75), ram_bytes - _OS_RESERVE_BYTES),
    )
    max_temp_bytes = max(_MIN_TEMP_BYTES, int(free_disk * 0.80))

    cpus = cpu_count_override if (cpu_count_override and cpu_count_override > 0) else (os.cpu_count() or 2)
    single_thread = duckdb_bytes < _SINGLE_THREAD_THRESHOLD_BYTES
    if duckdb_bytes >= 16 * 1024 * 1024 * 1024:
        threads = min(8, max(2, cpus))
        rg_size = 100_000
        rg_bytes = "128MB"
        s3_conc = 8
        s3_chunk = 128 * 1024 * 1024
    elif duckdb_bytes >= 4 * 1024 * 1024 * 1024:
        threads = min(8, max(2, cpus))
        rg_size = 100_000
        rg_bytes = "64MB"
        s3_conc = 8
        s3_chunk = 64 * 1024 * 1024
    else:
        threads = min(2, max(1, cpus))
        rg_size = 50_000
        rg_bytes = "16MB"
        s3_conc = 4
        s3_chunk = 64 * 1024 * 1024

    return AutoTunedDuckDB(
        ram_bytes=ram_bytes,
        memory_limit_bytes=duckdb_bytes,
        memory_limit=format_mib_or_gib(duckdb_bytes),
        max_temp_dir_size=format_mib_or_gib(max_temp_bytes),
        threads=threads,
        row_group_size=rg_size,
        row_group_size_bytes=rg_bytes,
        single_thread_copy=single_thread,
        s3_upload_concurrency=s3_conc,
        s3_multipart_chunk_bytes=s3_chunk,
    )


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


def _load_pem_from_env(pem_var: str, path_var: str) -> str:
    raw_pem = os.getenv(pem_var, "").strip()
    if raw_pem:
        return raw_pem.replace("\\n", "\n")
    pem_path = os.getenv(path_var, "").strip()
    if pem_path:
        p = Path(pem_path)
        if p.is_file():
            return p.read_text(encoding="utf-8").strip()
    return ""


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
    # AWS EC2 t4g.micro ARM64 defaults; auto_tune_duckdb_settings() scales up on larger workers.
    duckdb_memory_limit: str = "448MB"
    duckdb_temp_dir: str = _default_temp_dir()
    duckdb_max_temp_dir_size: str = "10GB"
    duckdb_threads: int = 2
    duckdb_row_group_size: int = 50_000
    duckdb_row_group_size_bytes: str = "16MB"
    single_thread_copy: bool = True
    max_concurrent_jobs: int = 1
    pii_hash_salt_secret: str = ""
    engine_version: str = "0.2.0"
    max_object_expiry_hours: int = 12
    fingerprint_max_bytes: int = 24_000
    llm_provider: str = "none"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.1-flash-lite"
    # Phase 3 opt-in AWS Batch Spot (r7gd.2xlarge ARM64) & CloudFront signed downloads.
    # All empty/disabled by default so t4g.micro runs locally until explicitly configured.
    batch_job_queue: str = ""
    batch_job_definition: str = ""
    batch_dispatch_threshold_bytes: int = 1024 * 1024 * 1024
    worker_callback_base_url: str = ""
    worker_callback_secret: str = ""
    cloudfront_domain: str = ""
    cloudfront_key_pair_id: str = ""
    cloudfront_private_key_pem: str = ""

    @property
    def batch_enabled(self) -> bool:
        return bool(self.batch_job_queue and self.batch_job_definition and self.worker_callback_secret)

    @property
    def cloudfront_enabled(self) -> bool:
        return bool(self.cloudfront_domain and self.cloudfront_key_pair_id and self.cloudfront_private_key_pem)

    @classmethod
    def from_env(cls) -> EngineSettings:
        """Load and validate engine settings from process environment variables with auto-tuning."""
        storage_mode = _parse_storage_mode(os.getenv("STORAGE_MODE", "local"))
        temp_default = _default_temp_dir()
        db_default = _default_sqlite_path()
        temp_dir = os.getenv("DUCKDB_TEMP_DIR", temp_default).strip() or temp_default
        tuned = auto_tune_duckdb_settings(temp_dir)

        env_mem = os.getenv("DUCKDB_MEMORY_LIMIT", "").strip()
        mem_limit = env_mem or tuned.memory_limit
        mem_bytes = parse_memory_limit_bytes(mem_limit)
        env_threads = os.getenv("DUCKDB_THREADS", "").strip()
        threads = _parse_positive_int(env_threads, tuned.threads, "DUCKDB_THREADS") if env_threads else tuned.threads
        env_max_tmp = os.getenv("DUCKDB_MAX_TEMP_DIR_SIZE", "").strip()
        max_tmp = env_max_tmp or tuned.max_temp_dir_size
        env_rg = os.getenv("DUCKDB_ROW_GROUP_SIZE", "").strip()
        rg_size = (
            _parse_positive_int(env_rg, tuned.row_group_size, "DUCKDB_ROW_GROUP_SIZE")
            if env_rg
            else tuned.row_group_size
        )
        rg_bytes = (
            os.getenv("DUCKDB_ROW_GROUP_SIZE_BYTES", "").strip()
            or ("16MB" if mem_bytes < _SINGLE_THREAD_THRESHOLD_BYTES else ("128MB" if mem_bytes >= 16 * 1024 * 1024 * 1024 else "64MB"))
        )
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
            duckdb_memory_limit=mem_limit,
            duckdb_temp_dir=temp_dir,
            duckdb_max_temp_dir_size=max_tmp,
            duckdb_threads=threads,
            duckdb_row_group_size=rg_size,
            duckdb_row_group_size_bytes=rg_bytes,
            single_thread_copy=mem_bytes < _SINGLE_THREAD_THRESHOLD_BYTES,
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
            llm_provider=os.getenv("LLM_PROVIDER", "none").strip().lower() or "none",
            gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
            gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.1-flash-lite").strip() or "gemini-3.1-flash-lite",
            batch_job_queue=os.getenv("BATCH_JOB_QUEUE", "").strip(),
            batch_job_definition=os.getenv("BATCH_JOB_DEFINITION", "").strip(),
            batch_dispatch_threshold_bytes=_parse_positive_int(
                os.getenv("BATCH_DISPATCH_THRESHOLD_BYTES", str(1024 * 1024 * 1024)),
                1024 * 1024 * 1024,
                "BATCH_DISPATCH_THRESHOLD_BYTES",
            ),
            worker_callback_base_url=os.getenv("WORKER_CALLBACK_BASE_URL", "").strip().rstrip("/"),
            worker_callback_secret=os.getenv("WORKER_CALLBACK_SECRET", "").strip(),
            cloudfront_domain=(
                os.getenv("CLOUDFRONT_DOMAIN", "")
                .strip()
                .removeprefix("https://")
                .removeprefix("http://")
                .rstrip("/")
            ),
            cloudfront_key_pair_id=os.getenv("CLOUDFRONT_KEY_PAIR_ID", "").strip(),
            cloudfront_private_key_pem=_load_pem_from_env(
                "CLOUDFRONT_PRIVATE_KEY_PEM", "CLOUDFRONT_PRIVATE_KEY_PATH"
            ),
        )

    def require_s3_config(self) -> None:
        if not self.s3_bucket_name:
            raise ValueError("STORAGE_MODE='s3' requires S3_BUCKET_NAME")
        if not self.aws_region:
            raise ValueError("STORAGE_MODE='s3' requires AWS_REGION")
