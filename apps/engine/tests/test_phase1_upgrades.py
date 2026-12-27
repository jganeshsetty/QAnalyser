"""Comprehensive unit and integration tests for Phase 1 upgrades."""

from __future__ import annotations

import gzip
import io
import sqlite3
import struct
import time
import zipfile
from pathlib import Path
from unittest.mock import patch

import duckdb
import pytest
from fastapi.testclient import TestClient

from qengine.aws_api import create_aws_app
from qengine.aws_db import SqliteJobStore
from qengine.config import (
    EngineSettings,
    _detect_effective_ram_bytes,
    auto_tune_duckdb_settings,
    parse_memory_limit_bytes,
)
from qengine.executor import run_execute_job
from qengine.models import InputManifestFile
from qengine.pii import duckdb_luhn_sql_expr, is_valid_luhn
from qengine.planner_client import build_deterministic_recipe
from qengine.profiler import run_pass1_profile
from qengine.storage import (
    DuckDBSession,
    LocalStorageBackend,
    _locate_zip_cd_range,
    _parse_zip_central_directory_bytes,
    _validate_zip_entries,
    extract_zip_member_streaming,
    inspect_zip_local,
)


def _wait_status(client: TestClient, job_id: str, headers: dict[str, str], target: set[str], timeout_s: float = 25.0) -> dict:
    deadline = time.monotonic() + timeout_s
    last: dict = {}
    while time.monotonic() < deadline:
        r = client.get(f"/api/jobs/{job_id}", headers=headers)
        assert r.status_code == 200, r.text
        last = r.json()
        if last["job"]["status"] in target:
            return last
        time.sleep(0.1)
    raise AssertionError(f"Timed out waiting for {target}; last={last.get('job', {}).get('status')}: {last.get('job', {}).get('errorMessage')}")


def test_auto_tune_duckdb_settings_and_cgroup_fallbacks(tmp_path: Path) -> None:
    mib = 1024 * 1024
    gib = 1024 * mib

    # 768 MiB container -> fixed 320 MiB OS reserve => 448 MB (NOT 537 MB / 70%)
    t768 = auto_tune_duckdb_settings(tmp_path, ram_override_bytes=768 * mib, disk_free_override_bytes=12 * gib, cpu_count_override=2)
    assert t768.memory_limit == "448MB"
    assert t768.memory_limit_bytes == 448 * mib
    assert t768.single_thread_copy is True
    assert t768.row_group_size_bytes == "16MB"
    assert t768.threads == 2

    # 14.5 GiB container -> 75% (10.875 GiB -> floored safely to 10GB), multi-thread enabled
    t14 = auto_tune_duckdb_settings(tmp_path, ram_override_bytes=int(14.5 * gib), disk_free_override_bytes=100 * gib, cpu_count_override=4)
    assert t14.memory_limit_bytes == min(int(14.5 * gib * 0.75), int(14.5 * gib) - 320 * mib)
    assert t14.memory_limit == "10GB"
    assert t14.single_thread_copy is False
    assert t14.row_group_size_bytes == "64MB"
    assert t14.threads == 4

    # 60 GiB Batch Spot container -> 45GB, 128MB row groups
    t60 = auto_tune_duckdb_settings(tmp_path, ram_override_bytes=60 * gib, disk_free_override_bytes=400 * gib, cpu_count_override=8)
    assert t60.memory_limit == "45GB"
    assert t60.single_thread_copy is False
    assert t60.row_group_size_bytes == "128MB"
    assert t60.s3_multipart_chunk_bytes == 128 * mib
    assert t60.s3_upload_concurrency == 8

    assert parse_memory_limit_bytes("448MB") == 448 * 1_000_000
    assert parse_memory_limit_bytes("2GiB") == 2 * gib

    # cgroup v2 "max" and cgroup v1 sentinel values fall back cleanly to host RAM.
    fake_host = 16 * gib
    orig_is_file = Path.is_file
    orig_read_text = Path.read_text

    def _fake_is_file(self: Path) -> bool:
        if str(self).replace("\\", "/") in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
            return True
        return orig_is_file(self)

    def _fake_read_text(self: Path, *args, **kwargs) -> str:
        s = str(self).replace("\\", "/")
        if s == "/sys/fs/cgroup/memory.max":
            return "max\n"
        if s == "/sys/fs/cgroup/memory/memory.limit_in_bytes":
            return f"{1 << 60}\n"
        return orig_read_text(self, *args, **kwargs)

    with (
        patch("qengine.config._read_host_ram_bytes", return_value=fake_host),
        patch.object(Path, "is_file", _fake_is_file),
        patch.object(Path, "read_text", _fake_read_text),
    ):
        assert _detect_effective_ram_bytes() == fake_host


