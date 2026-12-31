"""Regression tests for reliability bugs caught during full codebase & live dataset audit."""

from __future__ import annotations

import zipfile
from pathlib import Path

import duckdb
import pytest

from qengine.aws_db import SqliteJobStore
from qengine.compiler import compile_recipe
from qengine.config import EngineSettings
from qengine.critic import (
    advise_pre_execution_recipe,
    build_advisor_payload,
    build_critic_payload,
)
from qengine.executor import _execute_step, run_execute_job
from qengine.models import InputManifestFile, RecoverAlgebraicRule
from qengine.planner_client import build_deterministic_recipe
from qengine.profiler import run_pass1_profile
from qengine.storage import DuckDBSession, LocalStorageBackend


def _local_settings(base: Path) -> EngineSettings:
    return EngineSettings(
        storage_mode="local",
        local_storage_dir=str(base / "storage"),
        duckdb_temp_dir=str(base / "spill"),
        duckdb_memory_limit="512MB",
        duckdb_threads=2,
        pii_hash_salt_secret="reliability_salt_0123456789abcdef",
    )


def test_sparse_zero_columns_do_not_trigger_bogus_algebraic_rules(tmp_path: Path) -> None:
    """Columns with mostly 0s (e.g. year * previous_cancellations == babies) must NOT emit multiply invariants."""
    in_dir = tmp_path / "storage"
    in_dir.mkdir(parents=True, exist_ok=True)
    csv_path = in_dir / "hotel_like.csv"
    lines = ["arrival_date_year,previous_cancellations,babies,adults,adr,country"]
    for i in range(120):
        prev_canc = 1 if i == 115 else 0
        babies = 1 if i == 118 else 0
        lines.append(f"2016,{prev_canc},{babies},2,{85.0 + (i % 10)},PRT")
    csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    settings = _local_settings(tmp_path)
    storage = LocalStorageBackend(in_dir)
    files = [
        InputManifestFile(
            file_id="f1",
            relative_path="hotel_like.csv",
            file_format="csv",
            size_bytes=csv_path.stat().st_size,
            object_key="hotel_like.csv",
        )
    ]
    with DuckDBSession(settings, storage, job_id="zero_alg_prof") as sess:
        fp = run_pass1_profile(sess.conn, storage, job_id="job_zero", files=files, temp_dir=sess.temp_dir)
    assert fp.algebraic_invariants == [], (
        f"Expected no bogus zero-product algebraic rules, got: {fp.algebraic_invariants}"
    )


def test_recover_algebraic_threshold_mismatch_returns_seven_values(tmp_path: Path) -> None:
    """_execute_step must return 7 values (never crash unpacking 6 vs 7) when an algebraic rule fails threshold."""
    con = duckdb.connect(":memory:")
    try:
        con.execute("CREATE TEMP TABLE prev_tbl (a DOUBLE, b DOUBLE, c DOUBLE)")
        for i in range(25):
            # Intentionally violate a * b == c on half the rows
            con.execute("INSERT INTO prev_tbl VALUES (?, ?, ?)", [2.0, float(i + 1), 999.0 if i % 2 == 0 else float(2 * (i + 1))])

        settings = _local_settings(tmp_path)
        rule = RecoverAlgebraicRule(
            id="recalg_test",
            category="schema",
            severity="high",
            rationale="Test mismatched invariant safe skip",
            relation="multiply",
            col_a="a",
            col_b="b",
            col_c="c",
            min_match_rate=0.98,
        )
        fake_recipe = {
            "schemaVersion": "1.0",
            "jobId": "test_unpack",
            "summary": "Test recipe with 1 algebraic check",
            "rules": [rule.model_dump(by_alias=True)],
            "outputCompression": "zstd",
            "outputFormat": "parquet",
            "safetyGuarantee": {"containsRawSql": False, "whitelistedOpsOnly": True},
        }
        plan = compile_recipe(fake_recipe, ["a", "b", "c"], pii_salt="salt_1234567890abcdef")
        out = _execute_step(con, plan.steps[0], "prev_tbl", "next_tbl", 25, spill_dir=tmp_path)
        assert len(out) == 7
        applied, reason, affected, next_rows, pii_delta, is_dedup, spills = out
        assert applied is False
        assert reason and "threshold" in reason.lower()
        assert affected == 0 and next_rows == 25 and pii_delta == 0 and is_dedup is False and spills == []
    finally:
        con.close()


