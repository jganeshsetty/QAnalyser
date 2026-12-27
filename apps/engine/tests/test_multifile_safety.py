"""Regression tests for multi-file schema drift, NULL-key deduplication safety, and data-loss gates."""

from __future__ import annotations

from pathlib import Path

import duckdb

from qengine.compiler import compile_recipe
from qengine.config import EngineSettings
from qengine.executor import _verify_quality_gates, run_execute_job
from qengine.models import (
    CleaningRecipe,
    DeduplicateByKeysRule,
    InputManifestFile,
)
from qengine.planner_client import build_deterministic_recipe
from qengine.profiler import run_pass1_profile
from qengine.storage import LocalStorageBackend


def _put_local(store_dir: Path, key: str, data: bytes) -> None:
    target = store_dir / key
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)


def _make_settings(tmp_path: Path) -> EngineSettings:
    return EngineSettings(
        storage_mode="local",
        local_storage_dir=str(tmp_path / "store"),
        duckdb_temp_dir=str(tmp_path / "spill"),
        duckdb_memory_limit="256MB",
        duckdb_threads=2,
        pii_hash_salt_secret="test-salt-secret",
    )


def test_multifile_different_schemas_never_loses_rows_via_null_key_dedup(tmp_path: Path) -> None:
    """Two unrelated tables (one with order_id, one without) must keep ALL rows intact."""
    settings = _make_settings(tmp_path)
    storage = LocalStorageBackend(Path(settings.local_storage_dir))

    orders_csv = tmp_path / "orders.csv"
    orders_lines = ["order_id,amount,category"]
    for i in range(1, 26):
        orders_lines.append(f"ORD-{i},{10.0 + i},Books")
    # Repeat one order_id to represent a legitimate second line item on the same order.
    orders_lines.append("ORD-1,19.5,Stationery")
    orders_csv.write_text("\n".join(orders_lines) + "\n", encoding="utf-8")

    inventory_csv = tmp_path / "inventory.csv"
    inv_lines = ["sku_code,stock,warehouse"]
    for i in range(1, 21):
        inv_lines.append(f"SKU-{i},{100 + i},West")
    inventory_csv.write_text("\n".join(inv_lines) + "\n", encoding="utf-8")

    for p, key in [(orders_csv, "raw/j1/orders.csv"), (inventory_csv, "raw/j1/inventory.csv")]:
        _put_local(Path(settings.local_storage_dir), key, p.read_bytes())

    files = [
        InputManifestFile(
            file_id="f1",
            relative_path="orders.csv",
            file_name="orders.csv",
            file_format="csv",
            size_bytes=orders_csv.stat().st_size,
            object_key="raw/j1/orders.csv",
        ),
        InputManifestFile(
            file_id="f2",
            relative_path="inventory.csv",
            file_name="inventory.csv",
            file_format="csv",
            size_bytes=inventory_csv.stat().st_size,
            object_key="raw/j1/inventory.csv",
        ),
    ]

    conn = duckdb.connect(":memory:")
    try:
        fp = run_pass1_profile(conn, storage, job_id="j1", files=files)
    finally:
        conn.close()

    # Sparse unioned order_id must NOT be flagged as a key candidate or auto-deduped.
    order_prof = next(c for c in fp.columns if c.name == "order_id")
    assert order_prof.is_key_candidate is False

    recipe = build_deterministic_recipe(fp)
    assert all(r.op != "deduplicate_by_keys" for r in recipe.rules)

    # Execute default recipe and confirm ALL 46 rows (26 orders + 20 inventory) survive!
    result = run_execute_job(
        settings,
        storage,
        job_id="j1",
        dataset_name="multi_table_test",
        files=files,
        recipe=recipe,
        fingerprint=fp,
    )
    assert result.audit.metrics.rows_input == 46
    assert result.audit.metrics.rows_output == 46
    empty_gate = next(
        g for g in result.audit.quality_gates if g.gate_name == "no_unexpected_empty_columns"
    )
    assert empty_gate.passed is True


