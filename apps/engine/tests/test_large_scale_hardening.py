"""Large-scale hardening & 256MB-capped 46-col x 500k-row US_Accidents stress tests."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import duckdb
import pytest
from fastapi.testclient import TestClient

from qengine.aws_api import DOWNLOAD_URL_TTL_SECONDS, _compute_part_plan, create_aws_app
from qengine.aws_db import SqliteJobStore
from qengine.config import EngineSettings
from qengine.executor import run_execute_job
from qengine.models import InputManifestFile
from qengine.planner_client import build_deterministic_recipe
from qengine.profiler import run_pass1_profile
from qengine.storage import (
    MAX_XLSX_BYTES,
    DuckDBSession,
    LocalStorageBackend,
    materialize_robust_tabular_csv,
)


def test_part_plan_ttl_and_active_job_expiry_guard(tmp_path: Path) -> None:
    assert DOWNLOAD_URL_TTL_SECONDS == 3600
    assert _compute_part_plan(500 * 1024 * 1024)[0] == 8 * 1024 * 1024
    assert _compute_part_plan(2 * 1024 * 1024 * 1024)[0] == 64 * 1024 * 1024
    p50_size, p50_parts = _compute_part_plan(50 * 1024 * 1024 * 1024)
    assert p50_size == 128 * 1024 * 1024
    assert p50_parts == 400

    store = SqliteJobStore(tmp_path / "jobs.sqlite")
    past = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    future = (datetime.now(timezone.utc) + timedelta(hours=12)).isoformat(timespec="milliseconds").replace("+00:00", "Z")

    for jid, status in (
        ("j_upload", "uploading"),
        ("j_prof", "profiling"),
        ("j_clean", "cleaning"),
        ("j_done", "completed"),
    ):
        store.create_job_with_files(
            job_id=jid,
            token_hash="a" * 64,
            dataset_name=jid,
            mode="auto_apply",
            total_files=1,
            total_bytes=100,
            input_prefix=f"raw/{jid}/",
            output_prefix=f"clean/{jid}/",
            artifact_prefix=f"artifacts/{jid}/",
            expires_at=past,
            now=past,
            files=[
                {
                    "id": f"f_{jid}",
                    "relativePath": "a.csv",
                    "fileName": "a.csv",
                    "contentType": "text/csv",
                    "fileFormat": "csv",
                    "sizeBytes": 100,
                    "partSizeBytes": 8 * 1024 * 1024,
                    "totalParts": 1,
                    "objectKey": f"raw/{jid}/a.csv",
                    "uploadMode": "local_dev",
                }
            ],
        )
        if status == "uploading":
            store.mark_file_uploading(jid, f"f_{jid}", "up_1")
        elif status == "profiling":
            store.update_job_progress(jid, status="profiling", stage_progress=20)
        elif status == "cleaning":
            store.update_job_progress(jid, status="cleaning", stage_progress=60)
        elif status == "completed":
            store.update_job_progress(jid, status="completed", stage_progress=100)

    expired_ids = [r["id"] for r in store.list_expired_jobs(datetime.now(timezone.utc).isoformat())]
    assert expired_ids == ["j_done"]

    store.extend_job_expiry("j_done", future)
    assert store.list_expired_jobs(datetime.now(timezone.utc).isoformat()) == []


def test_list_parts_endpoint_and_disk_admission_control(tmp_path: Path) -> None:
    cfg = EngineSettings(
        environment="development",
        storage_mode="local",
        local_storage_dir=str(tmp_path / "storage"),
        sqlite_db_path=str(tmp_path / "db" / "jobs.sqlite"),
        duckdb_temp_dir=str(tmp_path / "spill"),
        pii_hash_salt_secret="scale_salt_0123456789abcdef",
    )
    app = create_aws_app(cfg)
    with TestClient(app) as client:
        # Admission control: mock tiny free spill disk (10 MB) and request 50 MB CSV (needs 75 MB).
        with patch("qengine.aws_api.get_spill_disk_status", return_value={"freeBytes": 10 * 1024 * 1024}):
            resp = client.post(
                "/api/jobs",
                json={
                    "datasetName": "too_big",
                    "mode": "auto_apply",
                    "files": [{"relativePath": "big.csv", "sizeBytes": 50 * 1024 * 1024, "contentType": "text/csv"}],
                },
            )
            assert resp.status_code == 507
            assert resp.json()["error"]["code"] == "INSUFFICIENT_SPILL_DISK"

        # Normal job + ListParts check
        body = b"id,val\n1,10\n2,20\n"
        c = client.post(
            "/api/jobs",
            json={
                "datasetName": "resume_test",
                "mode": "review_rules",
                "files": [{"relativePath": "small.csv", "sizeBytes": len(body), "contentType": "text/csv"}],
            },
        )
        assert c.status_code == 201
        job_id = c.json()["job"]["id"]
        token = c.json()["jobToken"]
        file_id = c.json()["files"][0]["id"]
        hdrs = {"Authorization": f"Bearer {token}"}

        assert client.post(f"/api/jobs/{job_id}/uploads/init", headers=hdrs, json={"fileId": file_id}).status_code == 200
        assert client.put(f"/api/jobs/{job_id}/uploads/local/{file_id}/1", headers=hdrs, content=body).status_code == 200
        lp = client.get(f"/api/jobs/{job_id}/uploads/{file_id}/parts", headers=hdrs)
        assert lp.status_code == 200
        parts = lp.json()["parts"]
        assert len(parts) == 1 and parts[0]["partNumber"] == 1 and parts[0]["sizeBytes"] == len(body)


def test_materialize_streaming_cp1252_and_xlsx_guard(tmp_path: Path) -> None:
    # Streaming cp1252 semicolon CSV transcoding (no whole-file read_bytes).
    src_csv = tmp_path / "latin.csv"
    lines = ["Id;City;Note"] + [f"R{i};München;Café {i}" for i in range(200)]
    src_csv.write_bytes(("\n".join(lines) + "\n").encode("cp1252"))
    out_csv = materialize_robust_tabular_csv(src_csv, "csv", tmp_path / "out")
    assert out_csv is not None and out_csv.is_file()
    decoded = out_csv.read_text(encoding="utf-8")
    assert "München" in decoded and "Café" in decoded

    # Guard openpyxl size ceiling
    fake_xlsx = tmp_path / "huge.xlsx"
    fake_xlsx.write_bytes(b"PK")
    with patch.object(Path, "stat") as mock_stat:
        mock_stat.return_value.st_size = MAX_XLSX_BYTES + 1024
        with pytest.raises(ValueError, match="exceeds"):
            materialize_robust_tabular_csv(fake_xlsx, "xlsx", tmp_path / "out")


def test_us_accidents_46col_500k_rows_under_256mb_duckdb_limit(tmp_path: Path) -> None:
    """Mimic US_Accidents_March23.csv: 46 cols x 500k rows, unique ID, long Description, ns timestamps, leading-zero Zipcode."""
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    spill_dir = tmp_path / "spill"
    in_dir.mkdir(parents=True, exist_ok=True)
    pq_src = in_dir / "us_accidents_sim.parquet"

    # Generate 46 columns x 500,000 rows purely inside DuckDB (fast, bounded RAM).
    extra_cols = ", ".join(
        f"(CASE WHEN i % 20 = 0 THEN NULL ELSE round((i * {k + 1} * 0.13) % 100.0, 2) END) AS \"Num_Col_{k:02d}\""
        for k in range(1, 31)
    )
    extra_bools = ", ".join(
        f"(i % {b + 2} = 0) AS \"Flag_{b:02d}\""
        for b in range(1, 11)
    )
    gen_con = duckdb.connect(":memory:")
    try:
        gen_con.execute("SET memory_limit = '256MB'")
        gen_con.execute("SET preserve_insertion_order = false")
        gen_con.execute(
            f"""
            COPY (
                SELECT
                    'A-' || lpad(CAST(i AS VARCHAR), 8, '0') AS "ID",
                    CAST((i % 4) + 1 AS VARCHAR) AS "Severity",
                    strftime(TIMESTAMP '2023-01-01 00:00:00' + to_seconds(i), '%Y-%m-%d %H:%M:%S') || '.000000000' AS "Start_Time",
                    lpad(CAST((i % 90000) AS VARCHAR), 5, '0') AS "Zipcode",
                    repeat('Accident on highway segment near junction with lane closure and emergency response. ', 2) || CAST(i AS VARCHAR) AS "Description",
                    CASE WHEN i % 25 = 0 THEN 'ERROR' WHEN i % 10 = 0 THEN '  CA ' ELSE ['CA','TX','FL','NY','WA'][(i % 5) + 1] END AS "State",
                    {extra_cols},
                    {extra_bools}
                FROM range(500000) t(i)
            ) TO '{pq_src.as_posix().replace("'", "''")}' (FORMAT PARQUET, COMPRESSION ZSTD)
            """
        )
    finally:
        gen_con.close()

    t0 = time.perf_counter()
    settings = EngineSettings(
        storage_mode="local",
        local_storage_dir=str(in_dir),
        duckdb_temp_dir=str(spill_dir),
        duckdb_memory_limit="256MB",
        duckdb_threads=2,
        duckdb_max_temp_dir_size="8GB",
        duckdb_row_group_size=100_000,
        pii_hash_salt_secret="stress_256mb_salt_0123456789",
    )
    storage = LocalStorageBackend(in_dir)
    files = [
        InputManifestFile(
            file_id="f_acc",
            relative_path="us_accidents_sim.parquet",
            file_format="parquet",
            size_bytes=pq_src.stat().st_size,
            object_key="us_accidents_sim.parquet",
        )
    ]

    with DuckDBSession(settings, storage, job_id="acc_prof") as sess:
        fp = run_pass1_profile(
            sess.conn,
            storage,
            job_id="job_acc_256mb",
            files=files,
            temp_dir=sess.temp_dir,
        )

    assert fp.unified_row_count == 500_000
    assert fp.unified_column_count == 46
    # Leading-zero Zipcode must stay VARCHAR (sensitive identifier), never BIGINT.
    zip_prof = next(c for c in fp.columns if c.name == "Zipcode")
    assert zip_prof.suggested_type is None
    # Long Description column must never trigger FD discovery or bogus casing rules.
    assert not any(fd.determinant == "Description" or fd.dependent == "Description" for fd in fp.functional_dependencies)
    desc_prof = next(c for c in fp.columns if c.name == "Description")
    assert desc_prof.mixed_case_likelihood is False

    recipe = build_deterministic_recipe(fp)
    res = run_execute_job(
        settings,
        storage,
        job_id="job_acc_256mb",
        dataset_name="US Accidents 256MB Sim",
        files=files,
        recipe=recipe,
        fingerprint=fp,
        planner_source="deterministic_fallback",
        local_output_dir=out_dir,
    )
    elapsed = time.perf_counter() - t0
    assert res.output_paths and res.report_path is not None
    assert all(g.passed for g in res.audit.quality_gates), (
        f"Failed gates: {[g.model_dump() for g in res.audit.quality_gates if not g.passed]}"
    )

    con = duckdb.connect(":memory:")
    try:
        pq_out = res.output_paths[0].as_posix().replace("'", "''")
        cnt = con.execute(f"SELECT COUNT(*) FROM read_parquet('{pq_out}')").fetchone()[0]
        assert cnt == 500_000
        dtypes = {r[0]: str(r[1]).upper() for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{pq_out}')").fetchall()}
        assert "VARCHAR" in dtypes["zipcode"]
        assert "TIMESTAMP" in dtypes["start_time"]
        # Leading zero survived on Zipcode '00000'
        zeros = con.execute(f"SELECT COUNT(*) FROM read_parquet('{pq_out}') WHERE zipcode = '00000'").fetchone()[0]
        assert zeros >= 1
    finally:
        con.close()
    assert elapsed < 180.0


def test_purge_stale_spill_artifacts(tmp_path: Path) -> None:
    import os
    from qengine.queue import purge_stale_spill_artifacts

    spill = tmp_path / "spill"
    spill.mkdir()
    old_dir = spill / "qjob_old_abc"
    old_dir.mkdir()
    (old_dir / "duckdb_temp.tmp").write_bytes(b"spill")
    fresh_dir = spill / "qout_fresh_xyz"
    fresh_dir.mkdir()
    (fresh_dir / "part.parquet").write_bytes(b"pq")
    stale_tmp = spill / "duckdb_temp_0.tmp"
    stale_tmp.write_bytes(b"tmp")
    unrelated = spill / "keep_me.txt"
    unrelated.write_bytes(b"ok")

    old_ts = time.time() - 24 * 3600
    os.utime(old_dir, (old_ts, old_ts))
    os.utime(stale_tmp, (old_ts, old_ts))

    # Age-gated expiry sweep removes only stale spill entries, never fresh active ones or unrelated files.
    removed = purge_stale_spill_artifacts(spill, max_age_seconds=12 * 3600)
    assert removed == 2
    assert not old_dir.exists()
    assert not stale_tmp.exists()
    assert fresh_dir.exists()
    assert unrelated.exists()

    # Startup sweep (max_age_seconds=None) removes remaining orphaned spill dirs.
    removed_boot = purge_stale_spill_artifacts(spill)
    assert removed_boot == 1
    assert not fresh_dir.exists()
    assert unrelated.exists()
