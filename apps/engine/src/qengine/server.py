"""FastAPI Oracle Cloud ARM64 analytical worker with HMAC auth & Concurrency-1 queue."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

import duckdb
import httpx
from fastapi import FastAPI, HTTPException, Request
from pydantic import ValidationError

from qengine.compiler import UnsafeRecipeError
from qengine.config import EngineSettings
from qengine.executor import ExecuteResult, run_execute_job
from qengine.models import (
    DatasetFingerprint,
    ExecuteJobRequest,
    ProfileJobRequest,
    RunSyncJobRequest,
    WorkerCompleteCallback,
    WorkerFailCallback,
    WorkerFingerprintCallback,
    WorkerProgressCallback,
)
from qengine.planner_client import build_deterministic_recipe
from qengine.profiler import run_pass1_profile
from qengine.queue import EngineJobQueue, purge_job_spill_dirs
from qengine.storage import DuckDBSession, build_storage_backend, get_spill_disk_status

logger = logging.getLogger("qengine.server")

REPLAY_WINDOW_SECONDS = 300


def _sanitize_error_message(exc: Exception) -> str:
    """Return a non-sensitive error message that never leaks raw CSV/JSON row snippets."""
    if isinstance(exc, (UnsafeRecipeError, ValueError, RuntimeError)):
        msg = str(exc)
        if len(msg) <= 240 and "\n" not in msg:
            return msg
    return f"Analytical engine failed during processing ({type(exc).__name__})."


def sign_hmac_payload(secret: str, timestamp: str, raw_body: bytes) -> str:
    """Compute hex HMAC-SHA256 signature over '<timestamp>.<raw_body>'."""
    msg = timestamp.encode("utf-8") + b"." + raw_body
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def verify_hmac_request(
    *,
    secret: str,
    timestamp_header: str | None,
    signature_header: str | None,
    raw_body: bytes,
    now_epoch: float | None = None,
) -> None:
    """Verify HMAC signature and 5-minute replay window (fails closed when secret is unset)."""
    if not secret:
        raise HTTPException(status_code=503, detail="WORKER_SHARED_SECRET is not configured")
    if not timestamp_header or not signature_header:
        raise HTTPException(status_code=401, detail="Missing HMAC authentication headers")

    try:
        ts_val = int(timestamp_header.strip())
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="Invalid timestamp header") from exc

    now = time.time() if now_epoch is None else now_epoch
    if abs(now - ts_val) > REPLAY_WINDOW_SECONDS:
        raise HTTPException(status_code=401, detail="Request timestamp outside 5-minute replay window")

    provided = signature_header.strip()
    if provided.startswith("sha256="):
        provided = provided[7:]
    expected = sign_hmac_payload(secret, timestamp_header.strip(), raw_body)
    if not hmac.compare_digest(expected, provided.lower()):
        raise HTTPException(status_code=401, detail="Invalid HMAC signature")


def _emit_signed_callback(
    settings: EngineSettings,
    base_url: str,
    path: str,
    payload: dict[str, Any],
) -> None:
    """POST a signed JSON callback payload back to the Edge orchestrator."""
    if not base_url or not settings.worker_shared_secret:
        return
    url = f"{base_url.rstrip('/')}{path}"
    raw_body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ts = str(int(time.time()))
    sig = sign_hmac_payload(settings.worker_shared_secret, ts, raw_body)
    headers = {
        "Content-Type": "application/json",
        "X-QAnalysis-Timestamp": ts,
        "X-QAnalysis-Signature": sig,
    }
    try:
        with httpx.Client(timeout=settings.callback_timeout_seconds) as client:
            resp = client.post(url, content=raw_body, headers=headers)
            resp.raise_for_status()
    except httpx.HTTPError as exc:
        logger.warning("Callback POST %s failed: %s", path, type(exc).__name__)


def run_profile_job(
    settings: EngineSettings,
    req: ProfileJobRequest,
) -> DatasetFingerprint:
    """Core Pass 1 profiling job entrypoint shared by FastAPI queue and tests."""
    storage = build_storage_backend(settings)
    cb_base = req.callback_base_url or settings.edge_callback_base_url

    def on_progress(pct: int, stage: str, msg: str) -> None:
        if cb_base:
            cb = WorkerProgressCallback(
                job_id=req.job_id,
                status="profiling",
                stage_progress=max(0, min(100, pct)),
                stage=stage,
                level="info",
                message=msg,
            )
            _emit_signed_callback(
                settings,
                cb_base,
                "/internal/callbacks/progress",
                cb.model_dump(by_alias=True, mode="json"),
            )

    try:
        with DuckDBSession(settings, storage, job_id=f"{req.job_id}_prof") as session:
            fp = run_pass1_profile(
                session.conn,
                storage,
                job_id=req.job_id,
                files=req.files,
                max_fingerprint_bytes=settings.fingerprint_max_bytes,
                progress_cb=on_progress,
            )
        if cb_base:
            cb = WorkerFingerprintCallback(job_id=req.job_id, fingerprint=fp)
            _emit_signed_callback(
                settings,
                cb_base,
                "/internal/callbacks/fingerprint",
                cb.model_dump(by_alias=True, mode="json"),
            )
        return fp
    except Exception as exc:
        logger.warning("Engine job %s failed with %s", req.job_id, type(exc).__name__)
        if cb_base:
            fail = WorkerFailCallback(
                job_id=req.job_id,
                error_code=type(exc).__name__[:64],
                error_message=_sanitize_error_message(exc),
            )
            _emit_signed_callback(
                settings,
                cb_base,
                "/internal/callbacks/fail",
                fail.model_dump(by_alias=True, mode="json"),
            )
        raise
    finally:
        purge_job_spill_dirs(settings.duckdb_temp_dir, f"{req.job_id}_prof")


def run_execute_request(
    settings: EngineSettings,
    req: ExecuteJobRequest,
) -> ExecuteResult:
    """Core Pass 3+4 execution job entrypoint shared by FastAPI queue and tests."""
    storage = build_storage_backend(settings)
    cb_base = req.callback_base_url or settings.edge_callback_base_url

    def on_progress(pct: int, stage: str, msg: str) -> None:
        if cb_base:
            status = "verifying" if stage == "verifying" else "cleaning"
            cb = WorkerProgressCallback(
                job_id=req.job_id,
                status=status,
                stage_progress=max(0, min(100, pct)),
                stage=stage,
                level="info",
                message=msg,
            )
            _emit_signed_callback(
                settings,
                cb_base,
                "/internal/callbacks/progress",
                cb.model_dump(by_alias=True, mode="json"),
            )

    try:
        res = run_execute_job(
            settings,
            storage,
            job_id=req.job_id,
            dataset_name=req.dataset_name,
            files=req.files,
            recipe=req.recipe,
            fingerprint=req.fingerprint,
            planner_source=req.planner_source,
            llm_model=req.llm_model,
            llm_prompt_tokens=req.llm_prompt_tokens,
            llm_completion_tokens=req.llm_completion_tokens,
            output_prefix=req.output_prefix,
            artifact_prefix=req.artifact_prefix,
            progress_cb=on_progress,
        )
        if cb_base:
            complete = WorkerCompleteCallback(
                job_id=req.job_id,
                audit=res.audit,
                report_object_key=res.report_object_key,
            )
            _emit_signed_callback(
                settings,
                cb_base,
                "/internal/callbacks/complete",
                complete.model_dump(by_alias=True, mode="json"),
            )
        return res
    except Exception as exc:
        logger.warning("Engine job %s failed with %s", req.job_id, type(exc).__name__)
        if cb_base:
            fail = WorkerFailCallback(
                job_id=req.job_id,
                error_code=type(exc).__name__[:64],
                error_message=_sanitize_error_message(exc),
            )
            _emit_signed_callback(
                settings,
                cb_base,
                "/internal/callbacks/fail",
                fail.model_dump(by_alias=True, mode="json"),
            )
        raise
    finally:
        purge_job_spill_dirs(settings.duckdb_temp_dir, f"{req.job_id}_exec")


def run_sync_pipeline(
    settings: EngineSettings,
    req: RunSyncJobRequest,
) -> dict[str, Any]:
    """Run full Pass 1 -> Pass 2 (optional fallback) -> Pass 3 -> Pass 4 synchronously."""
    storage = build_storage_backend(settings)
    with DuckDBSession(settings, storage, job_id=f"{req.job_id}_sync_prof") as session:
        fp = run_pass1_profile(
            session.conn,
            storage,
            job_id=req.job_id,
            files=req.files,
            max_fingerprint_bytes=settings.fingerprint_max_bytes,
        )

    recipe = req.recipe if req.recipe is not None else build_deterministic_recipe(fp)
    planner_source = "user_edited" if req.recipe is not None else "deterministic_fallback"
    exec_res = run_execute_job(
        settings,
        storage,
        job_id=req.job_id,
        dataset_name=req.dataset_name,
        files=req.files,
        recipe=recipe,
        fingerprint=fp,
        planner_source=planner_source,
        output_prefix=req.output_prefix,
        artifact_prefix=req.artifact_prefix,
    )
    return {
        "jobId": req.job_id,
        "fingerprint": fp.model_dump(by_alias=True, mode="json"),
        "recipe": recipe.model_dump(by_alias=True, mode="json"),
        "audit": exec_res.audit.model_dump(by_alias=True, mode="json"),
        "reportObjectKey": exec_res.report_object_key,
    }


def create_app(settings: EngineSettings | None = None) -> FastAPI:
    """Create configured FastAPI application with Concurrency-1 job queue."""
    cfg = settings or EngineSettings.from_env()
    job_queue = EngineJobQueue(
        max_concurrent_jobs=cfg.max_concurrent_jobs,
        temp_dir=cfg.duckdb_temp_dir,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        await job_queue.start()
        try:
            yield
        finally:
            await job_queue.stop()

    app = FastAPI(
        title="QAnalysis Analytical Engine",
        version=cfg.engine_version,
        lifespan=lifespan,
    )
    app.state.job_queue = job_queue
    app.state.settings = cfg

    async def _auth_and_json(request: Request) -> dict[str, Any]:
        raw_body = await request.body()
        verify_hmac_request(
            secret=cfg.worker_shared_secret,
            timestamp_header=request.headers.get("X-QAnalysis-Timestamp"),
            signature_header=request.headers.get("X-QAnalysis-Signature"),
            raw_body=raw_body,
        )
        try:
            data = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON request body") from exc
        if not isinstance(data, dict):
            raise HTTPException(status_code=400, detail="JSON body must be an object")
        return data

    def _emit_queued_notice(job_id: str, callback_base_url: str | None, position: int, stage_progress: int) -> None:
        cb_base = callback_base_url or cfg.edge_callback_base_url
        if not cb_base:
            return
        cb = WorkerProgressCallback(
            job_id=job_id,
            stage_progress=stage_progress,
            stage="queued",
            level="info",
            message=f"Job queued on analytical engine (position {position}; max concurrency {cfg.max_concurrent_jobs}).",
            metrics={"queuePosition": position},
        )
        _emit_signed_callback(
            cfg,
            cb_base,
            "/internal/callbacks/progress",
            cb.model_dump(by_alias=True, mode="json"),
        )

    @app.get("/health")
    def health() -> dict[str, Any]:
        spill = get_spill_disk_status(cfg.duckdb_temp_dir)
        return {
            "status": "ok",
            "engineVersion": cfg.engine_version,
            "duckdbVersion": duckdb.__version__,
            "storageMode": cfg.storage_mode,
            "activeJobs": job_queue.active_jobs,
            "queuedJobs": job_queue.queued_jobs,
            "maxConcurrentJobs": job_queue.max_concurrent_jobs,
            "memoryLimit": cfg.duckdb_memory_limit,
            "maxTempDirSize": cfg.duckdb_max_temp_dir_size,
            "spillDisk": spill,
        }

    @app.post("/v1/jobs/profile", status_code=202)
    async def profile_job(request: Request) -> dict[str, Any]:
        body = await _auth_and_json(request)
        try:
            req = ProfileJobRequest.model_validate(body)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if req.run_sync:
            fp = run_profile_job(cfg, req)
            return {
                "accepted": True,
                "jobId": req.job_id,
                "state": "completed",
                "stage": "profiling",
                "fingerprint": fp.model_dump(by_alias=True, mode="json"),
            }
        ticket = await job_queue.enqueue(
            job_id=req.job_id,
            task_kind="profile",
            fn=lambda: run_profile_job(cfg, req),
            on_queued=lambda pos: _emit_queued_notice(req.job_id, req.callback_base_url, pos, 15),
        )
        return {
            "accepted": True,
            "jobId": req.job_id,
            "state": "QUEUED" if ticket.position > 0 else "RUNNING",
            "stage": "queued" if ticket.position > 0 else "profiling",
            "queuePosition": ticket.position,
            "activeJobs": job_queue.active_jobs,
            "queuedJobs": job_queue.queued_jobs,
        }

    @app.post("/v1/jobs/execute", status_code=202)
    async def execute_job(request: Request) -> dict[str, Any]:
        body = await _auth_and_json(request)
        try:
            req = ExecuteJobRequest.model_validate(body)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        try:
            if req.run_sync:
                res = run_execute_request(cfg, req)
                return {
                    "accepted": True,
                    "jobId": req.job_id,
                    "state": "completed",
                    "stage": "completed",
                    "audit": res.audit.model_dump(by_alias=True, mode="json"),
                    "reportObjectKey": res.report_object_key,
                }
        except UnsafeRecipeError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        ticket = await job_queue.enqueue(
            job_id=req.job_id,
            task_kind="execute",
            fn=lambda: run_execute_request(cfg, req),
            on_queued=lambda pos: _emit_queued_notice(req.job_id, req.callback_base_url, pos, 45),
        )
        return {
            "accepted": True,
            "jobId": req.job_id,
            "state": "QUEUED" if ticket.position > 0 else "RUNNING",
            "stage": "queued" if ticket.position > 0 else "cleaning",
            "queuePosition": ticket.position,
            "activeJobs": job_queue.active_jobs,
            "queuedJobs": job_queue.queued_jobs,
        }

    @app.post("/v1/jobs/run-sync")
    async def run_sync_job(request: Request) -> dict[str, Any]:
        body = await _auth_and_json(request)
        try:
            req = RunSyncJobRequest.model_validate(body)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        try:
            return run_sync_pipeline(cfg, req)
        except UnsafeRecipeError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    return app


app = create_app()