def test_duplicate_header_whitespace_and_inf_scaling_binning_safe(tmp_path: Path) -> None:
    """Duplicate trimmed headers and Inf/skewed columns must profile, clean, scale, and bin cleanly."""
    in_dir = tmp_path / "storage"
    in_dir.mkdir(parents=True, exist_ok=True)
    csv_path = in_dir / "messy_cols.csv"
    lines = ["price, price ,qty,note"]
    for i in range(1, 35):
        p_val = "Inf" if i == 5 else f"{10 + i * 2}"
        lines.append(f"{p_val},{i},{i % 4},ok")
    csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    settings = _local_settings(tmp_path)
    storage = LocalStorageBackend(in_dir)
    files = [
        InputManifestFile(
            file_id="f1",
            relative_path="messy_cols.csv",
            file_format="csv",
            size_bytes=csv_path.stat().st_size,
            object_key="messy_cols.csv",
        )
    ]
    with DuckDBSession(settings, storage, job_id="dup_hdr") as sess:
        fp = run_pass1_profile(sess.conn, storage, job_id="job_dup_hdr", files=files, temp_dir=sess.temp_dir)
    recipe = build_deterministic_recipe(fp)
    # Enable optional scale_numeric and bin_numeric rules to test isfinite + quantile dedup guards
    patched_rules = [
        r.model_copy(update={"enabled": True}) if r.op in ("scale_numeric", "bin_numeric") else r
        for r in recipe.rules
    ]
    res = run_execute_job(
        settings,
        storage,
        job_id="job_dup_hdr",
        dataset_name="dup_hdr_test",
        files=files,
        recipe=recipe.model_copy(update={"rules": patched_rules}),
        fingerprint=fp,
        local_output_dir=tmp_path / "out",
    )
    assert res.audit.metrics.rows_output == 34
    assert all(g.passed for g in res.audit.quality_gates)


def test_advisor_and_critic_budget_keeps_priority_late_rules() -> None:
    """Budget trimming must prioritize risky/late rules instead of slicing rules[:50]."""
    cols = [{"name": f"col_{i}", "inferredType": "VARCHAR", "nullRate": 0.0, "disguisedNullCount": 0, "distinctEstimate": 5, "piiSignals": []} for i in range(60)]
    fp_dict = {"unifiedRowCount": 1000, "unifiedColumnCount": 60, "columns": cols, "fileSummaries": [], "schemaDrift": []}
    rules = [
        {
            "id": f"trim_{i:03d}",
            "op": "trim_whitespace",
            "column": f"col_{i}",
            "enabled": True,
            "category": "hygiene",
            "rationale": "x" * 180,
        }
        for i in range(60)
    ]
    rules.append(
        {
            "id": "recalg_099",
            "op": "recover_algebraic",
            "column": "col_1",
            "enabled": True,
            "category": "schema",
            "rationale": "late algebraic rule that must stay visible",
        }
    )
    rules.append(
        {
            "id": "dedupkey_100",
            "op": "deduplicate_by_keys",
            "column": "col_0",
            "enabled": True,
            "category": "deduplication",
            "rationale": "late dedup key rule",
        }
    )
    adv_payload = build_advisor_payload(fp_dict, {"jobId": "j1", "rules": rules}, max_bytes=3500)
    seen_adv_ids = {r["id"] for r in adv_payload["baselineRules"]}
    assert "recalg_099" in seen_adv_ids
    assert "dedupkey_100" in seen_adv_ids

    rep_dict = {
        "metrics": {},
        "columnDiffs": [],
        "qualityGates": [],
        "appliedRules": [
            {"ruleId": r["id"], "op": r["op"], "column": r["column"], "applied": True, "rowsAffected": 1, "rationale": r["rationale"]}
            for r in rules
        ],
    }
    crit_payload = build_critic_payload(fp_dict, rep_dict, max_bytes=3500)
    seen_crit_ids = {r["ruleId"] for r in crit_payload["appliedRules"]}
    assert "recalg_099" in seen_crit_ids
    assert "dedupkey_100" in seen_crit_ids


