"""End-to-end stress test over a nested dirty heterogeneous multi-file folder (CSV + TSV + JSONL)."""

from __future__ import annotations

import json
from pathlib import Path

import duckdb

from qengine.config import EngineSettings
from qengine.executor import run_execute_job
from qengine.lineage import (
    compute_input_manifest_sha256,
    compute_lineage_chain_sha256,
    compute_output_sha256,
    compute_recipe_sha256,
    sha256_file_streaming,
)
from qengine.models import (
    ComplianceAuditReport,
    DeduplicateByKeysRule,
    InputManifestFile,
)
from qengine.pii import PII_PATTERNS
from qengine.planner_client import build_deterministic_recipe
from qengine.profiler import run_pass1_profile
from qengine.storage import DuckDBSession, LocalStorageBackend


def _build_dirty_folder(root: Path) -> list[InputManifestFile]:
    (root / "region_east").mkdir(parents=True, exist_ok=True)
    (root / "region_west").mkdir(parents=True, exist_ok=True)
    (root / "archive").mkdir(parents=True, exist_ok=True)

    # 1. CSV file (has duplicate row, whitespace, mixed case, disguised nulls, outliers, PII)
    csv_lines = [
        "order_id,email,phone,ssn,credit_card,api_key,status,order_date,amount",
        "ORD-1001,alice@acme.org,+1-555-010-1001,123-45-6789,4532-0151-1283-0366,sk-projTestKeyValue987654, Active ,2025-01-10,120.50",
        "ORD-1002,bob@acme.org,(555) 010-1002,234-56-7890,4111-1111-1111-1111,AKIAIOSFODNN7EXAMPLE,active,01/12/2025,135.00",
        "ORD-1003,carol@acme.org,555-010-1003,345-67-8901,5500-0000-0000-0004,ghp_1234567890abcdefghij1234,ACTIVE,15-01-2025,N/A",
        "ORD-1004,dave@acme.org,555-010-1004,456-78-9012,4532-0151-1283-0366,sk-projAnotherSecret12345,  pending ,2025/01/18,140.25",
        "ORD-1005,eve@acme.org,555-010-1005,567-89-0123,4111-1111-1111-1111,sk-projExtraSecretKey9999,PENDING,2025-01-20,null",
        "ORD-1006,frank@acme.org,555-010-1006,678-90-1234,5500-0000-0000-0004,AKIAIOSFODNN7EXAMPL2,Active,2025-01-22,128.75",
        "ORD-1007,grace@acme.org,555-010-1007,789-01-2345,4532-0151-1283-0366,sk-projGraceSecretKey1234,closed,2025-01-25,131.00",
        "ORD-1008,heidi@acme.org,555-010-1008,890-12-3456,4111-1111-1111-1111,sk-projHeidiSecretKey1234,CLOSED,2025-01-28,999999.00",
        "ORD-1009,ivan@acme.org,555-010-1009,901-23-4567,5500-0000-0000-0004,sk-projIvanSecretKey12345, active ,2025-02-01,119.50",
        "ORD-1010,judy@acme.org,555-010-1010,111-22-3333,4532-0151-1283-0366,sk-projJudySecretKey12345,UNKNOWN,2025-02-02,-",
        # Exact duplicate of ORD-1001
        "ORD-1001,alice@acme.org,+1-555-010-1001,123-45-6789,4532-0151-1283-0366,sk-projTestKeyValue987654, Active ,2025-01-10,120.50",
    ]
    csv_file = root / "region_east" / "orders_part1.csv"
    csv_file.write_text("\n".join(csv_lines) + "\n", encoding="utf-8")

    # 2. TSV file (extra column `discount_code`, missing `api_key`, type mismatch on `amount` via text values)
    tsv_lines = [
        "order_id\temail\tphone\tssn\tcredit_card\tstatus\torder_date\tamount\tdiscount_code",
        "ORD-2001\tken@acme.org\t555-020-2001\t222-33-4444\t4111-1111-1111-1111\tActive\t02/05/2025\tnot_a_number\tPROMO10",
        "ORD-2002\tlisa@acme.org\t555-020-2002\t333-44-5555\t5500-0000-0000-0004\t pending\t2025-02-06\t142.50\t ",
        "ORD-1002\tbob@acme.org\t(555) 010-1002\t234-56-7890\t4111-1111-1111-1111\tactive\t01/12/2025\t135.00\t",
        "ORD-2003\tmike@acme.org\t555-020-2003\t444-55-6666\t4532-0151-1283-0366\tCLOSED\t07-02-2025\t129.90\tNONE",
    ]
    tsv_file = root / "region_west" / "orders_part2.tsv"
    tsv_file.write_text("\n".join(tsv_lines) + "\n", encoding="utf-8")

    # 3. JSONL file (missing `credit_card`, includes exact duplicate matching csv ORD-1007 once null-aligned)
    jsonl_records = [
        {
            "order_id": "ORD-3001",
            "email": "nina@acme.org",
            "phone": "555-030-3001",
            "ssn": "555-66-7777",
            "api_key": "sk-projNinaSecretKey12345",
            "status": "  active  ",
            "order_date": "2025-02-10",
            "amount": 133.40,
        },
        {
            "order_id": "ORD-3002",
            "email": "omar@acme.org",
            "phone": "555-030-3002",
            "ssn": "666-77-8888",
            "api_key": "sk-projOmarSecretKey12345",
            "status": "Pending",
            "order_date": "2025-02-11",
            "amount": 138.80,
        },
        {
            "order_id": "ORD-3001",
            "email": "nina@acme.org",
            "phone": "555-030-3001",
            "ssn": "555-66-7777",
            "api_key": "sk-projNinaSecretKey12345",
            "status": "  active  ",
            "order_date": "2025-02-10",
            "amount": 133.40,
        },
    ]
    jsonl_file = root / "archive" / "orders_part3.jsonl"
    jsonl_file.write_text(
        "\n".join(json.dumps(r) for r in jsonl_records) + "\n", encoding="utf-8"
    )

    manifest: list[InputManifestFile] = []
    for idx, (path, fmt) in enumerate(
        [(csv_file, "csv"), (tsv_file, "tsv"), (jsonl_file, "jsonl")], start=1
    ):
        rel = path.relative_to(root).as_posix()
        manifest.append(
            InputManifestFile(
                file_id=f"f{idx}",
                relative_path=rel,
                file_format=fmt,  # type: ignore[arg-type]
                size_bytes=path.stat().st_size,
                object_key=rel,
                client_sha256=sha256_file_streaming(path),
            )
        )
    return manifest


