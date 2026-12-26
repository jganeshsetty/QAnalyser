"""End-to-end 5-phase dirty CSV (Cafe Sales style) cleaning & ZIP bundle tests."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import duckdb

from qengine.config import EngineSettings
from qengine.executor import run_execute_job
from qengine.lineage import sha256_file_streaming
from qengine.models import ComplianceAuditReport, InputManifestFile
from qengine.pii import PII_PATTERNS
from qengine.planner_client import build_deterministic_recipe
from qengine.profiler import run_pass1_profile
from qengine.storage import DuckDBSession, LocalStorageBackend


def _write_dirty_cafe_csv(path: Path) -> None:
    rows = [
        "Unnamed: 0,Order ID,Price ($),2024 Qty,Age,Transaction Date,City,Email,Phone,Updated At,Category",
        # Blank spacer rows
        ",,,,,,,,,,",
        ",,,,,,,,,,",
        # Normal & messy rows
        ",TXN-1001,$12.50,2,28,2025-01-10,New  York,alice@cafe.example,+1-555-010-1001,2025-01-10,Coffee",
        ",TXN-1002,€9.00,1,34,15-Jan-2025,new-york,bob@cafe.example,555-010-1002,2025-01-15,Tea",
        ",TXN-1003,(4.50),3,41,01/20/2025,NEW YORK,carol@cafe.example,555-010-1003,2025-01-20,Coffee",
        ",TXN-1004,ERROR,1,150,2025-01-21,Boston,dave@cafe.example,555-010-1004,2025-01-21,Pastry",
        ",TXN-1005,UNKNOWN,2,25,2025-01-22,boston,eve@cafe.example,555-010-1005,2025-01-22,Tea",
        ",TXN-1006,#N/A,4,31,2025-01-23,  Boston ,frank@cafe.example,555-010-1006,2025-01-23,Coffee",
        ",TXN-1007,N/A,2,29,2025-01-24,New York,grace@cafe.example,555-010-1007,2025-01-24,ERROR",
        ",TXN-1008,-,1,38,2025-01-25,new york,heidi@cafe.example,555-010-1008,2025-01-25,   ",
        ",TXN-1009,,3,33,2025-01-26,Chicago,ivan@cafe.example,555-010-1009,2025-01-26,Pastry",
        ",TXN-1010,   ,2,27,2025-01-27,chicago,judy@cafe.example,555-010-1010,2025-01-27,Coffee",
        ",TXN-1011,15.00,1,45,2025-01-28,New  York,ken@cafe.example,555-010-1011,2025-01-28,Coffee",
        ",TXN-1012,14.25,2,36,2025-01-29,New York,lisa@cafe.example,555-010-1012,2025-01-29,Tea",
        ",TXN-1013,13.75,1,30,2025-01-30,Boston,mike@cafe.example,555-010-1013,2025-01-30,Coffee",
        ",TXN-1014,11.50,2,26,2025-01-31,Chicago,nina@cafe.example,555-010-1014,2025-01-31,Pastry",
        ",TXN-1015,16.00,3,39,2025-02-01,New York,omar@cafe.example,555-010-1015,2025-02-01,Coffee",
        ",TXN-1016,12.00,1,32,2025-02-02,Boston,paul@cafe.example,555-010-1016,2025-02-02,Tea",
        ",TXN-1017,99999.00,2,28,2025-02-03,New York,quinn@cafe.example,555-010-1017,2025-02-03,Coffee",
        ",TXN-1018,-5.00,2,35,2025-02-04,Boston,rita@cafe.example,555-010-1018,2025-02-04,Tea",
        # Exact duplicate of TXN-1011
        ",TXN-1011,15.00,1,45,2025-01-28,New  York,ken@cafe.example,555-010-1011,2025-01-28,Coffee",
        # PK duplicate of TXN-1012 with later timestamp & updated price
        ",TXN-1012,18.50,2,36,2025-01-29,New York,lisa@cafe.example,555-010-1012,2025-02-10,Tea",
    ]
    # Write with UTF-8 BOM to verify BOM stripping.
    path.write_text("\ufeff" + "\n".join(rows) + "\n", encoding="utf-8")


def test_cafe_sales_5_phase_pipeline_and_zip_bundle(tmp_path: Path) -> None:
    input_dir = tmp_path / "input"
    output_dir = tmp_path / "output"
    temp_dir = tmp_path / "spill"
    input_dir.mkdir(parents=True, exist_ok=True)
    csv_path = input_dir / "dirty_cafe_sales.csv"
    _write_dirty_cafe_csv(csv_path)

    files = [
        InputManifestFile(
            file_id="f_cafe",
            relative_path="dirty_cafe_sales.csv",
            file_format="csv",
            size_bytes=csv_path.stat().st_size,
            object_key="dirty_cafe_sales.csv",
            client_sha256=sha256_file_streaming(csv_path),
        )
    ]
    settings = EngineSettings(
        storage_mode="local",
        local_storage_dir=str(input_dir),
        duckdb_temp_dir=str(temp_dir),
        duckdb_memory_limit="512MB",
        duckdb_threads=2,
        pii_hash_salt_secret="cafe_test_secret_salt",
    )
    storage = LocalStorageBackend(input_dir)

    # Phase 1: Profile
    with DuckDBSession(settings, storage, job_id="cafe_prof") as session:
        fp = run_pass1_profile(
            session.conn,
            storage,
            job_id="job_cafe_001",
            files=files,
            max_fingerprint_bytes=48_000,
        )

    assert fp.empty_row_count == 2
    assert fp.exact_duplicate_row_count >= 1
    assert fp.pii_column_count >= 2

    # Privacy invariant: zero raw email/city/token cell literals leaked into fingerprint JSON.
    fp_json = fp.model_dump_json(by_alias=True)
    for forbidden_literal in (
        "alice@cafe.example",
        "bob@cafe.example",
        "+1-555-010-1001",
        "TXN-1001",
        "New  York",
        "new-york",
    ):
        assert forbidden_literal not in fp_json

    col_map = {c.name: c for c in fp.columns}
    # UTF-8 BOM stripped cleanly on first column.
    assert "Unnamed: 0" in col_map
    assert col_map["Unnamed: 0"].is_empty_or_junk is True
    assert col_map["Order ID"].is_key_candidate is True
    assert col_map["Price ($)"].domain_invalid_count >= 2  # (4.50) and -5.00
    assert col_map["Age"].domain_invalid_count >= 1  # 150
    assert col_map["City"].clusterable_variant_count >= 1
    assert len(col_map["Price ($)"].histogram_bins) >= 1

    # Planner recommendations
    recipe = build_deterministic_recipe(fp)
    ops_by_enabled = [(r.op, r.enabled) for r in recipe.rules]
    assert ("drop_empty_rows", True) in ops_by_enabled
    assert ("drop_column", True) in ops_by_enabled
    assert ("rename_column", True) in ops_by_enabled
    assert ("normalize_disguised_nulls", True) in ops_by_enabled
    assert ("impute_missing", True) in ops_by_enabled
    assert ("resolve_invalid_values", True) in ops_by_enabled
    assert ("cluster_categories_key_collision", True) in ops_by_enabled
    assert ("mask_pii", True) in ops_by_enabled
    assert ("drop_exact_duplicates", True) in ops_by_enabled
    assert ("deduplicate_by_keys", True) in ops_by_enabled

    # Phase 4 ML prep must exist (when eligible columns exist) and be OFF by default.
    phase4_rules = [r for r in recipe.rules if r.category == "ml_prep"]
    assert phase4_rules, "Expected Phase 4 opt-in ML prep rules"
    assert all(not r.enabled for r in phase4_rules)

    # Run default (BI-ready) cleaning pipeline + bundle export
    res = run_execute_job(
        settings,
        storage,
        job_id="job_cafe_001",
        dataset_name="Dirty Cafe Sales",
        files=files,
        recipe=recipe,
        fingerprint=fp,
        planner_source="deterministic_fallback",
        local_output_dir=output_dir,
    )

    assert len(res.output_paths) == 1
    assert res.csv_path is not None and res.csv_path.is_file()
    assert res.bundle_path is not None and res.bundle_path.is_file()
    assert res.report_path is not None and res.report_path.is_file()

    audit = ComplianceAuditReport.model_validate_json(res.report_path.read_text(encoding="utf-8"))
    assert audit.csv_file is not None
    assert audit.bundle_file is not None
    assert audit.bundle_file.contains_csv is True
    assert len(audit.column_diffs) >= 5
    assert audit.metrics.quality_score_after > audit.metrics.quality_score_before
    assert all(g.passed for g in audit.quality_gates), (
        f"Failed gates: {[g.model_dump() for g in audit.quality_gates if not g.passed]}"
    )

    # Verify Parquet & CSV outputs via DuckDB
    pq_sql = res.output_paths[0].as_posix().replace("'", "''")
    csv_sql = res.csv_path.as_posix().replace("'", "''")
    con = duckdb.connect(":memory:")
    try:
        cols_after = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{pq_sql}')").fetchall()]
        assert "unnamed_0" not in cols_after
        assert "order_id" in cols_after
        assert "price" in cols_after or any(c.startswith("price") for c in cols_after)
        assert "col_2024_qty" in cols_after

        price_col = "price" if "price" in cols_after else [c for c in cols_after if c.startswith("price")][0]

        pq_count = con.execute(f"SELECT COUNT(*) FROM read_parquet('{pq_sql}')").fetchone()[0]
        csv_count = con.execute(f"SELECT COUNT(*) FROM read_csv_auto('{csv_sql}')").fetchone()[0]
        # 20 valid raw rows minus 1 exact dup (TXN-1011) minus 1 PK dup (TXN-1012) = 18
        assert pq_count == 18
        assert csv_count == 18

        # Latest TXN-1012 row kept (order_by updated_at, keep=last -> price 18.50)
        txn_1012_price = con.execute(
            f"SELECT \"{price_col}\" FROM read_parquet('{pq_sql}') WHERE order_id = 'TXN-1012'"
        ).fetchone()
        assert txn_1012_price is not None and abs(float(txn_1012_price[0]) - 18.50) < 0.01

        # Zero negative prices, valid extreme 99999 preserved & outlier-flagged, >15%-missing prices kept NULL (not fabricated)
        neg_prices = con.execute(
            f"SELECT COUNT(*) FROM read_parquet('{pq_sql}') WHERE \"{price_col}\" < 0"
        ).fetchone()[0]
        assert neg_prices == 0
        extreme_kept = con.execute(
            f"SELECT COUNT(*) FROM read_parquet('{pq_sql}') WHERE \"{price_col}\" = 99999.0"
        ).fetchone()[0]
        assert extreme_kept == 1
        assert any(r.op == "flag_outliers_iqr" and r.applied for r in audit.applied_rules)

        bad_ages = con.execute(
            f"SELECT COUNT(*) FROM read_parquet('{pq_sql}') WHERE age IS NULL OR age < 0 OR age > 120"
        ).fetchone()[0]
        assert bad_ages == 0

        # City variants collapsed into consistent canonical buckets
        distinct_cities = con.execute(
            f"SELECT COUNT(DISTINCT city) FROM read_parquet('{pq_sql}')"
        ).fetchone()[0]
        assert distinct_cities <= 3

        # Zero raw PII leaked
        for pii_col, pii_kind in (("email", "email"), ("phone", "phone")):
            hits = con.execute(
                f"SELECT COUNT(*) FROM read_parquet('{pq_sql}') WHERE \"{pii_col}\" IS NOT NULL AND regexp_matches(CAST(\"{pii_col}\" AS VARCHAR), ?)",
                [PII_PATTERNS[pii_kind]],
            ).fetchone()[0]
            assert hits == 0
    finally:
        con.close()

    # Verify ZIP bundle contents and SHA-256 manifest integrity
    extract_dir = tmp_path / "extracted_bundle"
    with zipfile.ZipFile(res.bundle_path, "r") as zf:
        names = set(zf.namelist())
        roots = {n.split("/", 1)[0] for n in names if "/" in n}
        assert len(roots) == 1, f"Expected single root folder inside ZIP, got {roots}"
        root_prefix = next(iter(roots))
        assert f"{root_prefix}/parquet/cleaned.parquet" in names or any(
            n.startswith(f"{root_prefix}/parquet/") and n.endswith(".parquet") for n in names
        )
        assert f"{root_prefix}/csv/cleaned.csv" in names
        assert f"{root_prefix}/audit-report.json" in names
        assert f"{root_prefix}/README.txt" in names
        assert f"{root_prefix}/MANIFEST_SHA256.txt" in names
        zf.extractall(extract_dir)

    bundle_root = extract_dir / root_prefix
    manifest_lines = [
        line.strip()
        for line in (bundle_root / "MANIFEST_SHA256.txt").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(manifest_lines) >= 3
    for line in manifest_lines:
        expected_sha, rel_name = line.split(None, 1)
        target = bundle_root / rel_name.strip()
        assert target.is_file(), f"Manifest listed missing file: {rel_name}"
        actual_sha = hashlib.sha256(target.read_bytes()).hexdigest()
        assert actual_sha == expected_sha, f"Checksum mismatch for {rel_name}"

    # Verify pre-bundle audit-report.json parses cleanly and has no circular bundleFile self-hash
    inner_audit = ComplianceAuditReport.model_validate_json(
        (bundle_root / "audit-report.json").read_text(encoding="utf-8")
    )
    assert inner_audit.bundle_file is None

    # Opt-in Phase 4 execution test (enable all ML prep rules)
    ml_recipe = recipe.model_copy(deep=True)
    for r in ml_recipe.rules:
        if r.category == "ml_prep":
            r.enabled = True
    ml_res = run_execute_job(
        settings,
        storage,
        job_id="job_cafe_001_ml",
        dataset_name="Dirty Cafe Sales ML",
        files=files,
        recipe=ml_recipe,
        fingerprint=fp,
        planner_source="user_edited",
        local_output_dir=tmp_path / "output_ml",
    )
    con2 = duckdb.connect(":memory:")
    try:
        ml_pq_sql = ml_res.output_paths[0].as_posix().replace("'", "''")
        ml_cols = [r[0] for r in con2.execute(f"DESCRIBE SELECT * FROM read_parquet('{ml_pq_sql}')").fetchall()]
        assert any(c.endswith("_scaled") for c in ml_cols)
        assert any(c.endswith("_bin") for c in ml_cols)
        assert any("_is_" in c for c in ml_cols)
    finally:
        con2.close()