def test_compile_constant_impute_rejects_string_on_numeric_and_maps_renamed_col() -> None:
    """Compiler rejects non-numeric constant fill on typed BIGINT/DOUBLE and resolves pre-rename col names."""
    recipe = {
        "schemaVersion": "1.0",
        "jobId": "job_cmp",
        "summary": "Test recipe compiler guards",
        "rules": [
            {"id": "ren_1", "op": "rename_column", "column": "Alert Status", "newName": "alert_status", "category": "structural", "severity": "low", "enabled": True, "rationale": "snake"},
            {"id": "cast_1", "op": "cast_type", "column": "amount", "targetType": "DOUBLE", "category": "schema", "severity": "medium", "enabled": True, "rationale": "double"},
            {"id": "dedup_1", "op": "drop_exact_duplicates", "columns": [], "category": "deduplication", "severity": "low", "enabled": True, "rationale": "dedup"},
        ],
        "outputCompression": "zstd",
        "outputFormat": "parquet",
        "safetyGuarantee": {"containsRawSql": False, "whitelistedOpsOnly": True},
    }
    plan = compile_recipe(
        recipe,
        ["Alert Status", "amount"],
        pii_salt="salt_1234567890abcdef",
        column_null_rates={"Alert Status": 0.8, "alert_status": 0.8, "amount": 0.2},
        add_rules=[
            {"op": "impute_missing", "column": "Alert Status", "strategy": "constant", "constantValue": "none"},
            {"op": "impute_missing", "column": "amount", "strategy": "constant", "constantValue": "none"},
        ],
    )
    assert any("Added impute_missing on alert_status" in p for p in plan.applied_patches)
    assert any("non-numeric constant fill" in r.lower() for r in plan.rejected_patches)


def test_sqlite_startup_fails_interrupted_ec2_jobs_only(tmp_path: Path) -> None:
    """Server restart cleanup fails orphaned active EC2 jobs while leaving AWS Batch jobs untouched."""
    store = SqliteJobStore(tmp_path / "jobs.db")
    try:
        store.create_job_with_files(
            job_id="ec2_interrupted",
            token_hash="h1",
            dataset_name="d1",
            mode="auto_apply",
            total_files=1,
            total_bytes=100,
            input_prefix="raw/ec2/",
            output_prefix="clean/ec2/",
            artifact_prefix="artifacts/ec2/",
            expires_at="2099-01-01T00:00:00Z",
            now="2026-12-31T00:00:00Z",
            files=[],
        )
        store.update_job_progress("ec2_interrupted", status="cleaning", stage_progress=60)

        store.create_job_with_files(
            job_id="batch_running",
            token_hash="h2",
            dataset_name="d2",
            mode="auto_apply",
            total_files=1,
            total_bytes=2_000_000_000,
            input_prefix="raw/batch/",
            output_prefix="clean/batch/",
            artifact_prefix="artifacts/batch/",
            expires_at="2099-01-01T00:00:00Z",
            now="2026-12-31T00:00:00Z",
            files=[],
        )
        store.update_job_progress("batch_running", status="cleaning", stage_progress=45)
        store.append_event("batch_running", "cleaning", "info", "Dispatched cleaning execution to AWS Batch Spot (batch-123).")

        cleaned_cnt = store.fail_interrupted_active_jobs()
        assert cleaned_cnt == 1
        assert store.get_job_row("ec2_interrupted")["status"] == "failed"
        assert store.get_job_row("ec2_interrupted")["error_code"] == "SERVER_RESTARTED"
        assert store.get_job_row("batch_running")["status"] == "cleaning"
    finally:
        store.close()
