"""Ephemeral AWS Batch Spot worker entrypoint (r7gd.2xlarge ARM64, SIGTERM-safe)."""

from __future__ import annotations

import json
import logging
import os
import signal
import sys
import threading
import time
from typing import Any

import httpx

from qengine.batch import (
    CALLBACK_SIGNATURE_HEADER,
    CALLBACK_TIMESTAMP_HEADER,
    BatchTaskKind,
    sign_worker_callback,
    write_batch_status_manifest,
)
from qengine.config import EngineSettings
from qengine.critic import run_execute_with_critic
from qengine.models import AdvisorSuggestion, CleaningRecipe, DatasetFingerprint, InputManifestFile
from qengine.planner_client import build_deterministic_recipe
from qengine.profiler import run_pass1_profile
from qengine.queue import purge_job_spill_dirs
from qengine.storage import DuckDBSession, S3StorageBackend, StorageBackend, build_storage_backend, sanitize_object_key

logger = logging.getLogger("qengine.batch_worker")
_STOP_EVENT = threading.Event()


def _install_signal_handlers() -> None:
    def _handle_terminate(signum: int, frame: object) -> None:
        del frame
        logger.warning("Received signal %d (Spot termination warning); initiating graceful shutdown.", signum)
        _STOP_EVENT.set()

    signal.signal(signal.SIGTERM, _handle_terminate)
    signal.signal(signal.SIGINT, _handle_terminate)


def _send_callback(
    cfg: EngineSettings,
    job_id: str,
    payload: dict[str, Any],
    *,
    retries: int = 3,
) -> bool:
    if not cfg.worker_callback_base_url or not cfg.worker_callback_secret:
        return False
    url = f"{cfg.worker_callback_base_url}/internal/jobs/{job_id}/worker-callback"
    body_bytes = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    for attempt in range(retries):
        ts = str(int(time.time()))
        sig = sign_worker_callback(cfg.worker_callback_secret, ts, body_bytes)
        headers = {
            "Content-Type": "application/json",
            CALLBACK_TIMESTAMP_HEADER: ts,
            CALLBACK_SIGNATURE_HEADER: sig,
        }
        try:
            with httpx.Client(timeout=20.0) as client:
                resp = client.post(url, content=body_bytes, headers=headers)
            if 200 <= resp.status_code < 300:
                return True
            logger.warning("Callback HTTP %d on attempt %d/%d", resp.status_code, attempt + 1, retries)
        except Exception as exc:
            logger.warning("Callback error (%s) on attempt %d/%d", type(exc).__name__, attempt + 1, retries)
        if attempt + 1 < retries:
            time.sleep(min(5.0, 1.5 ** (attempt + 1)))
    return False


def _report(
    cfg: EngineSettings,
    storage: StorageBackend,
    job_id: str,
    task_kind: BatchTaskKind,
    payload: dict[str, Any],
) -> None:
    try:
        write_batch_status_manifest(storage, job_id, task_kind, payload)
    except Exception as exc:
        logger.warning("Failed to mirror status manifest (%s)", type(exc).__name__)
    _send_callback(cfg, job_id, payload)