def test_manual_dedup_by_keys_preserves_null_key_rows_and_flags_excessive_drop(tmp_path: Path) -> None:
    """Even when a user manually forces deduplicate_by_keys on a column with NULLs, NULL rows stay."""
    settings = _make_settings(tmp_path)
    storage = LocalStorageBackend(Path(settings.local_storage_dir))

    csv_path = tmp_path / "mixed.csv"
    lines = ["order_id,note"]
    # 10 repeated key rows + 15 NULL-key rows (like secondary tables).
    for i in range(10):
        lines.append(f"ORD-1,item-{i}")
    for i in range(15):
        lines.append(f",secondary-{i}")
    csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    _put_local(Path(settings.local_storage_dir), "raw/j2/mixed.csv", csv_path.read_bytes())

    files = [
        InputManifestFile(
            file_id="f1",
            relative_path="mixed.csv",
            file_name="mixed.csv",
            file_format="csv",
            size_bytes=csv_path.stat().st_size,
            object_key="raw/j2/mixed.csv",
        )
    ]

    conn = duckdb.connect(":memory:")
    try:
        fp = run_pass1_profile(conn, storage, job_id="j2", files=files)
    finally:
        conn.close()

    manual_recipe = CleaningRecipe(
        job_id="j2",
        summary="manual dedup test",
        rules=[
            DeduplicateByKeysRule(
                id="dk1",
                category="deduplication",
                severity="medium",
                rationale="Manual key dedup test",
                keys=["order_id"],
                keep="first",
            )
        ],
    )
    result = run_execute_job(
        settings,
        storage,
        job_id="j2",
        dataset_name="manual_dedup",
        files=files,
        recipe=manual_recipe,
        fingerprint=fp,
    )
    # 1 surviving keyed row (ORD-1) + ALL 15 NULL-key rows preserved = 16 rows!
    assert result.audit.metrics.rows_output == 16
    # Because 9/25 = 36% > 25% were dropped, dedup_retention_sanity MUST flag it loudly.
    ret_gate = next(
        g for g in result.audit.quality_gates if g.gate_name == "dedup_retention_sanity"
    )
    assert ret_gate.passed is False


def test_empty_column_regression_gate_fails_when_populated_column_is_wiped(tmp_path: Path) -> None:
    """no_unexpected_empty_columns must fail if a surviving column becomes 100% NULL."""
    settings = _make_settings(tmp_path)
    storage = LocalStorageBackend(Path(settings.local_storage_dir))

    csv_path = tmp_path / "raw.csv"
    csv_path.write_text("id,val\n1,hello\n2,world\n3,test\n", encoding="utf-8")
    _put_local(Path(settings.local_storage_dir), "raw/j3/raw.csv", csv_path.read_bytes())

    files = [
        InputManifestFile(
            file_id="f1",
            relative_path="raw.csv",
            file_name="raw.csv",
            file_format="csv",
            size_bytes=csv_path.stat().st_size,
            object_key="raw/j3/raw.csv",
        )
    ]

    conn = duckdb.connect(":memory:")
    try:
        fp = run_pass1_profile(conn, storage, job_id="j3", files=files)
        conn.execute("CREATE TABLE wiped AS SELECT 1 AS id, CAST(NULL AS VARCHAR) AS val UNION ALL SELECT 2, NULL")
        pq_path = tmp_path / "wiped.parquet"
        conn.execute(f"COPY wiped TO '{pq_path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)")
        gates = _verify_quality_gates(
            conn,
            final_table="wiped",
            parquet_paths=[pq_path],
            csv_path=None,
            bundle_path=None,
            rows_input=3,
            rows_output=2,
            expected_columns=("id", "val"),
            applied_steps=[],
            fingerprint_before=fp,
            quality_score_after=80.0,
            preverified_parquet=(True, 2, True),
        )
    finally:
        conn.close()

    empty_gate = next(g for g in gates if g.gate_name == "no_unexpected_empty_columns")
    assert empty_gate.passed is False
    assert "val" in empty_gate.detail
