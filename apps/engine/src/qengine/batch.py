"""AWS Batch Spot (r7gd.2xlarge ARM64) dispatcher and HMAC-SHA256 callback signing."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from typing import Any, Literal, Sequence

from qengine.config import EngineSettings
from qengine.models import InputManifestFile
from qengine.storage import StorageBackend, sanitize_object_key

BatchTaskKind = Literal["profile", "execute"]

CALLBACK_TIMESTAMP_HEADER = "X-QAnalysis-Timestamp"
CALLBACK_SIGNATURE_HEADER = "X-QAnalysis-Signature"
DEFAULT_CALLBACK_MAX_SKEW_SECONDS = 300


def estimate_effective_dataset_bytes(files: Sequence[InputManifestFile | dict[str, Any]]) -> int:
    """Estimate uncompressed workload size (4.5x .gz, 3.5x .zip) for Batch vs local routing."""
    total = 0
    for f in files:
        if isinstance(f, dict):
            fmt = str(f.get("fileFormat") or f.get("file_format") or "csv").lower()
            size = int(f.get("sizeBytes") or f.get("size_bytes") or 0)
        else:
            fmt = str(f.file_format).lower()
            size = int(f.size_bytes)
        if fmt == "gz":
            total += int(size * 4.5)
        elif fmt == "zip":
            total += int(size * 3.5)
        else:
            total += size
    return max(0, total)


def should_dispatch_to_batch(
    cfg: EngineSettings,
    files: Sequence[InputManifestFile | dict[str, Any]],
    *,
    effective_bytes_override: int | None = None,
) -> bool:
    """Route large S3 jobs to ephemeral AWS Batch Spot while keeping small jobs fast on t4g.micro."""
    if not cfg.batch_enabled or cfg.storage_mode != "s3":
        return False
    eff = (
        int(effective_bytes_override)
        if effective_bytes_override is not None
        else estimate_effective_dataset_bytes(files)
    )
    return eff >= cfg.batch_dispatch_threshold_bytes


def sign_worker_callback(secret: str, timestamp: str, body_bytes: bytes) -> str:
    """Compute HMAC-SHA256 signature over '<timestamp>.<body>' for Batch -> API callbacks."""
    if not secret:
        raise ValueError("WORKER_CALLBACK_SECRET must be non-empty to sign callbacks.")
    msg = timestamp.encode("ascii") + b"." + body_bytes
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def verify_worker_callback(
    secret: str,
    timestamp: str,
    signature: str,
    body_bytes: bytes,
    *,
    max_skew_seconds: int = DEFAULT_CALLBACK_MAX_SKEW_SECONDS,
    now_epoch: float | None = None,
) -> bool:
    """Verify replay-protected HMAC-SHA256 callback headers using constant-time comparison."""
    if not secret or not timestamp or not signature:
        return False
    ts_clean = timestamp.strip()
    if not ts_clean.isdigit():
        return False
    ts_int = int(ts_clean)
    now = time.time() if now_epoch is None else now_epoch
    if abs(now - ts_int) > max_skew_seconds:
        return False
    expected = sign_worker_callback(secret, ts_clean, body_bytes)
    return hmac.compare_digest(expected, signature.strip().lower())


def batch_spec_object_key(job_id: str, task_kind: BatchTaskKind) -> str:
    return sanitize_object_key(f"artifacts/{job_id}/batch-spec-{task_kind}.json")


def batch_status_object_key(job_id: str, task_kind: BatchTaskKind) -> str:
    return sanitize_object_key(f"artifacts/{job_id}/batch-status-{task_kind}.json")


def write_batch_job_spec(
    storage: StorageBackend,
    job_id: str,
    task_kind: BatchTaskKind,
    payload: dict[str, Any],
) -> str:
    """Persist Batch job spec in S3 (avoids AWS Batch 8 KiB container-override env limit)."""
    key = batch_spec_object_key(job_id, task_kind)
    data = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    storage.put_bytes(data, key, "application/json")
    return key


def write_batch_status_manifest(
    storage: StorageBackend,
    job_id: str,
    task_kind: BatchTaskKind,
    payload: dict[str, Any],
) -> str:
    """Mirror Batch worker status to S3 so EC2 can recover if an HTTP callback is dropped."""
    key = batch_status_object_key(job_id, task_kind)
    data = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    storage.put_bytes(data, key, "application/json")
    return key


def submit_batch_job(
    cfg: EngineSettings,
    *,
    job_id: str,
    task_kind: BatchTaskKind,
    spec_key: str,
    attempt_timeout_seconds: int = 10_800,
) -> str:
    """Submit an ephemeral ARM64 Spot job to AWS Batch and return the Batch jobId."""
    import boto3

    if not cfg.batch_enabled:
        raise RuntimeError("AWS Batch is not configured on this node.")
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", job_id)[:64]
    batch_name = f"qanalysis-{task_kind}-{safe_id}"[:128]
    env_overrides = [
        {"name": "QANALYSIS_JOB_ID", "value": job_id},
        {"name": "QANALYSIS_TASK_KIND", "value": task_kind},
        {"name": "QANALYSIS_SPEC_KEY", "value": sanitize_object_key(spec_key)},
        {"name": "STORAGE_MODE", "value": "s3"},
        {"name": "AWS_REGION", "value": cfg.aws_region},
        {"name": "S3_BUCKET_NAME", "value": cfg.s3_bucket_name},
        {"name": "PII_HASH_SALT_SECRET", "value": cfg.pii_hash_salt_secret},
        {"name": "WORKER_CALLBACK_BASE_URL", "value": cfg.worker_callback_base_url},
        {"name": "WORKER_CALLBACK_SECRET", "value": cfg.worker_callback_secret},
    ]
    client = boto3.client("batch", region_name=cfg.aws_region)
    resp = client.submit_job(
        jobName=batch_name,
        jobQueue=cfg.batch_job_queue,
        jobDefinition=cfg.batch_job_definition,
        containerOverrides={"environment": env_overrides},
        timeout={"attemptDurationSeconds": max(60, int(attempt_timeout_seconds))},
        tags={"Project": "QAnalyser", "TaskKind": task_kind},
    )
    return str(resp["jobId"])
