"""Security tests for the safe JSON-to-SQL compiler and HMAC verification."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from qengine.compiler import UnsafeRecipeError, compile_recipe, quote_ident
from qengine.models import CleaningRecipe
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


@pytest.mark.parametrize(
    "bad_rule",
    [
        {
            "id": "r_empty_extra",
            "op": "drop_empty_rows",
            "sql": "DELETE FROM t",
            "rationale": "Inject extra SQL field on drop_empty_rows",
            "category": "structural",
        },
        {
            "id": "r_cluster_bad_col",
            "op": "cluster_categories_key_collision",
            "column": 'city"; DROP TABLE x;--',
            "rationale": "Unsafe column on cluster op",
            "category": "hygiene",
        },
        {
            "id": "r_invalid_bad_constraint",
            "op": "resolve_invalid_values",
            "column": "price",
            "constraint": "value > 0 OR 1=1",
            "action": "nullify",
            "rationale": "SQL injection in domain constraint",
            "category": "outliers",
        },
        {
            "id": "r_invalid_bad_action",
            "op": "resolve_invalid_values",
            "column": "price",
            "constraint": "non_negative",
            "action": "truncate_table",
            "rationale": "Disallowed action on resolve_invalid_values",
            "category": "outliers",
        },
        {
            "id": "r_scale_bad_method",
            "op": "scale_numeric",
            "column": "price",
            "method": "exec_custom",
            "rationale": "Disallowed scaling method",
            "category": "ml_prep",
        },
        {
            "id": "r_bin_bad_count",
            "op": "bin_numeric",
            "column": "price",
            "bins": 50,
            "strategy": "quantile",
            "rationale": "Bin count exceeds max 5",
            "category": "ml_prep",
        },
        {
            "id": "r_onehot_bad_max",
            "op": "encode_onehot",
            "column": "city",
            "maxCategories": 999,
            "rationale": "One-hot maxCategories exceeds 12",
            "category": "ml_prep",
        },
        {
            "id": "r_impute_bad_group",
            "op": "impute_missing",
            "column": "price",
            "strategy": "group_median",
            "groupBy": "missing_col",
            "rationale": "Unknown groupBy column",
            "category": "hygiene",
        },
        {
            "id": "r_impute_bad_strategy",
            "op": "impute_missing",
            "column": "price",
            "strategy": "select_subquery",
            "rationale": "Invalid imputation strategy",
            "category": "hygiene",
        },
    ],
)
def test_new_phase_ops_reject_injection_and_invalid_params(bad_rule: dict) -> None:
    with pytest.raises(UnsafeRecipeError):
        compile_recipe(_base_recipe([bad_rule]), ["price", "city"], pii_salt="salt")