def test_full_dirty_multifile_stress_pipeline(tmp_path: Path) -> None:
    input_dir = tmp_path / "dirty_input"
    output_dir = tmp_path / "clean_output"
    temp_dir = tmp_path / "duck_tmp"

    files = _build_dirty_folder(input_dir)
    settings = EngineSettings(
        storage_mode="local",
        local_storage_dir=str(input_dir),
        duckdb_temp_dir=str(temp_dir),
        duckdb_memory_limit="512MB",
        duckdb_threads=2,
        pii_hash_salt_secret="stress_test_salt_value",
    )
    storage = LocalStorageBackend(input_dir)

    # Pass 1: Unified multi-file profiling (0 LLM tokens).
    with DuckDBSession(settings, storage, job_id="stress_prof") as session:
        fp = run_pass1_profile(
            session.conn,
            storage,
            job_id="job_stress_001",
            files=files,
            max_fingerprint_bytes=24_000,
        )

    assert fp.total_files == 3
    assert fp.unified_row_count == 18
    assert fp.exact_duplicate_row_count == 2  # ORD-1001 dup in CSV + ORD-3001 dup in JSONL
    drift_kinds = {d.kind for d in fp.schema_drift}
    assert "missing_column" in drift_kinds or "extra_column" in drift_kinds
    assert "type_mismatch" in drift_kinds
    assert fp.pii_column_count >= 5
    assert fp.total_pii_matches > 30
    assert fp.privacy_guarantee.contains_raw_rows is False
    assert fp.privacy_guarantee.contains_pii_literals is False

    # Pass 2: Deterministic fallback recipe + explicit key dedup across cross-file ORD-1002.
    recipe = build_deterministic_recipe(fp)
    recipe.rules.append(
        DeduplicateByKeysRule(
            id="dedup_order_id",
            category="deduplication",
            severity="high",
            rationale="Ensure one canonical row per order_id across heterogeneous files.",
            keys=["order_id"],
            keep="first",
        )
    )

    # Pass 3 & 4: Execute, write Zstd Parquet, run gates, emit audit report.
    res = run_execute_job(
        settings,
        storage,
        job_id="job_stress_001",
        dataset_name="Stress Dirty Multi-File Orders",
        files=files,
        recipe=recipe,
        fingerprint=fp,
        planner_source="deterministic_fallback",
        local_output_dir=output_dir,
    )

    audit = res.audit
    assert res.report_path is not None and res.report_path.exists()
    # Validate serialized audit-report.json reloads cleanly under strict schema.
    reloaded_audit = ComplianceAuditReport.model_validate_json(
        res.report_path.read_text(encoding="utf-8")
    )
    assert reloaded_audit.lineage.lineage_chain_sha256 == audit.lineage.lineage_chain_sha256

    # Recompute lineage independently and confirm exact cryptographic match.
    expected_in = compute_input_manifest_sha256(files)
    expected_rec = compute_recipe_sha256(recipe)
    expected_out = compute_output_sha256(audit.output_files)
    assert audit.lineage.input_manifest_sha256 == expected_in
    assert audit.lineage.recipe_sha256 == expected_rec
    assert audit.lineage.output_sha256 == expected_out
    assert audit.lineage.lineage_chain_sha256 == compute_lineage_chain_sha256(
        expected_in, expected_rec, expected_out
    )

    # Read output Parquet directly via DuckDB and verify every single invariant!
    assert len(res.output_paths) == 1
    pq_path = res.output_paths[0]
    verify_conn = duckdb.connect(":memory:")
    try:
        pq_sql = pq_path.as_posix().replace("'", "''")
        comps = verify_conn.execute(
            f"SELECT DISTINCT upper(compression) FROM parquet_metadata('{pq_sql}')"
        ).fetchall()
        assert comps and all("ZSTD" in str(r[0]) for r in comps)

        out_rows = verify_conn.execute(f"SELECT COUNT(*) FROM read_parquet('{pq_sql}')").fetchone()
        assert out_rows is not None
        # 18 raw rows - 1 CSV exact dup (ORD-1001) - 1 JSONL exact dup (ORD-3001) - 1 cross-file key dup (ORD-1002) = 15
        assert out_rows[0] == 15
        assert audit.metrics.rows_deduplicated == 3

        # Zero surviving raw PII across all 5 PII columns.
        for col, pii_type in (
            ("email", "email"),
            ("phone", "phone"),
            ("ssn", "ssn"),
            ("credit_card", "credit_card"),
            ("api_key", "api_key"),
        ):
            hits = verify_conn.execute(
                f'SELECT COUNT(*) FROM read_parquet(\'{pq_sql}\') WHERE "{col}" IS NOT NULL AND regexp_matches(CAST("{col}" AS VARCHAR), ?)',
                [PII_PATTERNS[pii_type]],  # type: ignore[index]
            ).fetchone()
            assert hits == (0,), f"Unmasked {pii_type} leaked in output column {col}"

        # Disguised null tokens cleaned in `amount` and `status`.
        bad_status = verify_conn.execute(
            f"SELECT COUNT(*) FROM read_parquet('{pq_sql}') WHERE status IN ('UNKNOWN', ' ', '') OR status <> trim(status) OR status <> lower(status)"
        ).fetchone()
        assert bad_status == (0,)

        # Extreme statistical outlier 999999.00 is preserved (never silently clipped) and flagged.
        max_amt = verify_conn.execute(
            f"SELECT MAX(CAST(amount AS DOUBLE)) FROM read_parquet('{pq_sql}')"
        ).fetchone()
        assert max_amt is not None and max_amt[0] is not None and float(max_amt[0]) == 999999.0
        assert any(r.op == "flag_outliers_iqr" and r.applied for r in audit.applied_rules)
    finally:
        verify_conn.close()

    assert audit.metrics.pii_values_masked > 30
    assert audit.metrics.quality_score_after > audit.metrics.quality_score_before
    assert all(g.passed for g in audit.quality_gates), (
        f"Failed gates: {[g.model_dump() for g in audit.quality_gates if not g.passed]}"
    )
    assert audit.execution.raw_rows_sent_to_llm == 0
    assert audit.storage_policy.auto_delete_hours == 24
    assert audit.storage_policy.egress_cost_usd == 0