def test_luhn_sql_matches_python_and_pii_type_guards(tmp_path: Path) -> None:
    samples = [
        ("4111111111111111", True),
        ("4242424242424242", True),
        ("4111111111111112", False),
        ("4010891000000000", False),  # Luhn false
        ("378282246310005", True),  # 15-digit Amex valid
        ("378282246310006", False),
        ("123456789012", False),  # too short
        ("12345678901234567890", False),  # too long
    ]
    conn = duckdb.connect(":memory:")
    for val, expected in samples:
        assert is_valid_luhn(val) is expected
        row = conn.execute(
            f"WITH t(v) AS (VALUES (?)) SELECT ({duckdb_luhn_sql_expr('v')}) FROM t",
            [val],
        ).fetchone()
        assert bool(row[0]) is expected, f"SQL Luhn mismatch for {val}"
    conn.close()

    # Build Parquet with native DOUBLE GPS coordinates, native BIGINT valid/invalid CC,
    # BIGINT phone (named + negative), and long prose with 1 rare phone number.
    storage_dir = tmp_path / "store"
    raw_dir = storage_dir / "raw" / "j_pii"
    raw_dir.mkdir(parents=True, exist_ok=True)
    pq_path = raw_dir / "pii.parquet"

    c = duckdb.connect(":memory:")
    c.execute(
        f"""
        COPY (
            SELECT
                i AS row_id,
                (40.1089100000000012 + (i % 7) * 0.000123456789)::DOUBLE AS start_lat,
                (0.6011234567890123 + (i % 5) * 0.0001)::DOUBLE AS distance_mi,
                CASE WHEN i % 2 = 0 THEN 4111111111111111::BIGINT ELSE 4242424242424242::BIGINT END AS billing_ref,
                (4111111111111112::BIGINT) AS fake_ref,
                (4155551234::BIGINT) AS contact_phone,
                (-4155551234::BIGINT) AS neg_metric,
                CASE
                    WHEN i = 1 THEN repeat('Long roadway incident narrative text ', 5) || ' call 415-555-0199 now.'
                    ELSE repeat('Standard roadway incident narrative without personal details ', 4) || CAST(i AS VARCHAR)
                END AS description,
                CASE i % 3 WHEN 0 THEN 'CA' WHEN 1 THEN 'TX' ELSE 'NY' END AS state,
                CASE WHEN i = 0 THEN 'Los Angeles' WHEN i % 3 = 0 THEN 'los angeles' WHEN i % 3 = 1 THEN 'travis' ELSE 'kings' END AS county,
                '94107' AS zip_code
            FROM range(100) t(i)
        ) TO '{pq_path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)
        """
    )
    c.close()

    settings = EngineSettings(storage_mode="local", local_storage_dir=str(storage_dir), duckdb_temp_dir=str(tmp_path / "spill"), pii_hash_salt_secret="x" * 64)
    storage = LocalStorageBackend(storage_dir)
    mf = [
        InputManifestFile(
            file_id="f1",
            relative_path="pii.parquet",
            file_name="pii.parquet",
            file_format="parquet",
            size_bytes=pq_path.stat().st_size,
            object_key="raw/j_pii/pii.parquet",
        )
    ]
    with DuckDBSession(settings, storage, job_id="j_pii") as sess:
        fp = run_pass1_profile(sess.conn, storage, job_id="j_pii", files=mf, temp_dir=sess.temp_dir)
    by_col = {col.name: col for col in fp.columns}

    assert by_col["start_lat"].pii_signals == []
    assert by_col["distance_mi"].pii_signals == []
    assert by_col["fake_ref"].pii_signals == []
    assert by_col["neg_metric"].pii_signals == []
    assert by_col["description"].pii_signals == []
    assert any(s.pii_type == "credit_card" for s in by_col["billing_ref"].pii_signals)
    assert any(s.pii_type == "phone" for s in by_col["contact_phone"].pii_signals)

    # Short uppercase code preservation + county title-casing + privacy-safe shape patterns.
    assert by_col["state"].is_short_upper_code is True
    assert by_col["zip_code"].shape_patterns
    assert all(sp.count >= 5 and set(sp.pattern) <= {"A", "a", "9", "-", " ", "/", ".", "_", "#"} for sp in by_col["zip_code"].shape_patterns)
    assert all("94107" not in sp.pattern for sp in by_col["zip_code"].shape_patterns)

    recipe = build_deterministic_recipe(fp)
    case_rules = {r.column: r.case_mode for r in recipe.rules if r.op == "standardize_case"}
    assert "state" not in case_rules
    assert case_rules.get("county") == "title"


