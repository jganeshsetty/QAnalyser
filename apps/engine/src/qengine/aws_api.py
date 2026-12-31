"""Unified 100% AWS FastAPI server (API + SQLite WAL + S3 + Concurrency-1 DuckDB Engine)."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Sequence
import hashlib
import hmac
import json
import logging
import math
import secrets
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Literal

import duckdb
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from qengine.aws_db import (
    TERMINAL_STATUSES,
    SqliteJobStore,
    map_file_row,
    map_job_row,
)
from qengine.batch import (
    CALLBACK_SIGNATURE_HEADER,
    CALLBACK_TIMESTAMP_HEADER,
    should_dispatch_to_batch,
    submit_batch_job,
    verify_worker_callback,
    write_batch_job_spec,
)
from qengine.cloudfront import sign_cloudfront_download_url
from qengine.compiler import UnsafeRecipeError, compute_locked_intents
from qengine.config import EngineSettings
from qengine.critic import AdvisorResult, advise_pre_execution_recipe, run_execute_with_critic
from qengine.lineage import canonical_json_bytes, sha256_bytes
from qengine.models import (
    AdvisorSuggestion,
    CleaningRecipe,
    CleaningRule,
    DatasetFingerprint,
    InputManifestFile,
    RecipeSource,
    SafetyGuarantee,
    SupportedFileFormat,
)
from qengine.planner_client import build_deterministic_recipe
from qengine.profiler import run_pass1_profile
from qengine.queue import EngineJobQueue, purge_job_spill_dirs, purge_stale_spill_artifacts
from qengine.storage import (
    DuckDBSession,
    LocalStorageBackend,
    S3StorageBackend,
    StorageSecurityError,
    build_storage_backend,
    detect_inner_tabular_format,
    get_spill_disk_status,
    inspect_zip_local,
    inspect_zip_via_s3_range,
    sanitize_object_key,
)

logger = logging.getLogger("qengine.aws_api")

UPLOAD_URL_TTL_SECONDS = 3600
DOWNLOAD_URL_TTL_SECONDS = 3600
DEFAULT_PART_SIZE_BYTES = 8 * 1024 * 1024
LARGE_PART_SIZE_BYTES = 64 * 1024 * 1024
XLARGE_PART_SIZE_BYTES = 128 * 1024 * 1024
SINGLE_UPLOAD_THRESHOLD_BYTES = 5 * 1024 * 1024
MAX_PARTS = 9500
MAX_BATCH_BYTES = 500 * 1024 * 1024 * 1024
CLEANUP_INTERVAL_SECONDS = 3600


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_z(dt: datetime) -> str:
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _detect_format(file_name: str) -> SupportedFileFormat | None:
    lower = file_name.lower()
    if lower.endswith(".zip"):
        return "zip"
    return detect_inner_tabular_format(lower)


def _sanitize_rel_path(raw_path: str) -> str:
    normalized = raw_path.replace("\\", "/").lstrip("/").strip()
    if not normalized or len(normalized) > 512:
        raise ValueError("Invalid relative path length")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in normalized):
        raise ValueError("Control characters are forbidden in file paths")
    parts = [p for p in normalized.split("/") if p]
    if not parts:
        raise ValueError("Empty file path")
    for seg in parts:
        if seg in (".", "..") or ":" in seg:
            raise ValueError("Path traversal or colons forbidden in relative path")
    return "/".join(parts)


def _compute_part_plan(size_bytes: int) -> tuple[int, int]:
    if size_bytes <= 0:
        return DEFAULT_PART_SIZE_BYTES, 1
    part_size = DEFAULT_PART_SIZE_BYTES
    if size_bytes >= 10 * 1024 * 1024 * 1024:
        part_size = XLARGE_PART_SIZE_BYTES
    elif size_bytes >= 1024 * 1024 * 1024:
        part_size = LARGE_PART_SIZE_BYTES
    while math.ceil(size_bytes / part_size) > MAX_PARTS:
        part_size *= 2
    return part_size, max(1, math.ceil(size_bytes / part_size))


def _sanitize_error(exc: Exception) -> str:
    if isinstance(exc, (UnsafeRecipeError, ValueError, RuntimeError)):
        msg = str(exc)
        if len(msg) <= 240 and "\n" not in msg:
            return msg
    return f"Analytical engine failed during processing ({type(exc).__name__})."


def _parse_allowed_origins(cfg: EngineSettings) -> list[str]:
    is_prod = cfg.environment == "production"
    origins: list[str] = []
    for raw in cfg.allowed_origins.split(","):
        val = raw.strip().rstrip("/")
        if not val:
            continue
        if val == "*":
            if not is_prod:
                origins.extend(["http://localhost:5173", "http://127.0.0.1:5173"])
            continue
        if val.startswith(("https://", "http://")):
            origins.append(val)
    if not is_prod:
        for local in ("http://localhost:5173", "http://127.0.0.1:5173"):
            if local not in origins:
                origins.append(local)
    return list(dict.fromkeys(origins))


def _api_storage_mode(cfg: EngineSettings) -> Literal["s3", "local_dev"]:
    if cfg.storage_mode == "local":
        return "local_dev"
    return "s3"


def _encode_key_b64(key: str) -> str:
    return base64.urlsafe_b64encode(key.encode("utf-8")).decode("ascii").rstrip("=")


def _decode_key_b64(encoded: str) -> str | None:
    if not encoded or len(encoded) > 1024:
        return None
    pad = "=" * ((4 - len(encoded) % 4) % 4)
    try:
        return base64.urlsafe_b64decode(encoded + pad).decode("utf-8")
    except Exception:
        return None


def _is_within_prefix(key: str, prefix: str) -> bool:
    try:
        clean = sanitize_object_key(key)
    except StorageSecurityError:
        return False
    return clean.startswith(prefix)


class _StrictApiModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateJobFileBody(_StrictApiModel):
    relativePath: str = Field(min_length=1, max_length=512)
    sizeBytes: int = Field(ge=0, le=150 * 1024 * 1024 * 1024)
    contentType: str = Field(default="application/octet-stream", min_length=1, max_length=128)
    clientSha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class CreateJobBody(_StrictApiModel):
    datasetName: str = Field(min_length=1, max_length=160)
    mode: Literal["auto_apply", "review_rules"] = "review_rules"
    files: list[CreateJobFileBody] = Field(min_length=1, max_length=200)


class LookupCred(_StrictApiModel):
    jobId: str = Field(min_length=1, max_length=128)
    jobToken: str = Field(min_length=32, max_length=256)


class LookupJobsBody(_StrictApiModel):
    credentials: list[LookupCred] = Field(max_length=50)


class InitUploadBody(_StrictApiModel):
    fileId: str = Field(min_length=1)


class SignPartsBody(_StrictApiModel):
    fileId: str = Field(min_length=1)
    partNumbers: list[int] = Field(min_length=1, max_length=64)


class CompletePartItem(_StrictApiModel):
    partNumber: int = Field(ge=1, le=10_000)
    etag: str = Field(min_length=1, max_length=256)


class CompleteUploadBody(_StrictApiModel):
    fileId: str = Field(min_length=1)
    parts: list[CompletePartItem] = Field(max_length=10_000)
    clientSha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class AbortUploadBody(_StrictApiModel):
    fileId: str = Field(min_length=1)


class ApproveRecipeBody(_StrictApiModel):
    rules: list[CleaningRule] = Field(max_length=200)


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"error": {"code": code, "message": message}})


def _validate_recipe_columns(recipe: CleaningRecipe, fp: DatasetFingerprint) -> list[str]:
    live_cols = {c.name for c in fp.columns}
    errs: list[str] = []
    for rule in recipe.rules:
        if rule.op == "rename_column":
            if rule.column not in live_cols:
                errs.append(f"Rule '{rule.id}' references unknown column '{rule.column}'")
            elif rule.enabled:
                live_cols.discard(rule.column)
                live_cols.add(rule.new_name)
            continue
        if rule.op == "drop_column":
            if rule.column not in live_cols:
                errs.append(f"Rule '{rule.id}' references unknown column '{rule.column}'")
            elif rule.enabled:
                live_cols.discard(rule.column)
            continue
        col = getattr(rule, "column", None)
        if col and col not in live_cols:
            errs.append(f"Rule '{rule.id}' references unknown column '{col}'")
        group_by = getattr(rule, "group_by", None)
        if group_by and group_by not in live_cols:
            errs.append(f"Rule '{rule.id}' references unknown groupBy column '{group_by}'")
        cols = getattr(rule, "columns", None)
        if isinstance(cols, list):
            for c_name in cols:
                if c_name not in live_cols:
                    errs.append(f"Rule '{rule.id}' references unknown column '{c_name}'")
        keys = getattr(rule, "keys", None)
        if isinstance(keys, list):
            for k_name in keys:
                if k_name not in live_cols:
                    errs.append(f"Rule '{rule.id}' references unknown key '{k_name}'")
        order_by = getattr(rule, "order_by", None)
        if order_by and order_by not in live_cols:
            errs.append(f"Rule '{rule.id}' references unknown orderBy column '{order_by}'")
        for attr in ("col_a", "col_b", "col_c", "determinant", "dependent"):
            val = getattr(rule, attr, None)
            if val and val not in live_cols:
                errs.append(f"Rule '{rule.id}' references unknown column '{val}'")
        if rule.enabled and rule.op == "scale_numeric":
            live_cols.add(f"{rule.column}_scaled")
        elif rule.enabled and rule.op == "bin_numeric":
            live_cols.add(f"{rule.column}_bin")
    return errs


def create_aws_app(settings: EngineSettings | None = None) -> FastAPI:
    """Create unified FastAPI server for 100% AWS EC2 deployments."""
    cfg = settings or EngineSettings.from_env()
    if cfg.environment == "production" and cfg.storage_mode == "local":
        raise RuntimeError("STORAGE_MODE=local is forbidden when ENVIRONMENT=production")

    store = SqliteJobStore(cfg.sqlite_db_path)
    storage = build_storage_backend(cfg)
    job_queue = EngineJobQueue(
        max_concurrent_jobs=cfg.max_concurrent_jobs,
        temp_dir=cfg.duckdb_temp_dir,
    )

    def _purge_job_storage(job_row: Any, file_rows: list[Any]) -> tuple[int, int]:
        job_id = str(job_row["id"])
        aborted = 0
        deleted = 0
        if isinstance(storage, S3StorageBackend):
            for f in file_rows:
                if f["upload_mode"] == "multipart" and f["upload_id"] and f["status"] != "completed":
                    try:
                        storage.abort_multipart_upload(f["object_key"], f["upload_id"])
                        aborted += 1
                    except Exception:
                        pass
            for prefix in (job_row["input_prefix"], job_row["output_prefix"], job_row["artifact_prefix"]):
                try:
                    aborted += storage.abort_incomplete_multiparts_for_prefix(prefix)
                except Exception:
                    pass
                try:
                    deleted += storage.delete_prefix(prefix)
                except Exception:
                    pass
        elif isinstance(storage, LocalStorageBackend):
            for prefix in (job_row["input_prefix"], job_row["output_prefix"], job_row["artifact_prefix"]):
                try:
                    target = storage.resolve_path(prefix.rstrip("/"))
                except StorageSecurityError:
                    continue
                if target.exists():
                    for p in target.rglob("*"):
                        if p.is_file():
                            deleted += 1
                    import shutil

                    shutil.rmtree(target, ignore_errors=True)
        else:
            del job_id
        return aborted, deleted

    def _run_expiry_sweep() -> int:
        expired_rows = store.list_expired_jobs(_iso_z(_utc_now()), limit=50)
        count = 0
        for row in expired_rows:
            files = store.list_job_files(row["id"])
            _purge_job_storage(row, files)
            purge_job_spill_dirs(cfg.duckdb_temp_dir, row["id"])
            store.mark_job_expired(row["id"])
            count += 1
        stale_removed = purge_stale_spill_artifacts(
            cfg.duckdb_temp_dir,
            max_age_seconds=max(1, int(cfg.max_object_expiry_hours)) * 3600,
        )
        if stale_removed:
            logger.info("Purged %d stale DuckDB spill artifact(s) from disk.", stale_removed)
        return count

    async def _cleanup_loop() -> None:
        while True:
            try:
                removed = await asyncio.to_thread(_run_expiry_sweep)
                if removed:
                    logger.info("Purged %d expired job(s) from storage and SQLite.", removed)
            except Exception as exc:
                logger.warning("Expiry cleanup sweep failed: %s", type(exc).__name__)
            await asyncio.sleep(CLEANUP_INTERVAL_SECONDS)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        interrupted = await asyncio.to_thread(store.fail_interrupted_active_jobs)
        if interrupted:
            logger.warning("Startup sweep marked %d interrupted active job(s) as failed.", interrupted)
        boot_removed = await asyncio.to_thread(purge_stale_spill_artifacts, cfg.duckdb_temp_dir)
        if boot_removed:
            logger.info("Startup sweep removed %d orphaned DuckDB spill artifact(s).", boot_removed)
        await job_queue.start()
        cleanup_task = asyncio.create_task(_cleanup_loop(), name="qengine-expiry-cleanup")
        try:
            yield
        finally:
            cleanup_task.cancel()
            await asyncio.gather(cleanup_task, return_exceptions=True)
            await job_queue.stop()
            store.close()

    app = FastAPI(
        title="QAnalysis Unified AWS API & Analytical Engine",
        version=cfg.engine_version,
        lifespan=lifespan,
    )
    app.state.settings = cfg
    app.state.store = store
    app.state.storage = storage
    app.state.job_queue = job_queue

    @app.exception_handler(HTTPException)
    async def _http_error_handler(_request: Request, exc: HTTPException) -> JSONResponse:
        if isinstance(exc.detail, dict) and "error" in exc.detail:
            return JSONResponse(status_code=exc.status_code, content=exc.detail)
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": f"http_{exc.status_code}", "message": str(exc.detail)}},
        )

    allowed_origins = _parse_allowed_origins(cfg)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Accept"],
        expose_headers=["ETag", "Content-Length", "Content-Type"],
        max_age=3600,
    )

    def _authorize(request: Request, job_id: str) -> Any:
        auth_header = request.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer "):
            raise _error(401, "UNAUTHORIZED", "Missing Bearer job token")
        token = auth_header[7:].strip()
        if len(token) < 32:
            raise _error(401, "UNAUTHORIZED", "Invalid job token")
        row = store.get_job_row(job_id)
        if not row:
            raise _error(404, "JOB_NOT_FOUND", "Job not found")
        if not hmac.compare_digest(_sha256_hex(token), str(row["token_hash"])):
            raise _error(403, "FORBIDDEN", "Invalid job token for this job")
        return row

    def _manifest_files_from_rows(file_rows: list[Any]) -> list[InputManifestFile]:
        # Exclude child records expanded from ZIPs so we don't ingest the same archive twice.
        return [
            InputManifestFile(
                file_id=r["id"],
                relative_path=r["relative_path"],
                file_name=r["file_name"],
                file_format=r["file_format"],
                object_key=r["object_key"],
                size_bytes=int(r["uploaded_bytes"] or r["size_bytes"]),
                etag=r["etag"],
                client_sha256=r["client_sha256"],
                parent_file_id=(r["parent_file_id"] if "parent_file_id" in r.keys() else None),
            )
            for r in file_rows
            if not (r["parent_file_id"] if "parent_file_id" in r.keys() else None)
        ]

    def _extract_advisor_from_events(
        job_id: str,
    ) -> tuple[
        Literal["applied", "skipped_no_key", "skipped_timeout_fallback", "skipped_error"] | None,
        str | None,
        list[AdvisorSuggestion],
        str | None,
    ]:
        detail = store.get_job_detail(job_id)
        events = detail.get("events", []) if detail else []
        for ev in reversed(events):
            if ev.get("stage") != "advisor":
                continue
            metrics = ev.get("metrics") or {}
            status_raw = metrics.get("advisorStatus")
            status_val = (
                status_raw
                if status_raw in {"applied", "skipped_no_key", "skipped_timeout_fallback", "skipped_error"}
                else None
            )
            note_val = str(metrics.get("advisorNote") or ev.get("message") or "")[:600] or None
            model_val = str(metrics.get("advisorModel") or "") or None
            suggestions: list[AdvisorSuggestion] = []
            raw_json = metrics.get("advisorSuggestionsJson")
            if isinstance(raw_json, str) and raw_json:
                try:
                    parsed = json.loads(raw_json)
                    if isinstance(parsed, list):
                        for item in parsed[:30]:
                            suggestions.append(AdvisorSuggestion.model_validate(item))
                except Exception:
                    suggestions = []
            return status_val, note_val, suggestions, model_val
        return None, None, [], None

    def _run_advisor_and_emit(
        job_id: str,
        fp: DatasetFingerprint,
        baseline_recipe: CleaningRecipe,
        dataset_name: str,
    ) -> tuple[CleaningRecipe, RecipeSource, AdvisorResult]:
        adv_res = advise_pre_execution_recipe(
            cfg,
            fp,
            baseline_recipe,
            dataset_name=dataset_name,
            timeout_sec=6.0,
        )
        if adv_res.status != "skipped_no_key":
            level: Literal["info", "warning", "metric"] = (
                "warning"
                if adv_res.status in ("skipped_timeout_fallback", "skipped_error")
                else ("metric" if adv_res.suggestions else "info")
            )
            msg = adv_res.note or (
                f"AI Advisor refined {len(adv_res.suggestions)} rule(s) before review."
                if adv_res.suggestions
                else "AI Advisor verified baseline recipe."
            )
            suggestions_json = json.dumps(
                [s.model_dump(by_alias=True, mode="json") for s in adv_res.suggestions],
                separators=(",", ":"),
            )
            store.append_event(
                job_id,
                "advisor",
                level,
                msg,
                {
                    "advisorStatus": adv_res.status,
                    "advisorNote": (adv_res.note or msg)[:600],
                    "advisorModel": adv_res.model or "",
                    "advisorSuggestionCount": len(adv_res.suggestions),
                    "advisorSuggestionsJson": suggestions_json[:8000],
                },
            )
        source: RecipeSource = (
            "llm_gemini"
            if (adv_res.status == "applied" and adv_res.suggestions)
            else "deterministic_fallback"
        )
        return adv_res.recipe, source, adv_res

    def _run_execute_pipeline(
        job_id: str,
        recipe: CleaningRecipe,
        fp: DatasetFingerprint,
        source: RecipeSource,
        *,
        locked_intents: Sequence[tuple[str, str | None, str]] | None = None,
        advisor_status: Literal["applied", "skipped_no_key", "skipped_timeout_fallback", "skipped_error"] | None = None,
        advisor_note: str | None = None,
        advisor_suggestions: Sequence[AdvisorSuggestion] | None = None,
        llm_model: str | None = None,
    ) -> None:
        job_row = store.get_job_row(job_id)
        if not job_row:
            return
        file_rows = store.list_job_files(job_id)
        manifest_files = _manifest_files_from_rows(file_rows)

        def on_progress(pct: int, stage: str, msg: str) -> None:
            status = "verifying" if stage == "verifying" else "cleaning"
            store.update_job_progress(job_id, status=status, stage_progress=pct)
            store.append_event(job_id, stage, "warning" if stage == "loop" else "info", msg)
            store.extend_job_expiry(job_id, _iso_z(_utc_now() + timedelta(hours=cfg.max_object_expiry_hours)))

        try:
            res = run_execute_with_critic(
                cfg,
                storage,
                job_id=job_id,
                dataset_name=job_row["dataset_name"],
                files=manifest_files,
                recipe=recipe,
                fingerprint=fp,
                planner_source=source,
                locked_intents=locked_intents,
                advisor_status=advisor_status,
                advisor_note=advisor_note,
                advisor_suggestions=advisor_suggestions,
                llm_model=llm_model,
                output_prefix=job_row["output_prefix"],
                artifact_prefix=job_row["artifact_prefix"],
                progress_cb=on_progress,
            )
            audit_dump = res.audit.model_dump(by_alias=True, mode="json")
            parquet_manifest = json.dumps(audit_dump.get("outputFiles", []), separators=(",", ":"))
            store.save_audit_completed(
                job_id,
                audit_json=json.dumps(audit_dump, separators=(",", ":")),
                input_manifest_sha256=res.audit.lineage.input_manifest_sha256,
                recipe_sha256=res.audit.lineage.recipe_sha256,
                output_sha256=res.audit.lineage.output_sha256,
                report_object_key=res.report_object_key,
                parquet_manifest_json=parquet_manifest,
                quality_score_before=res.audit.metrics.quality_score_before,
                quality_score_after=res.audit.metrics.quality_score_after,
                pii_fields_detected=res.audit.metrics.pii_fields_detected,
                pii_values_masked=res.audit.metrics.pii_values_masked,
                rows_input=res.audit.metrics.rows_input,
                rows_output=res.audit.metrics.rows_output,
                rows_deduplicated=res.audit.metrics.rows_deduplicated,
                output_parquet_bytes=res.audit.metrics.bytes_output_parquet,
            )
            store.append_event(
                job_id,
                "completed",
                "info",
                f"Cleaning complete. Quality {res.audit.metrics.quality_score_before:.1f} -> {res.audit.metrics.quality_score_after:.1f}.",
            )
        except Exception as exc:
            logger.warning("Execution failed for job %s: %s", job_id, type(exc).__name__)
            store.mark_job_failed(job_id, type(exc).__name__[:64], _sanitize_error(exc))
        finally:
            purge_job_spill_dirs(cfg.duckdb_temp_dir, f"{job_id}_exec")

    def _run_profile_and_plan(job_id: str) -> None:
        job_row = store.get_job_row(job_id)
        if not job_row:
            return
        file_rows = store.list_job_files(job_id)
        manifest_files = _manifest_files_from_rows(file_rows)

        def _touch_expiry() -> None:
            store.extend_job_expiry(job_id, _iso_z(_utc_now() + timedelta(hours=cfg.max_object_expiry_hours)))

        def on_progress(pct: int, stage: str, msg: str) -> None:
            store.update_job_progress(job_id, status="profiling", stage_progress=pct)
            store.append_event(job_id, stage, "info", msg)
            _touch_expiry()

        try:
            # Pre-download ZIP Central Directory check (S3 HTTP Range) + exact peak disk guard + child DB records.
            free_bytes = int(get_spill_disk_status(cfg.duckdb_temp_dir).get("freeBytes", 0))
            for mf in manifest_files:
                if mf.file_format != "zip":
                    continue
                if isinstance(storage, S3StorageBackend):
                    zip_info = inspect_zip_via_s3_range(storage, mf.object_key, mf.size_bytes)
                elif isinstance(storage, LocalStorageBackend):
                    zip_info = inspect_zip_local(storage.resolve_path(mf.object_key))
                else:
                    raise ValueError("Unsupported storage backend for ZIP inspection.")
                peak_bytes = (
                    zip_info.archive_bytes
                    + zip_info.max_entry_uncompressed_bytes
                    + zip_info.estimated_parquet_bytes
                )
                if free_bytes > 0 and peak_bytes > free_bytes:
                    raise ValueError(
                        f"ZIP '{mf.relative_path}' requires ~{peak_bytes / (1024 ** 3):.1f} GiB peak scratch disk "
                        f"(zip + largest entry + Parquet), but only {free_bytes / (1024 ** 3):.1f} GiB is free."
                    )
                child_records = [
                    {
                        "id": f"{mf.file_id}:{e_idx}",
                        "relativePath": f"{mf.relative_path}/{entry.relative_path}"[:512],
                        "fileName": Path(entry.relative_path).name[:255],
                        "contentType": "application/octet-stream",
                        "fileFormat": entry.inner_format,
                        "sizeBytes": entry.uncompressed_bytes,
                        "objectKey": mf.object_key,
                        "uploadMode": _api_storage_mode(cfg) if _api_storage_mode(cfg) == "local_dev" else "single",
                    }
                    for e_idx, entry in enumerate(zip_info.entries)
                ]
                store.register_zip_child_files(job_id, mf.file_id, child_records)
                store.append_event(
                    job_id,
                    "profiling",
                    "info",
                    f"Verified ZIP '{mf.relative_path}': {len(zip_info.entries)} tabular file(s), "
                    f"{zip_info.total_uncompressed_bytes / (1024 ** 2):.1f} MiB uncompressed.",
                )

            with DuckDBSession(cfg, storage, job_id=f"{job_id}_prof") as session:
                fp = run_pass1_profile(
                    session.conn,
                    storage,
                    job_id=job_id,
                    files=manifest_files,
                    max_fingerprint_bytes=cfg.fingerprint_max_bytes,
                    temp_dir=session.temp_dir,
                    single_thread=cfg.single_thread_copy,
                    row_group_size=cfg.duckdb_row_group_size,
                    row_group_size_bytes=cfg.duckdb_row_group_size_bytes,
                    progress_cb=on_progress,
                )
            fp_json = json.dumps(fp.model_dump(by_alias=True, mode="json"), separators=(",", ":"))
            store.save_fingerprint(
                job_id,
                fingerprint_json=fp_json,
                byte_size=len(fp_json.encode("utf-8")),
                column_count=fp.unified_column_count,
                drift_count=len(fp.schema_drift),
                pii_column_count=fp.pii_column_count,
                quality_score_before=fp.quality_score_before,
                anomalies_caught=fp.anomalies_count,
                rows_input=fp.unified_row_count,
            )
            planner_msg = (
                f"Pass 1 complete ({fp.unified_row_count:,} rows, {fp.unified_column_count} cols). "
                "Synthesizing baseline recipe & consulting metadata-only AI Advisor (0 raw rows)."
                if cfg.llm_provider.strip().lower() == "gemini"
                else f"Pass 1 complete ({fp.unified_row_count:,} rows, {fp.unified_column_count} cols). Generating deterministic cleaning recipe (0 LLM tokens)."
            )
            store.append_event(job_id, "planning", "info", planner_msg)

            baseline_recipe = build_deterministic_recipe(fp)
            recipe, recipe_source, adv_res = _run_advisor_and_emit(
                job_id, fp, baseline_recipe, job_row["dataset_name"]
            )
            recipe_dump = recipe.model_dump(by_alias=True, mode="json")
            recipe_sha = sha256_bytes(canonical_json_bytes(recipe_dump))
            is_auto = job_row["mode"] == "auto_apply"

            store.save_recipe(
                job_id,
                recipe_json=json.dumps(recipe_dump, separators=(",", ":")),
                recipe_sha256=recipe_sha,
                source=recipe_source,
                approved=is_auto,
                next_status="cleaning" if is_auto else "awaiting_review",
                next_progress=45 if is_auto else 40,
                llm_model=adv_res.model,
            )
            if is_auto:
                store.append_event(
                    job_id,
                    "cleaning",
                    "info",
                    f"Auto-applying {len(recipe.rules)} validated rule(s) ({recipe_sha[:12]}).",
                )
                _run_execute_pipeline(
                    job_id,
                    recipe,
                    fp,
                    recipe_source,
                    advisor_status=adv_res.status,
                    advisor_note=adv_res.note,
                    advisor_suggestions=adv_res.suggestions,
                    llm_model=adv_res.model,
                )
            else:
                store.append_event(
                    job_id,
                    "awaiting_review",
                    "info",
                    f"Ready for review: {len(recipe.rules)} proposed cleaning rule(s) ({recipe_sha[:12]}).",
                )
        except Exception as exc:
            logger.warning("Profiling failed for job %s: %s", job_id, type(exc).__name__)
            store.mark_job_failed(job_id, type(exc).__name__[:64], _sanitize_error(exc))
        finally:
            purge_job_spill_dirs(cfg.duckdb_temp_dir, f"{job_id}_prof")

    def _health_payload() -> dict[str, Any]:
        mode = _api_storage_mode(cfg)
        return {
            "status": "ok",
            "environment": cfg.environment,
            "storageMode": mode,
            "llmProvider": cfg.llm_provider,
            "engineConfigured": True,
            "engineVersion": cfg.engine_version,
            "duckdbVersion": duckdb.__version__,
            "activeJobs": job_queue.active_jobs,
            "queuedJobs": job_queue.queued_jobs,
            "maxConcurrentJobs": job_queue.max_concurrent_jobs,
            "batchEnabled": cfg.batch_enabled,
            "cloudfrontEnabled": cfg.cloudfront_enabled,
            "memoryLimit": cfg.duckdb_memory_limit,
            "threads": cfg.duckdb_threads,
            "singleThreadCopy": cfg.single_thread_copy,
            "rowGroupSizeBytes": cfg.duckdb_row_group_size_bytes,
            "maxTempDirSize": cfg.duckdb_max_temp_dir_size,
            "spillDisk": get_spill_disk_status(cfg.duckdb_temp_dir),
            "freeTierPolicy": {
                "r2StorageClass": "Standard",
                "activeExpiryHours": cfg.max_object_expiry_hours,
                "autoDeleteHours": 24,
                "egressCostUsd": 0,
            },
        }

    @app.get("/health")
    def health_root() -> dict[str, Any]:
        return _health_payload()

    @app.get("/api/health")
    def health_api() -> dict[str, Any]:
        return _health_payload()

    @app.post("/api/jobs", status_code=201)
    def create_job(body: CreateJobBody) -> dict[str, Any]:
        api_mode = _api_storage_mode(cfg)
        job_id = str(uuid.uuid4())
        seen_paths: set[str] = set()
        prepared: list[dict[str, Any]] = []
        total_bytes = 0

        for item in body.files:
            try:
                safe_path = _sanitize_rel_path(item.relativePath)
            except ValueError as exc:
                raise _error(400, "INVALID_FILE_PATH", str(exc)) from exc
            if safe_path in seen_paths:
                raise _error(400, "DUPLICATE_FILE_PATH", f"Duplicate relative path: {safe_path}")
            seen_paths.add(safe_path)
            fmt = _detect_format(safe_path)
            if not fmt:
                raise _error(
                    400,
                    "UNSUPPORTED_FILE_FORMAT",
                    f"Unsupported format for '{safe_path}'. Use csv, tsv, xlsx, parquet, jsonl, json, zip, or .gz.",
                )
            total_bytes += item.sizeBytes
            if total_bytes > MAX_BATCH_BYTES:
                raise _error(400, "BATCH_SIZE_EXCEEDED", "Dataset exceeds maximum allowed job size")
            part_size, total_parts = _compute_part_plan(item.sizeBytes)
            upload_mode = (
                "local_dev"
                if api_mode == "local_dev"
                else ("single" if item.sizeBytes < SINGLE_UPLOAD_THRESHOLD_BYTES else "multipart")
            )
            prepared.append(
                {
                    "id": str(uuid.uuid4()),
                    "relativePath": safe_path,
                    "fileName": safe_path.rsplit("/", 1)[-1][:255],
                    "contentType": item.contentType[:128],
                    "fileFormat": fmt,
                    "sizeBytes": item.sizeBytes,
                    "partSizeBytes": part_size,
                    "totalParts": total_parts,
                    "objectKey": f"raw/{job_id}/{safe_path}",
                    "uploadMode": upload_mode,
                    "clientSha256": item.clientSha256,
                }
            )

        # Pre-flight spill disk admission control:
        # Skip local t4g.micro disk check when job routes to AWS Batch Spot (474 GB local NVMe SSD).
        # Otherwise: 1.5x CSV/TSV/JSON, 2.5x Parquet, 4.5x .gz, 3.5x ZIP estimate.
        routes_to_batch = should_dispatch_to_batch(cfg, prepared)
        free_bytes = int(get_spill_disk_status(cfg.duckdb_temp_dir).get("freeBytes", 0))
        if not routes_to_batch and free_bytes > 0 and total_bytes > 0:
            def _mult(fmt: str) -> float:
                if fmt == "gz":
                    return 4.5
                if fmt == "zip":
                    return 3.5
                if fmt == "parquet":
                    return 2.5
                return 1.5

            required_bytes = sum(int(p["sizeBytes"] * _mult(str(p["fileFormat"]))) for p in prepared)
            if required_bytes > free_bytes:
                raise _error(
                    507,
                    "INSUFFICIENT_SPILL_DISK",
                    f"Job requires ~{required_bytes / (1024 ** 3):.1f} GiB scratch space, "
                    f"but node only has {free_bytes / (1024 ** 3):.1f} GiB free. "
                    "Use a larger compute node or split the dataset.",
                )

        job_token = secrets.token_urlsafe(32)
        now_dt = _utc_now()
        store.create_job_with_files(
            job_id=job_id,
            token_hash=_sha256_hex(job_token),
            dataset_name=body.datasetName.strip(),
            mode=body.mode,
            total_files=len(prepared),
            total_bytes=total_bytes,
            input_prefix=f"raw/{job_id}/",
            output_prefix=f"clean/{job_id}/",
            artifact_prefix=f"artifacts/{job_id}/",
            expires_at=_iso_z(now_dt + timedelta(hours=cfg.max_object_expiry_hours)),
            now=_iso_z(now_dt),
            files=prepared,
        )
        job_row = store.get_job_row(job_id)
        file_rows = store.list_job_files(job_id)
        assert job_row is not None
        return {
            "job": map_job_row(job_row),
            "jobToken": job_token,
            "files": [map_file_row(f) for f in file_rows],
            "storageMode": api_mode,
        }

    @app.post("/api/jobs/lookup")
    def lookup_jobs(body: LookupJobsBody) -> dict[str, Any]:
        jobs: list[dict[str, Any]] = []
        seen: set[str] = set()
        for cred in body.credentials:
            if cred.jobId in seen:
                continue
            seen.add(cred.jobId)
            row = store.get_job_row(cred.jobId)
            if not row:
                continue
            if hmac.compare_digest(_sha256_hex(cred.jobToken), str(row["token_hash"])):
                jobs.append(map_job_row(row))
        return {"jobs": jobs}

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str, request: Request, sinceEventId: int = 0) -> dict[str, Any]:
        _authorize(request, job_id)
        detail = store.get_job_detail(job_id, max(0, sinceEventId))
        if not detail:
            raise _error(404, "JOB_NOT_FOUND", "Job not found")
        return detail

    @app.delete("/api/jobs/{job_id}")
    def cancel_job(job_id: str, request: Request) -> dict[str, Any]:
        job_row = _authorize(request, job_id)
        file_rows = store.list_job_files(job_id)
        aborted, deleted = _purge_job_storage(job_row, file_rows)
        store.mark_job_cancelled(job_id)
        store.append_event(
            job_id,
            "cancelled",
            "info",
            f"Job cancelled and {deleted} stored object(s) deleted.",
            {"abortedUploads": aborted, "deletedObjects": deleted},
        )
        return {
            "jobId": job_id,
            "status": "cancelled",
            "abortedUploads": aborted,
            "deletedObjects": deleted,
        }

    @app.post("/api/jobs/{job_id}/uploads/init")
    def init_upload(job_id: str, body: InitUploadBody, request: Request) -> dict[str, Any]:
        job_row = _authorize(request, job_id)
        if job_row["status"] in TERMINAL_STATUSES:
            raise _error(409, "JOB_NOT_UPLOADABLE", f"Job is in terminal state {job_row['status']}")
        f_row = store.get_job_file(job_id, body.fileId)
        if not f_row:
            raise _error(404, "FILE_NOT_FOUND", "File not found in job manifest")
        if f_row["status"] == "completed":
            raise _error(409, "FILE_ALREADY_COMPLETED", "File already completed")

        api_mode = _api_storage_mode(cfg)
        origin = str(request.base_url).rstrip("/")
        if api_mode == "local_dev":
            store.mark_file_uploading(job_id, f_row["id"], None)
            direct_url = (
                f"{origin}/api/jobs/{job_id}/uploads/local/{f_row['id']}/1"
                if int(f_row["total_parts"]) == 1
                else None
            )
            return {
                "fileId": f_row["id"],
                "objectKey": f_row["object_key"],
                "uploadId": None,
                "uploadMode": "local_dev",
                "partSizeBytes": int(f_row["part_size_bytes"]),
                "totalParts": int(f_row["total_parts"]),
                "directPutUrl": direct_url,
                "expiresInSeconds": UPLOAD_URL_TTL_SECONDS,
            }

        assert isinstance(storage, S3StorageBackend)
        store.extend_job_expiry(job_id, _iso_z(_utc_now() + timedelta(hours=cfg.max_object_expiry_hours)))
        if f_row["upload_mode"] == "single":
            url = storage.presign_single_put(
                f_row["object_key"], f_row["content_type"], UPLOAD_URL_TTL_SECONDS
            )
            store.mark_file_uploading(job_id, f_row["id"], None)
            return {
                "fileId": f_row["id"],
                "objectKey": f_row["object_key"],
                "uploadId": None,
                "uploadMode": "single",
                "partSizeBytes": int(f_row["part_size_bytes"]),
                "totalParts": int(f_row["total_parts"]),
                "directPutUrl": url,
                "expiresInSeconds": UPLOAD_URL_TTL_SECONDS,
            }

        # Reuse active uploadId across browser refreshes so uploaded S3 parts resume seamlessly.
        upload_id = str(f_row["upload_id"]) if f_row["upload_id"] else storage.create_multipart_upload(
            f_row["object_key"], f_row["content_type"]
        )
        if not f_row["upload_id"]:
            store.mark_file_uploading(job_id, f_row["id"], upload_id)
        return {
            "fileId": f_row["id"],
            "objectKey": f_row["object_key"],
            "uploadId": upload_id,
            "uploadMode": "multipart",
            "partSizeBytes": int(f_row["part_size_bytes"]),
            "totalParts": int(f_row["total_parts"]),
            "directPutUrl": None,
            "expiresInSeconds": UPLOAD_URL_TTL_SECONDS,
        }

    @app.get("/api/jobs/{job_id}/uploads/{file_id}/parts")
    async def list_uploaded_parts(job_id: str, file_id: str, request: Request) -> dict[str, Any]:
        _authorize(request, job_id)
        f_row = store.get_job_file(job_id, file_id)
        if not f_row:
            raise _error(404, "FILE_NOT_FOUND", "File not found in job manifest")
        if cfg.storage_mode == "local":
            assert isinstance(storage, LocalStorageBackend)
            parts_dir = storage.resolve_path(f"raw/{job_id}/.parts/{f_row['id']}")
            parts: list[dict[str, Any]] = []
            if parts_dir.is_dir():
                for pf in sorted(parts_dir.iterdir(), key=lambda x: int(x.name) if x.name.isdigit() else 0):
                    if pf.is_file() and pf.name.isdigit():
                        raw_part = pf.read_bytes()
                        parts.append(
                            {
                                "partNumber": int(pf.name),
                                "etag": hashlib.md5(raw_part).hexdigest(),
                                "sizeBytes": len(raw_part),
                            }
                        )
            return {
                "fileId": f_row["id"],
                "uploadId": f_row["upload_id"],
                "partSizeBytes": int(f_row["part_size_bytes"]),
                "parts": parts,
            }
        assert isinstance(storage, S3StorageBackend)
        if f_row["upload_mode"] != "multipart" or not f_row["upload_id"]:
            return {
                "fileId": f_row["id"],
                "uploadId": None,
                "partSizeBytes": int(f_row["part_size_bytes"]),
                "parts": [],
            }
        parts = await asyncio.to_thread(
            storage.list_uploaded_parts, str(f_row["object_key"]), str(f_row["upload_id"])
        )
        return {
            "fileId": f_row["id"],
            "uploadId": f_row["upload_id"],
            "partSizeBytes": int(f_row["part_size_bytes"]),
            "parts": parts,
        }

    @app.post("/api/jobs/{job_id}/uploads/sign-parts")
    def sign_parts(job_id: str, body: SignPartsBody, request: Request) -> dict[str, Any]:
        job_row = _authorize(request, job_id)
        if job_row["status"] in TERMINAL_STATUSES:
            raise _error(409, "JOB_NOT_UPLOADABLE", f"Job is in terminal state {job_row['status']}")
        f_row = store.get_job_file(job_id, body.fileId)
        if not f_row:
            raise _error(404, "FILE_NOT_FOUND", "File not found in job manifest")
        if f_row["status"] == "completed":
            raise _error(409, "FILE_ALREADY_COMPLETED", "File already completed")
        total_parts = int(f_row["total_parts"])
        for pn in body.partNumbers:
            if pn < 1 or pn > total_parts:
                raise _error(400, "INVALID_PART_NUMBER", f"Part {pn} outside 1..{total_parts}")

        api_mode = _api_storage_mode(cfg)
        origin = str(request.base_url).rstrip("/")
        if api_mode == "local_dev":
            return {
                "fileId": f_row["id"],
                "parts": [
                    {
                        "partNumber": pn,
                        "url": f"{origin}/api/jobs/{job_id}/uploads/local/{f_row['id']}/{pn}",
                        "method": "PUT",
                        "expiresInSeconds": UPLOAD_URL_TTL_SECONDS,
                    }
                    for pn in body.partNumbers
                ],
            }

        assert isinstance(storage, S3StorageBackend)
        if f_row["upload_mode"] != "multipart" or not f_row["upload_id"]:
            raise _error(409, "MULTIPART_NOT_INITIALIZED", "Multipart upload not initialized")
        store.extend_job_expiry(job_id, _iso_z(_utc_now() + timedelta(hours=cfg.max_object_expiry_hours)))
        return {
            "fileId": f_row["id"],
            "parts": [
                {
                    "partNumber": pn,
                    "url": storage.presign_part_put(
                        f_row["object_key"], f_row["upload_id"], pn, UPLOAD_URL_TTL_SECONDS
                    ),
                    "method": "PUT",
                    "expiresInSeconds": UPLOAD_URL_TTL_SECONDS,
                }
                for pn in body.partNumbers
            ],
        }

    @app.put("/api/jobs/{job_id}/uploads/local/{file_id}/{part_number}")
    async def upload_local_part(
        job_id: str, file_id: str, part_number: int, request: Request
    ) -> dict[str, Any]:
        if cfg.environment == "production" or cfg.storage_mode != "local":
            raise _error(403, "LOCAL_UPLOAD_FORBIDDEN", "Disabled outside local dev mode")
        _authorize(request, job_id)
        f_row = store.get_job_file(job_id, file_id)
        if not f_row:
            raise _error(404, "FILE_NOT_FOUND", "File not found")
        if part_number < 1 or part_number > int(f_row["total_parts"]):
            raise _error(400, "INVALID_PART_NUMBER", "Part number out of bounds")
        assert isinstance(storage, LocalStorageBackend)
        data = await request.body()
        if len(data) > int(f_row["part_size_bytes"]) + 1024:
            raise _error(413, "PART_TOO_LARGE", "Part exceeds configured part size")
        part_key = f"raw/{job_id}/.parts/{file_id}/{part_number}"
        storage.put_bytes(data, part_key, "application/octet-stream")
        etag = hashlib.md5(data).hexdigest()
        return {"partNumber": part_number, "etag": etag, "sizeBytes": len(data)}

    @app.post("/api/jobs/{job_id}/uploads/complete")
    async def complete_upload(
        job_id: str, body: CompleteUploadBody, request: Request
    ) -> dict[str, Any]:
        job_row = _authorize(request, job_id)
        if job_row["status"] in TERMINAL_STATUSES:
            raise _error(409, "JOB_NOT_UPLOADABLE", f"Job is in terminal state {job_row['status']}")
        f_row = store.get_job_file(job_id, body.fileId)
        if not f_row:
            raise _error(404, "FILE_NOT_FOUND", "File not found")

        if f_row["status"] == "completed":
            all_rows = [
            r for r in store.list_job_files(job_id)
            if not (r["parent_file_id"] if "parent_file_id" in r.keys() else None)
        ]
            refreshed = store.get_job_row(job_id)
            assert refreshed is not None
            return {
                "file": map_file_row(f_row),
                "job": map_job_row(refreshed),
                "allFilesUploaded": all(r["status"] == "completed" for r in all_rows),
                "triggered": refreshed["status"] not in ("created", "uploading"),
            }

        expected_size = int(f_row["size_bytes"])
        actual_size = 0
        final_etag = ""

        if cfg.storage_mode == "local":
            assert isinstance(storage, LocalStorageBackend)
            sorted_parts = sorted(body.parts, key=lambda p: p.partNumber)
            dest = storage.resolve_path(f_row["object_key"])
            dest.parent.mkdir(parents=True, exist_ok=True)
            digest = hashlib.md5()
            with dest.open("wb") as out_fh:
                for p in sorted_parts:
                    part_path = storage.resolve_path(f"raw/{job_id}/.parts/{f_row['id']}/{p.partNumber}")
                    if not part_path.is_file():
                        raise _error(400, "MISSING_UPLOADED_PART", f"Part {p.partNumber} missing")
                    chunk = part_path.read_bytes()
                    out_fh.write(chunk)
                    digest.update(chunk)
                    actual_size += len(chunk)
            if actual_size != expected_size:
                raise _error(400, "SIZE_MISMATCH", f"Uploaded {actual_size} != declared {expected_size}")
            final_etag = digest.hexdigest()
            parts_dir = storage.resolve_path(f"raw/{job_id}/.parts/{f_row['id']}")
            if parts_dir.exists():
                import shutil

                shutil.rmtree(parts_dir, ignore_errors=True)
        else:
            assert isinstance(storage, S3StorageBackend)
            if f_row["upload_mode"] == "single":
                head = await asyncio.to_thread(storage.head_object, f_row["object_key"])
                if not head:
                    raise _error(400, "OBJECT_NOT_FOUND", "Uploaded object not found in S3")
                actual_size = int(head["size"])
                final_etag = str(head["etag"])
            else:
                if not f_row["upload_id"]:
                    raise _error(409, "MULTIPART_NOT_INITIALIZED", "No active multipart upload ID")
                if not body.parts:
                    raise _error(400, "MISSING_PARTS", "At least one part required")
                # Non-blocking thread offload prevents freezing FastAPI/healthchecks on 50 GB S3 assembly.
                res = await asyncio.to_thread(
                    storage.complete_multipart_upload,
                    f_row["object_key"],
                    f_row["upload_id"],
                    [(p.partNumber, p.etag) for p in body.parts],
                )
                actual_size = int(res["size"])
                final_etag = str(res["etag"])
            if actual_size != expected_size:
                raise _error(400, "SIZE_MISMATCH", f"Uploaded {actual_size} != declared {expected_size}")

        store.mark_file_completed(job_id, f_row["id"], actual_size, final_etag, body.clientSha256)
        all_rows = [
            r for r in store.list_job_files(job_id)
            if not (r["parent_file_id"] if "parent_file_id" in r.keys() else None)
        ]
        done_rows = [r for r in all_rows if r["status"] == "completed"]
        uploaded_files = len(done_rows)
        uploaded_bytes = sum(int(r["uploaded_bytes"]) for r in done_rows)
        all_uploaded = len(all_rows) > 0 and uploaded_files == len(all_rows)
        triggered = False

        if all_uploaded:
            entries = []
            for r in sorted(all_rows, key=lambda x: x["relative_path"]):
                e: dict[str, Any] = {
                    "fileFormat": r["file_format"],
                    "relativePath": r["relative_path"],
                    "sizeBytes": int(r["uploaded_bytes"]),
                }
                if r["client_sha256"]:
                    e["clientSha256"] = r["client_sha256"]
                entries.append(e)
            manifest_sha = sha256_bytes(canonical_json_bytes(entries))
            if store.mark_job_profiling(job_id, manifest_sha, uploaded_files, uploaded_bytes):
                manifest_for_route = _manifest_files_from_rows(all_rows)
                if should_dispatch_to_batch(cfg, manifest_for_route) and isinstance(storage, S3StorageBackend):
                    spec_key = write_batch_job_spec(
                        storage,
                        job_id,
                        "profile",
                        {
                            "jobId": job_id,
                            "datasetName": job_row["dataset_name"],
                            "mode": job_row["mode"],
                            "artifactPrefix": job_row["artifact_prefix"],
                            "outputPrefix": job_row["output_prefix"],
                            "files": [m.model_dump(mode="json") for m in manifest_for_route],
                        },
                    )
                    batch_id = submit_batch_job(cfg, job_id=job_id, task_kind="profile", spec_key=spec_key)
                    store.append_event(
                        job_id,
                        "profiling",
                        "info",
                        f"All {len(all_rows)} file(s) uploaded. Manifest SHA-256 {manifest_sha[:12]}. Dispatched Pass 1 to AWS Batch Spot ({batch_id[:12]}).",
                        {"uploadedFiles": uploaded_files, "uploadedBytes": uploaded_bytes, "batchJobId": batch_id},
                    )
                else:
                    store.append_event(
                        job_id,
                        "profiling",
                        "info",
                        f"All {len(all_rows)} file(s) uploaded. Manifest SHA-256 {manifest_sha[:12]}. Starting Pass 1 profiling.",
                        {"uploadedFiles": uploaded_files, "uploadedBytes": uploaded_bytes},
                    )
                    await job_queue.enqueue(
                        job_id=job_id,
                        task_kind="profile",
                        fn=lambda: _run_profile_and_plan(job_id),
                        on_queued=lambda pos: store.append_event(
                            job_id,
                            "queued",
                            "info",
                            f"Queued behind active job (position {pos}; concurrency {cfg.max_concurrent_jobs}).",
                            {"queuePosition": pos},
                        ),
                    )
                triggered = True
        else:
            ratio = (
                uploaded_bytes / int(job_row["total_bytes"])
                if int(job_row["total_bytes"]) > 0
                else uploaded_files / len(all_rows)
            )
            store.update_job_upload_progress(
                job_id, uploaded_files, uploaded_bytes, min(14, max(5, int(5 + ratio * 9)))
            )

        updated_file = store.get_job_file(job_id, f_row["id"])
        updated_job = store.get_job_row(job_id)
        assert updated_file is not None and updated_job is not None
        return {
            "file": map_file_row(updated_file),
            "job": map_job_row(updated_job),
            "allFilesUploaded": all_uploaded,
            "triggered": triggered,
        }

    @app.post("/api/jobs/{job_id}/uploads/abort")
    def abort_upload(job_id: str, body: AbortUploadBody, request: Request) -> dict[str, Any]:
        _authorize(request, job_id)
        f_row = store.get_job_file(job_id, body.fileId)
        if not f_row:
            raise _error(404, "FILE_NOT_FOUND", "File not found")
        aborted = False
        if isinstance(storage, S3StorageBackend) and f_row["upload_mode"] == "multipart" and f_row["upload_id"]:
            try:
                storage.abort_multipart_upload(f_row["object_key"], f_row["upload_id"])
                aborted = True
            except Exception:
                pass
        elif isinstance(storage, LocalStorageBackend):
            parts_dir = storage.resolve_path(f"raw/{job_id}/.parts/{f_row['id']}")
            if parts_dir.exists():
                import shutil

                shutil.rmtree(parts_dir, ignore_errors=True)
            aborted = True
        store.mark_file_aborted(job_id, f_row["id"])
        updated = store.get_job_file(job_id, f_row["id"])
        assert updated is not None
        return {"file": map_file_row(updated), "aborted": aborted}

    @app.post("/api/jobs/{job_id}/recipe/approve")
    async def approve_recipe(
        job_id: str, body: ApproveRecipeBody, request: Request
    ) -> dict[str, Any]:
        job_row = _authorize(request, job_id)
        if job_row["status"] != "awaiting_review":
            raise _error(
                409,
                "INVALID_JOB_STATE",
                f"Recipe can only be approved while awaiting_review (current: {job_row['status']})",
            )
        fp_json = store.get_fingerprint_json(job_id)
        if not fp_json:
            raise _error(409, "FINGERPRINT_MISSING", "Job fingerprint is not yet available")
        fp = DatasetFingerprint.model_validate_json(fp_json)
        existing_recipe_row = store.get_recipe_row(job_id)
        existing_summary = None
        if existing_recipe_row:
            try:
                existing_summary = json.loads(existing_recipe_row["recipe_json"]).get("summary")
            except Exception:
                existing_summary = None

        try:
            candidate = CleaningRecipe(
                schema_version="1.0",
                job_id=job_id,
                summary=(
                    existing_summary
                    if isinstance(existing_summary, str) and len(existing_summary) >= 4
                    else f"User-approved cleaning recipe containing {len(body.rules)} whitelisted rule(s)."
                ),
                rules=body.rules,
                output_compression="zstd",
                output_format="parquet",
                safety_guarantee=SafetyGuarantee(contains_raw_sql=False, whitelisted_ops_only=True),
            )
        except ValidationError as exc:
            raise _error(400, "INVALID_RECIPE", f"Recipe failed validation: {exc}") from exc

        col_errors = _validate_recipe_columns(candidate, fp)
        if col_errors:
            raise _error(400, "INVALID_RECIPE_RULES", "; ".join(col_errors[:5]))

        recipe_dump = candidate.model_dump(by_alias=True, mode="json")
        recipe_sha = sha256_bytes(canonical_json_bytes(recipe_dump))
        baseline_recipe: CleaningRecipe | None = None
        if existing_recipe_row:
            try:
                baseline_recipe = CleaningRecipe.model_validate_json(existing_recipe_row["recipe_json"])
            except Exception:
                baseline_recipe = None
        locked_intents = compute_locked_intents(baseline_recipe, candidate)
        adv_status, adv_note, adv_suggestions, adv_model = _extract_advisor_from_events(job_id)

        source: RecipeSource = (
            existing_recipe_row["source"]
            if existing_recipe_row and existing_recipe_row["recipe_sha256"] == recipe_sha
            else "user_edited"
        )

        store.save_recipe(
            job_id,
            recipe_json=json.dumps(recipe_dump, separators=(",", ":")),
            recipe_sha256=recipe_sha,
            source=source,
            approved=True,
            next_status="cleaning",
            next_progress=45,
            llm_model=adv_model,
        )
        enabled_count = sum(1 for r in candidate.rules if r.enabled)
        store.append_event(
            job_id,
            "approved",
            "info",
            f"Approved {enabled_count} enabled cleaning rule(s) ({recipe_sha[:12]}).",
            {"totalRules": len(candidate.rules), "enabledRules": enabled_count},
        )
        file_rows_exec = [
            r for r in store.list_job_files(job_id)
            if not (r["parent_file_id"] if "parent_file_id" in r.keys() else None)
        ]
        manifest_exec = _manifest_files_from_rows(file_rows_exec)
        if should_dispatch_to_batch(cfg, manifest_exec) and isinstance(storage, S3StorageBackend):
            art_pfx = str(job_row["artifact_prefix"]).rstrip("/")
            fp_key = sanitize_object_key(f"{art_pfx}/fingerprint.json")
            rec_key = sanitize_object_key(f"{art_pfx}/recipe.json")
            storage.put_bytes(fp_json.encode("utf-8"), fp_key, "application/json")
            storage.put_bytes(json.dumps(recipe_dump, separators=(",", ":")).encode("utf-8"), rec_key, "application/json")
            spec_key = write_batch_job_spec(
                storage,
                job_id,
                "execute",
                {
                    "jobId": job_id,
                    "datasetName": job_row["dataset_name"],
                    "mode": job_row["mode"],
                    "artifactPrefix": job_row["artifact_prefix"],
                    "outputPrefix": job_row["output_prefix"],
                    "plannerSource": source,
                    "fingerprintKey": fp_key,
                    "recipeKey": rec_key,
                    "lockedIntents": [[rid, col, op] for rid, col, op in locked_intents],
                    "advisorStatus": adv_status,
                    "advisorNote": adv_note,
                    "advisorSuggestions": [s.model_dump(by_alias=True, mode="json") for s in adv_suggestions],
                    "llmModel": adv_model,
                    "files": [m.model_dump(mode="json") for m in manifest_exec],
                },
            )
            batch_id = submit_batch_job(cfg, job_id=job_id, task_kind="execute", spec_key=spec_key)
            store.append_event(
                job_id,
                "cleaning",
                "info",
                f"Dispatched cleaning execution to AWS Batch Spot ({batch_id[:12]}).",
                {"batchJobId": batch_id},
            )
        else:
            await job_queue.enqueue(
                job_id=job_id,
                task_kind="execute",
                fn=lambda: _run_execute_pipeline(
                    job_id,
                    candidate,
                    fp,
                    source,
                    locked_intents=locked_intents,
                    advisor_status=adv_status,
                    advisor_note=adv_note,
                    advisor_suggestions=adv_suggestions,
                    llm_model=adv_model,
                ),
                on_queued=lambda pos: store.append_event(
                    job_id,
                    "queued",
                    "info",
                    f"Execution queued behind active job (position {pos}).",
                    {"queuePosition": pos},
                ),
            )
        refreshed = store.get_job_row(job_id)
        assert refreshed is not None
        return {
            "job": map_job_row(refreshed),
            "recipeSha256": recipe_sha,
            "approved": True,
            "dispatched": True,
        }

    @app.get("/api/jobs/{job_id}/downloads")
    def get_downloads(job_id: str, request: Request) -> dict[str, Any]:
        job_row = _authorize(request, job_id)
        if job_row["status"] != "completed":
            raise _error(409, "JOB_NOT_COMPLETED", f"Job status is {job_row['status']}")
        audit_row = store.get_audit_row(job_id)
        if not audit_row:
            raise _error(404, "AUDIT_NOT_FOUND", "Audit manifest not found")
        report_key = str(audit_row["report_object_key"])
        if not _is_within_prefix(report_key, f"artifacts/{job_id}/"):
            raise _error(500, "INVALID_ARTIFACT_KEY", "Audit report object key is invalid")
        parquet_files = json.loads(audit_row["parquet_manifest_json"])
        audit_obj = json.loads(audit_row["audit_json"])
        csv_file = audit_obj.get("csvFile")
        bundle_file = audit_obj.get("bundleFile")
        origin = str(request.base_url).rstrip("/")

        if cfg.storage_mode == "local":
            mapped = []
            for pf in parquet_files:
                obj_key = str(pf["objectKey"])
                if not _is_within_prefix(obj_key, f"clean/{job_id}/"):
                    raise _error(500, "INVALID_ARTIFACT_KEY", "Parquet object key escapes job prefix")
                mapped.append(
                    {
                        **pf,
                        "downloadUrl": f"{origin}/api/jobs/{job_id}/downloads/local/{_encode_key_b64(obj_key)}",
                    }
                )
            csv_url = None
            csv_name = None
            if isinstance(csv_file, dict) and _is_within_prefix(str(csv_file.get("objectKey", "")), f"clean/{job_id}/"):
                csv_url = f"{origin}/api/jobs/{job_id}/downloads/local/{_encode_key_b64(str(csv_file['objectKey']))}"
                csv_name = str(csv_file.get("fileName") or "cleaned.csv")
            bundle_url = None
            bundle_name = None
            if isinstance(bundle_file, dict) and _is_within_prefix(str(bundle_file.get("objectKey", "")), f"artifacts/{job_id}/"):
                bundle_url = f"{origin}/api/jobs/{job_id}/downloads/local/{_encode_key_b64(str(bundle_file['objectKey']))}"
                bundle_name = str(bundle_file.get("fileName") or "cleaned-bundle.zip")
            return {
                "jobId": job_id,
                "expiresInSeconds": DOWNLOAD_URL_TTL_SECONDS,
                "parquetFiles": mapped,
                "csvDownloadUrl": csv_url,
                "csvFileName": csv_name,
                "bundleDownloadUrl": bundle_url,
                "bundleFileName": bundle_name,
                "auditReportUrl": f"{origin}/api/jobs/{job_id}/downloads/local/{_encode_key_b64(report_key)}",
            }

        assert isinstance(storage, S3StorageBackend)

        def _sign_dl(obj_key: str, fname: str, ctype: str) -> str:
            if cfg.cloudfront_enabled:
                return sign_cloudfront_download_url(
                    domain=cfg.cloudfront_domain,
                    key_pair_id=cfg.cloudfront_key_pair_id,
                    private_key_pem=cfg.cloudfront_private_key_pem,
                    object_key=obj_key,
                    file_name=fname,
                    content_type=ctype,
                    expires_in=DOWNLOAD_URL_TTL_SECONDS,
                )
            return storage.presign_get_download(obj_key, fname, ctype, DOWNLOAD_URL_TTL_SECONDS)

        mapped = []
        for pf in parquet_files:
            obj_key = str(pf["objectKey"])
            if not _is_within_prefix(obj_key, f"clean/{job_id}/"):
                raise _error(500, "INVALID_ARTIFACT_KEY", "Parquet object key escapes job prefix")
            mapped.append(
                {
                    **pf,
                    "downloadUrl": _sign_dl(
                        obj_key, str(pf["fileName"]), "application/vnd.apache.parquet"
                    ),
                }
            )
        csv_url = None
        csv_name = None
        if isinstance(csv_file, dict) and _is_within_prefix(str(csv_file.get("objectKey", "")), f"clean/{job_id}/"):
            csv_name = str(csv_file.get("fileName") or "cleaned.csv")
            csv_url = _sign_dl(str(csv_file["objectKey"]), csv_name, "text/csv; charset=utf-8")
        bundle_url = None
        bundle_name = None
        if isinstance(bundle_file, dict) and _is_within_prefix(str(bundle_file.get("objectKey", "")), f"artifacts/{job_id}/"):
            bundle_name = str(bundle_file.get("fileName") or "cleaned-bundle.zip")
            bundle_url = _sign_dl(str(bundle_file["objectKey"]), bundle_name, "application/zip")
        report_name = report_key.rsplit("/", 1)[-1] or "audit-report.json"
        return {
            "jobId": job_id,
            "expiresInSeconds": DOWNLOAD_URL_TTL_SECONDS,
            "parquetFiles": mapped,
            "csvDownloadUrl": csv_url,
            "csvFileName": csv_name,
            "bundleDownloadUrl": bundle_url,
            "bundleFileName": bundle_name,
            "auditReportUrl": _sign_dl(report_key, report_name, "application/json"),
        }

    @app.post("/internal/jobs/{job_id}/worker-callback")
    async def worker_callback(job_id: str, request: Request) -> dict[str, Any]:
        if not cfg.worker_callback_secret:
            raise _error(503, "CALLBACK_DISABLED", "Worker callbacks are not configured")
        body_bytes = await request.body()
        ts = request.headers.get(CALLBACK_TIMESTAMP_HEADER, "")
        sig = request.headers.get(CALLBACK_SIGNATURE_HEADER, "")
        if not verify_worker_callback(cfg.worker_callback_secret, ts, sig, body_bytes):
            raise _error(401, "INVALID_CALLBACK_SIGNATURE", "Invalid or expired callback signature")
        job_row = store.get_job_row(job_id)
        if not job_row:
            raise _error(404, "JOB_NOT_FOUND", "Job not found")
        try:
            payload = json.loads(body_bytes.decode("utf-8"))
        except Exception as exc:
            raise _error(400, "INVALID_JSON", "Callback body must be valid JSON") from exc

        event = str(payload.get("event") or "")
        store.extend_job_expiry(job_id, _iso_z(_utc_now() + timedelta(hours=cfg.max_object_expiry_hours)))

        if event == "progress":
            stage = str(payload.get("stage") or "cleaning")[:32]
            pct = max(0, min(99, int(payload.get("progress") or 0)))
            msg = str(payload.get("message") or "Batch worker running")[:500]
            status = "profiling" if stage == "profiling" else ("verifying" if stage == "verifying" else "cleaning")
            store.update_job_progress(job_id, status=status, stage_progress=pct)
            store.append_event(job_id, stage, "warning" if stage == "loop" else "info", msg)
            return {"ok": True}

        if event == "profile_completed":
            fp_key = str(payload.get("fingerprintKey") or "")
            rec_key = str(payload.get("recipeKey") or "")
            if not _is_within_prefix(fp_key, f"artifacts/{job_id}/") or not _is_within_prefix(rec_key, f"artifacts/{job_id}/"):
                raise _error(400, "INVALID_ARTIFACT_KEY", "Callback artifact key escapes job prefix")
            fp_bytes = storage.get_bytes(fp_key, max_bytes=16 * 1024 * 1024)
            rec_bytes = storage.get_bytes(rec_key, max_bytes=16 * 1024 * 1024)
            fp = DatasetFingerprint.model_validate_json(fp_bytes)
            baseline_recipe = CleaningRecipe.model_validate_json(rec_bytes)
            recipe, recipe_source, adv_res = _run_advisor_and_emit(
                job_id, fp, baseline_recipe, job_row["dataset_name"]
            )
            fp_json = json.dumps(fp.model_dump(by_alias=True, mode="json"), separators=(",", ":"))
            recipe_dump = recipe.model_dump(by_alias=True, mode="json")
            rec_bytes_out = json.dumps(recipe_dump, separators=(",", ":")).encode("utf-8")
            if adv_res.status == "applied" and adv_res.suggestions:
                storage.put_bytes(rec_bytes_out, rec_key, "application/json")
            recipe_sha = sha256_bytes(canonical_json_bytes(recipe_dump))
            is_auto = job_row["mode"] == "auto_apply"
            store.save_fingerprint(
                job_id,
                fingerprint_json=fp_json,
                byte_size=len(fp_json.encode("utf-8")),
                column_count=fp.unified_column_count,
                drift_count=len(fp.schema_drift),
                pii_column_count=fp.pii_column_count,
                quality_score_before=fp.quality_score_before,
                anomalies_caught=fp.anomalies_count,
                rows_input=fp.unified_row_count,
            )
            store.save_recipe(
                job_id,
                recipe_json=rec_bytes_out.decode("utf-8"),
                recipe_sha256=recipe_sha,
                source=recipe_source,
                approved=is_auto,
                next_status="cleaning" if is_auto else "awaiting_review",
                next_progress=45 if is_auto else 40,
                llm_model=adv_res.model,
            )
            if is_auto and cfg.batch_enabled:
                file_rows_auto = [
                    r for r in store.list_job_files(job_id)
                    if not (r["parent_file_id"] if "parent_file_id" in r.keys() else None)
                ]
                manifest_auto = _manifest_files_from_rows(file_rows_auto)
                spec_key = write_batch_job_spec(
                    storage,
                    job_id,
                    "execute",
                    {
                        "jobId": job_id,
                        "datasetName": job_row["dataset_name"],
                        "mode": job_row["mode"],
                        "artifactPrefix": job_row["artifact_prefix"],
                        "outputPrefix": job_row["output_prefix"],
                        "plannerSource": recipe_source,
                        "fingerprintKey": fp_key,
                        "recipeKey": rec_key,
                        "advisorStatus": adv_res.status,
                        "advisorNote": adv_res.note,
                        "advisorSuggestions": [s.model_dump(by_alias=True, mode="json") for s in adv_res.suggestions],
                        "llmModel": adv_res.model,
                        "files": [m.model_dump(mode="json") for m in manifest_auto],
                    },
                )
                batch_id = submit_batch_job(cfg, job_id=job_id, task_kind="execute", spec_key=spec_key)
                store.append_event(
                    job_id,
                    "cleaning",
                    "info",
                    f"Auto-applying {len(recipe.rules)} rule(s) on AWS Batch Spot ({batch_id[:12]}).",
                    {"batchJobId": batch_id},
                )
            else:
                store.append_event(
                    job_id,
                    "awaiting_review",
                    "info",
                    f"Ready for review: {len(recipe.rules)} proposed cleaning rule(s) ({recipe_sha[:12]}).",
                )
            return {"ok": True}

        if event == "execute_completed":
            report_key = str(payload.get("reportObjectKey") or "")
            if not _is_within_prefix(report_key, f"artifacts/{job_id}/"):
                raise _error(400, "INVALID_ARTIFACT_KEY", "Report key escapes job prefix")
            audit_bytes = storage.get_bytes(report_key, max_bytes=16 * 1024 * 1024)
            audit_obj = json.loads(audit_bytes.decode("utf-8"))
            metrics = audit_obj.get("metrics") or {}
            lineage = audit_obj.get("lineage") or {}
            parquet_manifest = json.dumps(audit_obj.get("outputFiles", []), separators=(",", ":"))
            store.save_audit_completed(
                job_id,
                audit_json=json.dumps(audit_obj, separators=(",", ":")),
                input_manifest_sha256=str(lineage.get("inputManifestSha256") or ""),
                recipe_sha256=str(lineage.get("recipeSha256") or ""),
                output_sha256=str(lineage.get("outputSha256") or ""),
                report_object_key=report_key,
                parquet_manifest_json=parquet_manifest,
                quality_score_before=float(metrics.get("qualityScoreBefore") or 0.0),
                quality_score_after=float(metrics.get("qualityScoreAfter") or 0.0),
                pii_fields_detected=int(metrics.get("piiFieldsDetected") or 0),
                pii_values_masked=int(metrics.get("piiValuesMasked") or 0),
                rows_input=int(metrics.get("rowsInput") or 0),
                rows_output=int(metrics.get("rowsOutput") or 0),
                rows_deduplicated=int(metrics.get("rowsDeduplicated") or 0),
                output_parquet_bytes=int(metrics.get("bytesOutputParquet") or 0),
            )
            store.append_event(
                job_id,
                "completed",
                "info",
                f"Batch cleaning complete. Quality {float(metrics.get('qualityScoreBefore') or 0):.1f} -> {float(metrics.get('qualityScoreAfter') or 0):.1f}.",
            )
            return {"ok": True}

        if event == "failed":
            err_code = str(payload.get("errorCode") or "BATCH_FAILED")[:64]
            err_msg = str(payload.get("errorMessage") or "Batch worker failed.")[:240]
            store.mark_job_failed(job_id, err_code, err_msg)
            return {"ok": True}

        raise _error(400, "UNKNOWN_CALLBACK_EVENT", f"Unsupported callback event: {event!r}")

    @app.get("/api/jobs/{job_id}/downloads/local/{encoded_key}")
    def download_local_artifact(job_id: str, encoded_key: str, request: Request) -> FileResponse:
        if cfg.environment == "production" or cfg.storage_mode != "local":
            raise _error(403, "LOCAL_DOWNLOAD_FORBIDDEN", "Disabled outside local dev mode")
        _authorize(request, job_id)
        key = _decode_key_b64(encoded_key)
        if not key or not (
            _is_within_prefix(key, f"clean/{job_id}/") or _is_within_prefix(key, f"artifacts/{job_id}/")
        ):
            raise _error(403, "FORBIDDEN_OBJECT_KEY", "Requested download key is invalid")
        audit_row = store.get_audit_row(job_id)
        if not audit_row:
            raise _error(404, "AUDIT_NOT_FOUND", "Audit record not found")
        parquet_files = json.loads(audit_row["parquet_manifest_json"])
        audit_obj = json.loads(audit_row["audit_json"])
        valid_keys = {str(pf["objectKey"]) for pf in parquet_files} | {str(audit_row["report_object_key"])}
        csv_file = audit_obj.get("csvFile")
        bundle_file = audit_obj.get("bundleFile")
        if isinstance(csv_file, dict) and csv_file.get("objectKey"):
            valid_keys.add(str(csv_file["objectKey"]))
        if isinstance(bundle_file, dict) and bundle_file.get("objectKey"):
            valid_keys.add(str(bundle_file["objectKey"]))
        if key not in valid_keys:
            raise _error(404, "ARTIFACT_NOT_FOUND", "Artifact not registered for this job")
        assert isinstance(storage, LocalStorageBackend)
        path = storage.resolve_path(key)
        if not path.is_file():
            raise _error(404, "OBJECT_NOT_FOUND", "Artifact file missing")
        if key == str(audit_row["report_object_key"]):
            media_type = "application/json"
        elif path.suffix.lower() == ".csv":
            media_type = "text/csv"
        elif path.suffix.lower() == ".zip":
            media_type = "application/zip"
        else:
            media_type = "application/vnd.apache.parquet"
        return FileResponse(path=str(path), media_type=media_type, filename=path.name)

    return app


app = create_aws_app()
