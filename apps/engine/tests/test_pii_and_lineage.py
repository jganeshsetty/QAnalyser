"""Tests for regex PII detection, all 4 masking strategies, and SHA-256 lineage determinism."""

from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest

from qengine.lineage import (
    compute_input_manifest_sha256,
    compute_lineage_chain_sha256,
    compute_output_sha256,
    compute_recipe_sha256,
    sha256_file_streaming,
)
from qengine.models import CleaningRecipe, InputManifestFile, OutputArtifactFile
from qengine.pii import (
    PII_PATTERNS,
    build_mask_sql_expr,
    detect_column_name_pii_types,
)


def test_pii_patterns_compile_in_python_and_duckdb() -> None:
    conn = duckdb.connect(":memory:")
    samples = {
        "email": ("alice.smith@example.org", "not-an-email"),
        "phone": ("+1-555-019-2834", "2025-01-15"),
        "ssn": ("123-45-6789", "123456"),
        "credit_card": ("4532-0151-1283-0366", "1234-5678"),
        "ip_address": ("192.168.10.25", "999.999.999.999"),
        "date_of_birth": ("1990-05-14", "hello world"),
        "api_key": ("sk-testAbCdEfGhIjKlMnOpQr1234", "short-token"),
    }
    try:
        for pii_type, (positive, negative) in samples.items():
            pat = PII_PATTERNS[pii_type]
            compiled = re.compile(pat)
            assert compiled.search(positive), f"Python regex missed {pii_type}"
            assert not compiled.search(negative), f"Python regex false-positive on {pii_type}"

            pos_hit = conn.execute("SELECT regexp_matches(?, ?)", [positive, pat]).fetchone()
            neg_hit = conn.execute("SELECT regexp_matches(?, ?)", [negative, pat]).fetchone()
            assert pos_hit == (True,), f"DuckDB RE2 missed {pii_type}"
            assert neg_hit == (False,), f"DuckDB RE2 false-positive on {pii_type}"
    finally:
        conn.close()


def test_column_name_heuristics_avoid_substrings() -> None:
    assert "ip_address" in detect_column_name_pii_types("client_ip")
    assert "ip_address" not in detect_column_name_pii_types("shipping_status")
    assert "ip_address" not in detect_column_name_pii_types("description")
    assert "ssn" not in detect_column_name_pii_types("business_name")
    assert "credit_card" not in detect_column_name_pii_types("discard_reason")
    assert "date_of_birth" in detect_column_name_pii_types("dob")
    assert "date_of_birth" not in detect_column_name_pii_types("adobe_id")


@pytest.mark.parametrize(
    "strategy",
    ["hash_sha256_salted", "redact_static", "mask_partial", "nullify"],
)
def test_all_four_masking_strategies_leave_zero_raw_pii(strategy: str) -> None:
    conn = duckdb.connect(":memory:")
    salt = "unit_test_salt_9876"
    test_cases = [
        ("email", "alice@example.com"),
        ("phone", "(555) 234-5678"),
        ("ssn", "123-45-6789"),
        ("credit_card", "4532-0151-1283-0366"),
        ("ip_address", "10.24.55.19"),
        ("date_of_birth", "1988-11-04"),
        ("api_key", "AKIAIOSFODNN7EXAMPLE"),
    ]
    try:
        for pii_type, raw_val in test_cases:
            conn.execute("CREATE OR REPLACE TEMP TABLE t AS SELECT ?::VARCHAR AS c UNION ALL SELECT NULL", [raw_val])
            mask = build_mask_sql_expr('"c"', pii_type, strategy, salt)  # type: ignore[arg-type]
            rows = conn.execute(f"SELECT {mask.sql_expr} FROM t", mask.params).fetchall()
            masked_val, null_val = rows[0][0], rows[1][0]
            assert null_val is None

            if strategy == "nullify":
                assert masked_val is None
            else:
                assert masked_val is not None
                assert masked_val != raw_val
                assert salt not in masked_val
                hit = conn.execute(
                    "SELECT regexp_matches(?, ?)", [masked_val, PII_PATTERNS[pii_type]]
                ).fetchone()
                assert hit == (False,), f"Raw PII survived {strategy} on {pii_type}: {masked_val}"
    finally:
        conn.close()


def test_sha256_lineage_determinism_and_tamper_detection(tmp_path: Path) -> None:
    f1 = InputManifestFile(
        file_id="f1",
        relative_path="a/orders.csv",
        file_format="csv",
        size_bytes=120,
        object_key="inputs/j/a/orders.csv",
        client_sha256="a" * 64,
    )
    f2 = InputManifestFile(
        file_id="f2",
        relative_path="b/orders.tsv",
        file_format="tsv",
        size_bytes=240,
        object_key="inputs/j/b/orders.tsv",
    )
    # Order-independent manifest hash.
    assert compute_input_manifest_sha256([f1, f2]) == compute_input_manifest_sha256([f2, f1])

    # Tampering sizeBytes changes manifest hash.
    f2_tampered = f2.model_copy(update={"size_bytes": 241})
    assert compute_input_manifest_sha256([f1, f2]) != compute_input_manifest_sha256([f1, f2_tampered])

    recipe = CleaningRecipe(
        job_id="j1",
        summary="Simple recipe",
        rules=[],
    )
    r_sha = compute_recipe_sha256(recipe)
    assert len(r_sha) == 64

    p = tmp_path / "sample.bin"
    p.write_bytes(b"qanalysis-lineage-test" * 1000)
    file_sha = sha256_file_streaming(p)
    out = OutputArtifactFile(
        object_key="outputs/j1/cleaned.parquet",
        file_name="cleaned.parquet",
        size_bytes=p.stat().st_size,
        row_count=10,
        sha256=file_sha,
    )
    m_sha = compute_input_manifest_sha256([f1, f2])
    o_sha = compute_output_sha256([out])
    chain_1 = compute_lineage_chain_sha256(m_sha, r_sha, o_sha)
    chain_2 = compute_lineage_chain_sha256(m_sha, r_sha, o_sha)
    assert chain_1 == chain_2

    p.write_bytes(b"tampered")
    assert sha256_file_streaming(p) != file_sha