def test_bucketed_dedup_exact_and_mode_sample_under_256mb(tmp_path: Path) -> None:
    storage_dir = tmp_path / "store"
    raw_dir = storage_dir / "raw" / "j_bkt"
    raw_dir.mkdir(parents=True, exist_ok=True)
    pq_path = raw_dir / "dups.parquet"

    # 270,000 rows (> 250k triggers both K=8 sequential bucketed dedup AND >250k MODE() sampling).
    # First 200k rows are unique; rows 200k..269999 are exact duplicates of rows 0..69999,
    # with NULLs across multiple columns.
    c = duckdb.connect(":memory:")
    c.execute(
        f"""
        COPY (
            SELECT
                (i % 200000)::BIGINT AS id,
                CASE WHEN (i % 200000) % 10 = 0 THEN NULL WHEN (i % 200000) % 3 = 0 THEN 'East' ELSE 'West' END AS region,
                CASE WHEN (i % 200000) % 20 = 0 THEN NULL ELSE (((i % 200000) % 50) * 1.5)::DOUBLE END AS score,
                CASE WHEN (i % 200000) % 5000 = 0 THEN 9999.0 ELSE (((i % 200000) % 40) + 10.0)::DOUBLE END AS metric,
                CASE WHEN (i % 200000) % 15 = 0 THEN NULL ELSE 'Day' END AS day_night
            FROM range(270000) t(i)
        ) TO '{pq_path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)
        """
    )
    expected_distinct = int(c.execute(f"SELECT COUNT(*) FROM (SELECT DISTINCT * FROM read_parquet('{pq_path.as_posix()}'))").fetchone()[0])
    assert expected_distinct == 200_000
    c.close()

    # Also test a multi-row dataset where `id` repeats with DIFFERENT non-key attributes,
    # verifying K=8 bucketed exact dedup does NOT collapse distinct rows sharing an id.
    non_key_pq = raw_dir / "dups_nonkey.parquet"
    c2 = duckdb.connect(":memory:")
    c2.execute(
        f"""
        COPY (
            SELECT
                (i % 200000)::BIGINT AS id,
                CASE WHEN i % 10 = 0 THEN NULL WHEN i % 3 = 0 THEN 'East' ELSE 'West' END AS region,
                CASE WHEN i % 20 = 0 THEN NULL ELSE ((i % 50) * 1.5)::DOUBLE END AS score
            FROM range(270000) t(i)
        ) TO '{non_key_pq.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)
        """
    )
    non_key_expected = int(c2.execute(f"SELECT COUNT(*) FROM (SELECT DISTINCT * FROM read_parquet('{non_key_pq.as_posix()}'))").fetchone()[0])
    c2.close()

    settings = EngineSettings(
        storage_mode="local",
        local_storage_dir=str(storage_dir),
        duckdb_temp_dir=str(tmp_path / "spill"),
        duckdb_memory_limit="256MB",
        duckdb_threads=1,
        single_thread_copy=True,
        duckdb_row_group_size=50_000,
        duckdb_row_group_size_bytes="16MB",
        pii_hash_salt_secret="b" * 64,
    )
    storage = LocalStorageBackend(storage_dir)
    mf = [
        InputManifestFile(
            file_id="f1",
            relative_path="dups.parquet",
            file_name="dups.parquet",
            file_format="parquet",
            size_bytes=pq_path.stat().st_size,
            object_key="raw/j_bkt/dups.parquet",
        )
    ]
    with DuckDBSession(settings, storage, job_id="j_bkt") as sess:
        fp = run_pass1_profile(
            sess.conn, storage, job_id="j_bkt", files=mf, temp_dir=sess.temp_dir,
            single_thread=True, row_group_size=50_000, row_group_size_bytes="16MB",
        )
    assert fp.is_sampled is True

    # Build deterministic recipe (ensuring dedup, zero-copy IQR, and mode/median imputes all run).
    recipe = build_deterministic_recipe(fp)
    out_dir = tmp_path / "out"
    res = run_execute_job(
        settings,
        storage,
        job_id="j_bkt",
        dataset_name="bucketed_test",
        files=mf,
        recipe=recipe,
        fingerprint=fp,
        planner_source="deterministic_fallback",
        output_prefix="clean/j_bkt",
        artifact_prefix="artifacts/j_bkt",
        local_output_dir=out_dir,
    )
    assert res.audit.metrics.rows_output == expected_distinct
    assert res.audit.metrics.rows_deduplicated == 270_000 - expected_distinct
    assert all(g.passed for g in res.audit.quality_gates)

    # Verify exact K=8 bucketed dedup alone preserves distinct rows with same id but different values.
    from qengine.executor import _execute_step
    from qengine.compiler import CompiledStep
    from qengine.models import DropExactDuplicatesRule
    with DuckDBSession(settings, storage, job_id="j_bkt_nk") as sess:
        sess.conn.execute(f"CREATE OR REPLACE TEMP VIEW _nk_src AS SELECT * FROM read_parquet('{non_key_pq.as_posix()}')")
        step = CompiledStep(
            step_index=0,
            target_column=None,
            rule=DropExactDuplicatesRule(id="r_dedup", category="deduplication", rationale="test bucketed exact"),
            kind="dedup_exact",
        )
        ok, err, aff, out_rows, _, _, spills = _execute_step(
            sess.conn, step, "_nk_src", "_nk_out", 270_000,
            use_single_thread=True, row_group_size=50_000, row_group_size_bytes="16MB", spill_dir=sess.temp_dir,
        )
        assert ok is True and err is None
        assert len(spills) == 8
        assert out_rows == non_key_expected
        assert aff == 270_000 - non_key_expected


