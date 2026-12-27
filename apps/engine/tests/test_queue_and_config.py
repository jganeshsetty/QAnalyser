"""Tests for AWS EC2 t4g.micro DuckDB defaults, Concurrency-1 queue, spill cleanup, and /health."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path

from fastapi.testclient import TestClient

from qengine.aws_api import create_aws_app
from qengine.config import EngineSettings, parse_memory_limit_bytes
from qengine.queue import EngineJobQueue
from qengine.storage import DuckDBSession, LocalStorageBackend


def test_aws_t4g_micro_defaults_from_env(monkeypatch) -> None:
    for var in (
        "DUCKDB_MEMORY_LIMIT",
        "DUCKDB_THREADS",
        "DUCKDB_TEMP_DIR",
        "DUCKDB_MAX_TEMP_DIR_SIZE",
        "DUCKDB_ROW_GROUP_SIZE_BYTES",
        "MAX_CONCURRENT_JOBS",
        "MAX_OBJECT_EXPIRY_HOURS",
    ):
        monkeypatch.delenv(var, raising=False)

    cfg = EngineSettings.from_env()
    assert parse_memory_limit_bytes(cfg.duckdb_memory_limit) >= 256 * 1024 * 1024
    assert 1 <= cfg.duckdb_threads <= 8
    assert parse_memory_limit_bytes(cfg.duckdb_max_temp_dir_size) >= 512 * 1024 * 1024
    assert cfg.max_concurrent_jobs == 1
    assert cfg.max_object_expiry_hours == 12
    assert cfg.duckdb_temp_dir.lower().endswith("spill")

    # Explicit env overrides take precedence over auto-tuning.
    monkeypatch.setenv("DUCKDB_MEMORY_LIMIT", "512MB")
    monkeypatch.setenv("DUCKDB_MAX_TEMP_DIR_SIZE", "12GB")
    monkeypatch.setenv("DUCKDB_THREADS", "2")
    cfg_ov = EngineSettings.from_env()
    assert cfg_ov.duckdb_memory_limit == "512MB"
    assert cfg_ov.duckdb_max_temp_dir_size == "12GB"
    assert cfg_ov.duckdb_threads == 2


def test_duckdb_session_applies_spill_and_insertion_order_settings(tmp_path: Path) -> None:
    spill_root = tmp_path / "spill"
    data_root = tmp_path / "data"
    data_root.mkdir()
    settings = EngineSettings(
        storage_mode="local",
        local_storage_dir=str(data_root),
        duckdb_memory_limit="512MB",
        duckdb_temp_dir=str(spill_root),
        duckdb_max_temp_dir_size="2GB",
        duckdb_threads=2,
    )
    storage = LocalStorageBackend(data_root)

    with DuckDBSession(settings, storage, job_id="cfg_check") as session:
        session_temp = session.temp_dir
        assert session_temp.exists()
        assert session_temp.parent == spill_root
        mem_val = session.conn.execute("SELECT current_setting('memory_limit')").fetchone()
        threads_val = session.conn.execute("SELECT current_setting('threads')").fetchone()
        order_val = session.conn.execute("SELECT current_setting('preserve_insertion_order')").fetchone()
        max_temp_val = session.conn.execute("SELECT current_setting('max_temp_directory_size')").fetchone()
        assert mem_val is not None and str(mem_val[0]).strip() != ""
        assert threads_val == (2,)
        assert order_val == (False,)
        assert max_temp_val is not None and "GiB" in str(max_temp_val[0]) or "GB" in str(max_temp_val[0]) or "1.8" in str(max_temp_val[0]) or "2" in str(max_temp_val[0])

    # Temp spill dir is cleaned up on exit.
    assert not session_temp.exists()


def test_concurrency_one_queue_serializes_jobs_and_cleans_spill(tmp_path: Path) -> None:
    spill_root = tmp_path / "spill"
    spill_root.mkdir()

    async def _run() -> None:
        q = EngineJobQueue(max_concurrent_jobs=1, temp_dir=spill_root)
        await q.start()

        lock = threading.Lock()
        current = 0
        max_seen = 0
        order: list[str] = []
        queued_positions: list[int] = []

        def job_fn(job_id: str, should_fail: bool = False) -> None:
            nonlocal current, max_seen
            # Simulate leftover spill directory created by DuckDB during job.
            leftover = spill_root / f"qjob_{job_id}_exec_temp"
            leftover.mkdir(parents=True, exist_ok=True)
            (leftover / "chunk.tmp").write_bytes(b"temp-spill")

            with lock:
                current += 1
                max_seen = max(max_seen, current)
                order.append(f"start:{job_id}")
            time.sleep(0.12)
            with lock:
                order.append(f"end:{job_id}")
                current -= 1
            if should_fail:
                raise RuntimeError("simulated job failure")

        t1 = await q.enqueue(
            job_id="job_alpha",
            task_kind="execute",
            fn=lambda: job_fn("job_alpha", should_fail=False),
            on_queued=lambda pos: queued_positions.append(pos),
        )
        # Allow worker to pick up job_alpha before submitting job_beta.
        await asyncio.sleep(0.03)
        assert q.active_jobs == 1

        t2 = await q.enqueue(
            job_id="job_beta",
            task_kind="execute",
            fn=lambda: job_fn("job_beta", should_fail=True),
            on_queued=lambda pos: queued_positions.append(pos),
        )
        assert t1.position == 0
        assert t2.position == 1
        assert q.queued_jobs == 1

        # Wait for both jobs to drain.
        deadline = time.time() + 5.0
        while (q.active_jobs > 0 or q.queued_jobs > 0) and time.time() < deadline:
            await asyncio.sleep(0.02)

        await q.stop()

        assert max_seen == 1
        assert order == ["start:job_alpha", "end:job_alpha", "start:job_beta", "end:job_beta"]
        assert queued_positions == [1]
        assert q.get_ticket("job_alpha") is not None and q.get_ticket("job_alpha").state == "completed"  # type: ignore[union-attr]
        assert q.get_ticket("job_beta") is not None and q.get_ticket("job_beta").state == "failed"  # type: ignore[union-attr]
        # Spill directories purged after BOTH success and failure.
        assert list(spill_root.iterdir()) == []

    asyncio.run(_run())


def test_health_endpoint_reports_queue_and_spill_disk(tmp_path: Path) -> None:
    spill_root = tmp_path / "spill"
    settings = EngineSettings(
        storage_mode="local",
        local_storage_dir=str(tmp_path / "store"),
        sqlite_db_path=str(tmp_path / "qanalysis.db"),
        duckdb_memory_limit="512MB",
        duckdb_temp_dir=str(spill_root),
        duckdb_max_temp_dir_size="12GB",
        duckdb_threads=2,
        max_concurrent_jobs=1,
    )
    app = create_aws_app(settings)
    with TestClient(app) as client:
        resp = client.get("/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["activeJobs"] == 0
        assert body["queuedJobs"] == 0
        assert body["maxConcurrentJobs"] == 1
        assert body["memoryLimit"] == "512MB"
        assert body["maxTempDirSize"] == "12GB"
        assert body["spillDisk"]["totalBytes"] > 0
        assert body["spillDisk"]["freeBytes"] > 0
        assert body["spillDisk"]["freeGb"] >= 0
