"""Security tests for the safe JSON-to-SQL compiler and HMAC verification."""

from __future__ import annotations

import time

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from qengine.compiler import UnsafeRecipeError, compile_recipe, quote_ident
from qengine.models import CleaningRecipe
from qengine.server import sign_hmac_payload, verify_hmac_request
from qengine.storage import StorageSecurityError, sanitize_object_key


def _base_recipe(rules: list[dict]) -> dict:
    return {
        "schemaVersion": "1.0",
        "jobId": "job_sec_01",
        "summary": "Security verification test recipe.",
        "rules": rules,
        "outputCompression": "zstd",
        "outputFormat": "parquet",
        "safetyGuarantee": {
            "containsRawSql": False,
            "whitelistedOpsOnly": True,
        },
    }


def test_rejects_raw_sql_fields_and_non_whitelisted_ops() -> None:
    cols = ["email", "amount"]

    with pytest.raises(UnsafeRecipeError):
        compile_recipe({**_base_recipe([]), "rawSql": "DROP TABLE unified_raw"}, cols, pii_salt="s3cr3t")

    with pytest.raises(UnsafeRecipeError):
        compile_recipe(
            _base_recipe(
                [
                    {
                        "id": "r1",
                        "op": "execute_sql",
                        "sql": "SELECT 1; DROP TABLE users;--",
                        "rationale": "Malicious raw SQL op",
                        "category": "hygiene",
                    }
                ]
            ),
            cols,
            pii_salt="s3cr3t",
        )


@pytest.mark.parametrize(
    "bad_col",
    [
        'email"; DROP TABLE x; --',
        "amount--comment",
        "amount/*comment*/",
        "col;select 1",
        "123_starts_with_digit",
        "col\nnewline",
        "a'b",
        "../etc/passwd",
        "",
    ],
)
def test_rejects_unsafe_column_identifiers(bad_col: str) -> None:
    with pytest.raises(UnsafeRecipeError):
        quote_ident(bad_col)

    with pytest.raises(UnsafeRecipeError):
        compile_recipe(
            _base_recipe(
                [
                    {
                        "id": "trim_1",
                        "op": "trim_whitespace",
                        "column": bad_col,
                        "rationale": "Attempt SQL injection via column name",
                        "category": "hygiene",
                    }
                ]
            ),
            [bad_col, "email"],
            pii_salt="salt",
        )


def test_rejects_unknown_column_bad_cast_bad_date_and_bad_iqr() -> None:
    cols = ["amount", "created_at"]

    # Unknown column
    with pytest.raises(UnsafeRecipeError):
        compile_recipe(
            _base_recipe(
                [
                    {
                        "id": "c1",
                        "op": "trim_whitespace",
                        "column": "nonexistent_col",
                        "rationale": "Column does not exist",
                        "category": "hygiene",
                    }
                ]
            ),
            cols,
            pii_salt="salt",
        )

    # Disallowed cast type
    with pytest.raises(UnsafeRecipeError):
        compile_recipe(
            _base_recipe(
                [
                    {
                        "id": "c2",
                        "op": "cast_type",
                        "column": "amount",
                        "targetType": "BLOB",
                        "rationale": "Invalid cast target",
                        "category": "schema",
                    }
                ]
            ),
            cols,
            pii_salt="salt",
        )

    # Disallowed date format
    with pytest.raises(UnsafeRecipeError):
        compile_recipe(
            _base_recipe(
                [
                    {
                        "id": "c3",
                        "op": "normalize_date_format",
                        "column": "created_at",
                        "inputFormats": ["%Y-%m-%d'; DROP TABLE x;--"],
                        "rationale": "Injected date format",
                        "category": "schema",
                    }
                ]
            ),
            cols,
            pii_salt="salt",
        )

    # Out-of-range IQR multiplier
    for bad_mult in (0.5, 9.9, float("nan"), float("inf")):
        with pytest.raises(UnsafeRecipeError):
            compile_recipe(
                _base_recipe(
                    [
                        {
                            "id": "c4",
                            "op": "clip_outliers_iqr",
                            "column": "amount",
                            "multiplier": bad_mult,
                            "rationale": "Bad IQR multiplier",
                            "category": "outliers",
                        }
                    ]
                ),
                cols,
                pii_salt="salt",
            )


def test_pii_salt_never_leaks_in_display_sql_or_params_mismatch() -> None:
    super_secret = "ULTRA_SECRET_SALT_9f8e7d6c5b4a"
    plan = compile_recipe(
        _base_recipe(
            [
                {
                    "id": "mask_1",
                    "op": "mask_pii",
                    "column": "email",
                    "piiType": "email",
                    "strategy": "hash_sha256_salted",
                    "rationale": "Hash email addresses with secret salt",
                    "category": "privacy",
                }
            ]
        ),
        ["email"],
        pii_salt=super_secret,
    )
    assert len(plan.steps) == 1
    step = plan.steps[0]
    assert super_secret not in step.display_sql
    assert super_secret not in (step.select_expr_sql or "")
    assert step.params == [super_secret]
    assert "<SALT_SECRET>" in step.display_sql


def test_recipe_model_rejects_extra_keys() -> None:
    data = _base_recipe([])
    data["unexpectedField"] = "nope"
    with pytest.raises(ValidationError):
        CleaningRecipe.model_validate(data)


def test_storage_path_traversal_guard() -> None:
    for bad_key in ("../secret", "a/../../b", "/etc/passwd", "C:/Windows/win.ini", "a\x00b"):
        with pytest.raises(StorageSecurityError):
            sanitize_object_key(bad_key)


def test_hmac_verification_and_replay_window() -> None:
    secret = "test_shared_hmac_secret_123456"
    body = b'{"jobId":"job_1"}'
    now = 1_700_000_000
    ts = str(now)
    sig = sign_hmac_payload(secret, ts, body)

    verify_hmac_request(
        secret=secret,
        timestamp_header=ts,
        signature_header=sig,
        raw_body=body,
        now_epoch=now + 120,
    )

    with pytest.raises(HTTPException) as exc_replay:
        verify_hmac_request(
            secret=secret,
            timestamp_header=ts,
            signature_header=sig,
            raw_body=body,
            now_epoch=now + 301,
        )
    assert exc_replay.value.status_code == 401

    with pytest.raises(HTTPException) as exc_bad_sig:
        verify_hmac_request(
            secret=secret,
            timestamp_header=ts,
            signature_header="0" * 64,
            raw_body=body,
            now_epoch=now,
        )
    assert exc_bad_sig.value.status_code == 401

    with pytest.raises(HTTPException) as exc_no_secret:
        verify_hmac_request(
            secret="",
            timestamp_header=str(int(time.time())),
            signature_header=sig,
            raw_body=body,
        )
    assert exc_no_secret.value.status_code == 503