def test_sqlite_legacy_schema_auto_migration_creates_backup(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE jobs (
          id TEXT PRIMARY KEY,
          token_hash TEXT NOT NULL,
          dataset_name TEXT NOT NULL,
          mode TEXT NOT NULL,
          status TEXT NOT NULL,
          stage_progress INTEGER NOT NULL DEFAULT 0,
          total_files INTEGER NOT NULL,
          total_bytes INTEGER NOT NULL,
          uploaded_files INTEGER NOT NULL DEFAULT 0,
          uploaded_bytes INTEGER NOT NULL DEFAULT 0,
          quality_score_before REAL,
          quality_score_after REAL,
          anomalies_caught INTEGER NOT NULL DEFAULT 0,
          pii_fields_detected INTEGER NOT NULL DEFAULT 0,
          pii_values_masked INTEGER NOT NULL DEFAULT 0,
          rows_input INTEGER,
          rows_output INTEGER,
          rows_deduplicated INTEGER,
          output_parquet_bytes INTEGER,
          planner_mode TEXT,
          llm_prompt_tokens INTEGER NOT NULL DEFAULT 0,
          llm_completion_tokens INTEGER NOT NULL DEFAULT 0,
          input_manifest_sha256 TEXT,
          recipe_sha256 TEXT,
          output_sha256 TEXT,
          fingerprint_json TEXT,
          recipe_json TEXT,
          audit_json TEXT,
          report_object_key TEXT,
          parquet_manifest_json TEXT,
          error_code TEXT,
          error_message TEXT,
          input_prefix TEXT NOT NULL,
          output_prefix TEXT NOT NULL,
          artifact_prefix TEXT NOT NULL,
          expires_at TEXT NOT NULL,
          created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL
        );
        CREATE TABLE job_files (
          id TEXT PRIMARY KEY,
          job_id TEXT NOT NULL,
          relative_path TEXT NOT NULL,
          file_name TEXT NOT NULL,
          content_type TEXT NOT NULL,
          file_format TEXT NOT NULL CHECK (file_format IN ('csv', 'tsv', 'parquet', 'jsonl', 'json')),
          size_bytes INTEGER NOT NULL,
          part_size_bytes INTEGER NOT NULL,
          total_parts INTEGER NOT NULL,
          object_key TEXT NOT NULL,
          upload_id TEXT,
          upload_mode TEXT NOT NULL CHECK (upload_mode IN ('multipart', 'single', 'local_dev')),
          status TEXT NOT NULL CHECK (status IN ('pending', 'uploading', 'completed', 'aborted', 'failed')),
          uploaded_bytes INTEGER NOT NULL DEFAULT 0,
          etag TEXT,
          client_sha256 TEXT,
          created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL,
          FOREIGN KEY (job_id) REFERENCES jobs(id) ON DELETE CASCADE,
          UNIQUE (job_id, relative_path)
        );
        INSERT INTO jobs (id, token_hash, dataset_name, mode, status, total_files, total_bytes, input_prefix, output_prefix, artifact_prefix, expires_at, created_at, updated_at)
        VALUES ('j_old', 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', 'Legacy', 'auto_apply', 'completed', 1, 100, 'raw/j_old/', 'clean/j_old/', 'artifacts/j_old/', '2099-01-01T00:00:00.000Z', '2026-01-01T00:00:00.000Z', '2026-01-01T00:00:00.000Z');
        INSERT INTO job_files (id, job_id, relative_path, file_name, content_type, file_format, size_bytes, part_size_bytes, total_parts, object_key, upload_mode, status, uploaded_bytes, created_at, updated_at)
        VALUES ('f_old', 'j_old', 'legacy.csv', 'legacy.csv', 'text/csv', 'csv', 100, 100, 1, 'raw/j_old/legacy.csv', 'local_dev', 'completed', 100, '2026-01-01T00:00:00.000Z', '2026-01-01T00:00:00.000Z');
        """
    )
    conn.commit()
    conn.close()

    store = SqliteJobStore(db_path)
    try:
        backups = list(tmp_path.glob("legacy.db.bak.*"))
        assert len(backups) == 1
        assert len(store.list_job_files("j_old")) == 1
        store.register_zip_child_files(
            "j_old",
            "f_old",
            [
                {
                    "id": "f_child_gz",
                    "relativePath": "bundle/part.csv.gz",
                    "fileName": "part.csv.gz",
                    "contentType": "application/gzip",
                    "fileFormat": "gz",
                    "sizeBytes": 50,
                    "objectKey": "raw/j_old/bundle.zip",
                    "uploadMode": "local_dev",
                }
            ],
        )
        files = {r["id"]: r for r in store.list_job_files("j_old")}
        assert "f_child_gz" in files
        assert files["f_child_gz"]["parent_file_id"] == "f_old"
    finally:
        store.close()


def test_zip_security_rules_zip64_and_api_zip_gz_flow(tmp_path: Path) -> None:
    # Bomb ratio (> 100x over 100 MiB)
    with pytest.raises(ValueError, match="ZIP bomb"):
        _validate_zip_entries(1024 * 1024, [("huge.csv", 1024 * 1024, 200 * 1024 * 1024, 8, False, False)])
    # Traversal
    with pytest.raises(ValueError, match="traversal"):
        _validate_zip_entries(100, [("../secret.csv", 10, 20, 8, False, False)])
    # Symlink
    with pytest.raises(ValueError, match="Symbolic links"):
        _validate_zip_entries(100, [("link.csv", 10, 20, 8, False, True)])
    # Nested ZIP
    with pytest.raises(ValueError, match="Nested ZIP"):
        _validate_zip_entries(100, [("inner/sub.zip", 10, 20, 8, False, False)])
    # Encrypted
    with pytest.raises(ValueError, match="Encrypted"):
        _validate_zip_entries(100, [("locked.csv", 10, 20, 8, True, False)])
    # Unsupported compression method (Deflate64 = 9)
    with pytest.raises(ValueError, match="Unsupported ZIP compression method"):
        _validate_zip_entries(100, [("data.csv", 10, 20, 9, False, False)])

    # __MACOSX & .DS_Store ignored while keeping CSV
    ok_res = _validate_zip_entries(
        100,
        [
            ("__MACOSX/._a.csv", 10, 10, 8, False, False),
            (".DS_Store", 10, 10, 8, False, False),
            ("folder/a.csv", 50, 200, 8, False, False),
        ],
    )
    assert [e.relative_path for e in ok_res.entries] == ["folder/a.csv"]

    # ZIP64 EOCD & Central Directory extra field 0x0001 parsing
    fname = b"big.csv"
    uncomp64 = 5 * 1024**3
    comp64 = 1 * 1024**3
    extra = struct.pack("<HHQQ", 0x0001, 16, uncomp64, comp64)
    cd = (
        struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, 45, 45, 0x800, 8, 0, 0, 0, 0xFFFFFFFF, 0xFFFFFFFF, len(fname), len(extra), 0, 0, 0, 0, 0)
        + fname
        + extra
    )
    zip64_eocd = struct.pack("<IQHHIIQQQQ", 0x06064B50, 44, 45, 45, 0, 0, 1, 1, len(cd), 1234)
    zip64_loc_placeholder = struct.pack("<IIQI", 0x07064B50, 0, 0, 1)
    eocd = struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, 1, 1, 0xFFFFFFFF, 0xFFFFFFFF, 0)
    tail_len = len(zip64_eocd) + len(zip64_loc_placeholder) + len(eocd)
    total_size = 2000
    zip64_eocd_offset = total_size - tail_len
    zip64_loc = struct.pack("<IIQI", 0x07064B50, 0, zip64_eocd_offset, 1)
    tail = zip64_eocd + zip64_loc + eocd
    cd_off, cd_sz = _locate_zip_cd_range(tail, total_size=total_size)
    assert (cd_off, cd_sz) == (1234, len(cd))
    parsed64 = _parse_zip_central_directory_bytes(10 * 1024**3, cd)
    assert parsed64.entries[0].uncompressed_bytes == uncomp64
    assert parsed64.entries[0].compressed_bytes == comp64

    # NotImplementedError codec message on extraction
    bad_zip = tmp_path / "dummy.zip"
    with zipfile.ZipFile(bad_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("a.csv", "id,v\n1,2\n")
    with patch("zipfile.ZipFile.open", side_effect=NotImplementedError("compression type 9")):
        with pytest.raises(ValueError, match="Deflate64"):
            extract_zip_member_streaming(bad_zip, "a.csv", tmp_path / "ext.csv")

    # End-to-end API test: .gz 4.5x admission + multi-file ZIP child DB records + .csv.gz cleaning.
    cfg = EngineSettings(
        environment="development",
        storage_mode="local",
        local_storage_dir=str(tmp_path / "store"),
        sqlite_db_path=str(tmp_path / "q.db"),
        duckdb_temp_dir=str(tmp_path / "spill"),
        pii_hash_salt_secret="z" * 64,
    )
    app = create_aws_app(cfg)
    with TestClient(app) as client:
        # 4.5x .gz multiplier admission test: 10 MB .gz requires 45 MB; 30 MB free -> 507
        with patch("qengine.aws_api.get_spill_disk_status", return_value={"freeBytes": 30 * 1024 * 1024}):
            r507 = client.post(
                "/api/jobs",
                json={
                    "datasetName": "gz_big",
                    "mode": "auto_apply",
                    "files": [{"relativePath": "data.csv.gz", "sizeBytes": 10 * 1024 * 1024, "contentType": "application/gzip"}],
                },
            )
            assert r507.status_code == 507

        # Multi-file ZIP upload -> auto_apply -> child DB rows + completed
        zbuf = io.BytesIO()
        with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("__MACOSX/._junk.csv", "ignore")
            zf.writestr(".DS_Store", "ignore")
            zf.writestr("part1.csv", "id,city,amount\n1,austin,10.5\n2,dallas,N/A\n")
            zf.writestr("part2.tsv", "id\tcity\tamount\n3\tAustin\t20.5\n3\tAustin\t20.5\n")
        zip_bytes = zbuf.getvalue()

        cz = client.post(
            "/api/jobs",
            json={
                "datasetName": "zip_bundle",
                "mode": "auto_apply",
                "files": [{"relativePath": "archive.zip", "sizeBytes": len(zip_bytes), "contentType": "application/zip"}],
            },
        )
        assert cz.status_code == 201, cz.text
        z_job = cz.json()["job"]["id"]
        z_hdr = {"Authorization": f"Bearer {cz.json()['jobToken']}"}
        z_fid = cz.json()["files"][0]["id"]
        assert client.post(f"/api/jobs/{z_job}/uploads/init", json={"fileId": z_fid}, headers=z_hdr).status_code == 200
        assert client.put(f"/api/jobs/{z_job}/uploads/local/{z_fid}/1", content=zip_bytes, headers=z_hdr).status_code == 200
        assert client.post(f"/api/jobs/{z_job}/uploads/complete", json={"fileId": z_fid, "parts": [{"partNumber": 1, "etag": "local"}]}, headers=z_hdr).status_code == 200
        done_z = _wait_status(client, z_job, z_hdr, {"completed", "failed"})
        assert done_z["job"]["status"] == "completed", done_z["job"].get("errorMessage")
        assert done_z["job"]["rowsOutput"] == 3
        child_files = [f for f in done_z["files"] if f.get("parentFileId") == z_fid]
        assert len(child_files) == 2

        # .csv.gz upload -> auto_apply -> completed
        gz_bytes = gzip.compress(b"id,city,amount\n1,seattle,1.5\n2,boston,2.5\n2,boston,2.5\n")
        cg = client.post(
            "/api/jobs",
            json={
                "datasetName": "gz_test",
                "mode": "auto_apply",
                "files": [{"relativePath": "sales.csv.gz", "sizeBytes": len(gz_bytes), "contentType": "application/gzip"}],
            },
        )
        assert cg.status_code == 201, cg.text
        g_job = cg.json()["job"]["id"]
        g_hdr = {"Authorization": f"Bearer {cg.json()['jobToken']}"}
        g_fid = cg.json()["files"][0]["id"]
        assert client.post(f"/api/jobs/{g_job}/uploads/init", json={"fileId": g_fid}, headers=g_hdr).status_code == 200
        assert client.put(f"/api/jobs/{g_job}/uploads/local/{g_fid}/1", content=gz_bytes, headers=g_hdr).status_code == 200
        assert client.post(f"/api/jobs/{g_job}/uploads/complete", json={"fileId": g_fid, "parts": [{"partNumber": 1, "etag": "local"}]}, headers=g_hdr).status_code == 200
        done_g = _wait_status(client, g_job, g_hdr, {"completed", "failed"})
        assert done_g["job"]["status"] == "completed", done_g["job"].get("errorMessage")
        assert done_g["job"]["rowsOutput"] == 2