def run_batch_task(
    cfg: EngineSettings,
    storage: StorageBackend,
    *,
    job_id: str,
    task_kind: BatchTaskKind,
    spec_key: str,
) -> int:
    """Execute one Batch profiling or cleaning task, trapping SIGTERM for Spot reclaims."""
    _STOP_EVENT.clear()
    raw_spec = storage.get_bytes(spec_key, max_bytes=32 * 1024 * 1024)
    spec = json.loads(raw_spec.decode("utf-8"))
    manifest_files = [InputManifestFile.model_validate(f) for f in spec["files"]]
    artifact_prefix = sanitize_object_key(str(spec.get("artifactPrefix") or f"artifacts/{job_id}/").rstrip("/"))
    output_prefix = sanitize_object_key(str(spec.get("outputPrefix") or f"clean/{job_id}/").rstrip("/"))
    dataset_name = str(spec.get("datasetName") or "dataset")
    mode = str(spec.get("mode") or "review_rules")

    last_cb_ts = [0.0]

    def on_progress(pct: int, stage: str, msg: str) -> None:
        if _STOP_EVENT.is_set():
            raise InterruptedError("Spot worker received SIGTERM; aborting cleanly for retry.")
        now = time.monotonic()
        if stage != "loop" and pct < 100 and (now - last_cb_ts[0]) < 15.0:
            return
        last_cb_ts[0] = now
        _report(
            cfg,
            storage,
            job_id,
            task_kind,
            {
                "event": "progress",
                "taskKind": task_kind,
                "stage": stage,
                "progress": int(pct),
                "message": msg[:500],
            },
        )

    try:
        if task_kind == "profile":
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
            recipe = build_deterministic_recipe(fp)
            fp_key = sanitize_object_key(f"{artifact_prefix}/fingerprint.json")
            recipe_key = sanitize_object_key(f"{artifact_prefix}/recipe.json")
            fp_bytes = json.dumps(fp.model_dump(by_alias=True, mode="json"), separators=(",", ":")).encode("utf-8")
            rec_bytes = json.dumps(recipe.model_dump(by_alias=True, mode="json"), separators=(",", ":")).encode("utf-8")
            storage.put_bytes(fp_bytes, fp_key, "application/json")
            storage.put_bytes(rec_bytes, recipe_key, "application/json")

            _report(
                cfg,
                storage,
                job_id,
                task_kind,
                {
                    "event": "profile_completed",
                    "taskKind": "profile",
                    "fingerprintKey": fp_key,
                    "recipeKey": recipe_key,
                    "mode": mode,
                },
            )
            return 0

        if task_kind == "execute":
            fp_bytes = storage.get_bytes(str(spec["fingerprintKey"]), max_bytes=16 * 1024 * 1024)
            rec_bytes = storage.get_bytes(str(spec["recipeKey"]), max_bytes=16 * 1024 * 1024)
            fp = DatasetFingerprint.model_validate_json(fp_bytes)
            recipe = CleaningRecipe.model_validate_json(rec_bytes)
            planner_source = str(spec.get("plannerSource") or "deterministic_fallback")
            locked_intents = [
                (str(item[0]), str(item[1]) if item[1] is not None else None, str(item[2]))
                for item in (spec.get("lockedIntents") or [])
                if isinstance(item, list) and len(item) >= 3
            ]
            adv_status_raw = spec.get("advisorStatus")
            adv_status = (
                adv_status_raw
                if adv_status_raw in {"applied", "skipped_no_key", "skipped_timeout_fallback", "skipped_error"}
                else None
            )
            adv_note = str(spec.get("advisorNote") or "")[:600] or None
            adv_suggestions = [
                AdvisorSuggestion.model_validate(s)
                for s in (spec.get("advisorSuggestions") or [])[:30]
            ]
            llm_model = str(spec.get("llmModel") or "") or None

            res = run_execute_with_critic(
                cfg,
                storage,
                job_id=job_id,
                dataset_name=dataset_name,
                files=manifest_files,
                recipe=recipe,
                fingerprint=fp,
                planner_source=planner_source,  # type: ignore[arg-type]
                locked_intents=locked_intents,
                advisor_status=adv_status,
                advisor_note=adv_note,
                advisor_suggestions=adv_suggestions,
                llm_model=llm_model,
                output_prefix=output_prefix,
                artifact_prefix=artifact_prefix,
                progress_cb=on_progress,
            )
            _report(
                cfg,
                storage,
                job_id,
                task_kind,
                {
                    "event": "execute_completed",
                    "taskKind": "execute",
                    "reportObjectKey": res.report_object_key,
                },
            )
            return 0

        raise ValueError(f"Unsupported QANALYSIS_TASK_KIND: {task_kind!r}")
    except InterruptedError:
        _report(
            cfg,
            storage,
            job_id,
            task_kind,
            {
                "event": "failed",
                "taskKind": task_kind,
                "errorCode": "SPOT_INTERRUPTED",
                "errorMessage": "Spot compute instance was reclaimed (SIGTERM). Retry the job safely.",
                "retryable": True,
            },
        )
        return 143
    except Exception as exc:
        logger.warning("Batch worker failed (%s) for job %s", type(exc).__name__, job_id)
        _report(
            cfg,
            storage,
            job_id,
            task_kind,
            {
                "event": "failed",
                "taskKind": task_kind,
                "errorCode": type(exc).__name__[:64],
                "errorMessage": f"Analytical engine failed during Batch processing ({type(exc).__name__}).",
                "retryable": False,
            },
        )
        return 1
    finally:
        purge_job_spill_dirs(cfg.duckdb_temp_dir, job_id)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    _install_signal_handlers()
    job_id = os.getenv("QANALYSIS_JOB_ID", "").strip()
    task_kind = os.getenv("QANALYSIS_TASK_KIND", "").strip().lower()
    spec_key = os.getenv("QANALYSIS_SPEC_KEY", "").strip()
    if not job_id or task_kind not in ("profile", "execute") or not spec_key:
        logger.error("Missing required env vars: QANALYSIS_JOB_ID, QANALYSIS_TASK_KIND, QANALYSIS_SPEC_KEY")
        return 2
    cfg = EngineSettings.from_env()
    storage = build_storage_backend(cfg)
    if isinstance(storage, S3StorageBackend):
        logger.info("Starting Batch Spot %s task for job %s (mem=%s, threads=%d)", task_kind, job_id, cfg.duckdb_memory_limit, cfg.duckdb_threads)
    return run_batch_task(
        cfg,
        storage,
        job_id=job_id,
        task_kind=task_kind,  # type: ignore[arg-type]
        spec_key=spec_key,
    )


if __name__ == "__main__":
    sys.exit(main())
