"""Deterministic Pass 2 fallback recipe generator (0 LLM tokens).

Used by CLI / local stress test / sync endpoint when no Edge LLM recipe is provided.
Strictly emits only whitelisted CleaningRule objects validated via CleaningRecipe.
"""

from __future__ import annotations

from qengine.models import (
    AllowedDateFormat,
    CastTypeRule,
    CleaningRecipe,
    CleaningRule,
    ClipOutliersIqrRule,
    DropExactDuplicatesRule,
    MaskPiiRule,
    NormalizeDateFormatRule,
    NormalizeDisguisedNullsRule,
    PiiMaskStrategy,
    SafetyGuarantee,
    StandardizeCaseRule,
    TrimWhitespaceRule,
    validate_safe_column_name,
)
from qengine.models import DatasetFingerprint

_DEFAULT_DATE_INPUT_FORMATS: list[AllowedDateFormat] = [
    "%Y-%m-%d",
    "%m/%d/%Y",
    "%d/%m/%Y",
    "%Y/%m/%d",
    "%d-%m-%Y",
    "%Y-%m-%d %H:%M:%S",
]

_DEFAULT_MASK_BY_PII = {
    "email": "mask_partial",
    "phone": "mask_partial",
    "ssn": "mask_partial",
    "credit_card": "mask_partial",
    "ip_address": "mask_partial",
    "date_of_birth": "mask_partial",
    "api_key": "redact_static",
}


def build_deterministic_recipe(fingerprint: DatasetFingerprint) -> CleaningRecipe:
    """Build an ordered, safe CleaningRecipe purely from a metadata-only DatasetFingerprint."""
    rules: list[CleaningRule] = []
    counter = 0

    def next_id(prefix: str) -> str:
        nonlocal counter
        counter += 1
        return f"{prefix}_{counter:03d}"

    def is_safe_col(name: str) -> bool:
        try:
            validate_safe_column_name(name)
            return True
        except ValueError:
            return False

    for col in fingerprint.columns:
        if not is_safe_col(col.name):
            continue

        has_regex_pii = any(s.match_count > 0 for s in col.pii_signals)
        top_pii = max(col.pii_signals, key=lambda s: s.match_count, default=None)

        # 1. Hygiene: trim whitespace.
        if col.whitespace_issue_count > 0:
            rules.append(
                TrimWhitespaceRule(
                    id=next_id("trim"),
                    category="hygiene",
                    severity="low",
                    estimated_rows_affected=col.whitespace_issue_count,
                    rationale=f"Trim leading/trailing whitespace in '{col.name}'.",
                    column=col.name,
                )
            )

        # 2. Hygiene: normalize disguised nulls (include "" when whitespace-only " " appeared so post-trim empties collapse).
        if col.disguised_null_count > 0 and col.disguised_null_tokens:
            tok_list = [item.token for item in col.disguised_null_tokens[:20]]
            if " " in tok_list and "" not in tok_list and len(tok_list) < 20:
                tok_list.append("")
            rules.append(
                NormalizeDisguisedNullsRule(
                    id=next_id("nulls"),
                    category="hygiene",
                    severity="medium",
                    estimated_rows_affected=col.disguised_null_count,
                    rationale=f"Normalize {len(tok_list)} disguised null token(s) in '{col.name}' to SQL NULL.",
                    column=col.name,
                    tokens=tok_list,
                )
            )

        # 3. Hygiene: standardize inconsistent casing on non-PII categorical/status text.
        if col.mixed_case_likelihood and not has_regex_pii and col.cardinality_ratio <= 0.85:
            rules.append(
                StandardizeCaseRule(
                    id=next_id("case"),
                    category="hygiene",
                    severity="low",
                    estimated_rows_affected=None,
                    rationale=f"Standardize mixed casing in '{col.name}' to lowercase.",
                    column=col.name,
                    case_mode="lower",
                )
            )

        # 4. Schema: normalize mixed date strings and cast suggested types (skip PII columns).
        if not has_regex_pii and col.suggested_type and col.suggested_type != col.inferred_type:
            if col.suggested_type in ("DATE", "TIMESTAMP"):
                rules.append(
                    NormalizeDateFormatRule(
                        id=next_id("date"),
                        category="schema",
                        severity="medium",
                        estimated_rows_affected=None,
                        rationale=f"Normalize date strings in '{col.name}' to canonical ISO-8601 format.",
                        column=col.name,
                        input_formats=_DEFAULT_DATE_INPUT_FORMATS,
                    )
                )
            rules.append(
                CastTypeRule(
                    id=next_id("cast"),
                    category="schema",
                    severity="medium",
                    estimated_rows_affected=None,
                    rationale=f"Cast '{col.name}' from {col.inferred_type} to {col.suggested_type}.",
                    column=col.name,
                    target_type=col.suggested_type,  # type: ignore[arg-type]
                )
            )

        # 5. Outliers: winsorize numeric IQR outliers (skip PII columns).
        if (
            not has_regex_pii
            and col.numeric_stats is not None
            and col.numeric_stats.iqr_outlier_count > 0
            and (col.suggested_type in ("DOUBLE", "BIGINT") or col.inferred_type in ("DOUBLE", "BIGINT"))
        ):
            rules.append(
                ClipOutliersIqrRule(
                    id=next_id("iqr"),
                    category="outliers",
                    severity="medium",
                    estimated_rows_affected=col.numeric_stats.iqr_outlier_count,
                    rationale=f"Clip {col.numeric_stats.iqr_outlier_count} IQR outlier(s) in '{col.name}' to 1.5x IQR bounds.",
                    column=col.name,
                    multiplier=1.5,
                )
            )

        # 6. Privacy: mask detected PII columns (only regex-verified or high/medium confidence).
        if top_pii is not None and top_pii.match_count > 0:
            strategy: PiiMaskStrategy = _DEFAULT_MASK_BY_PII.get(
                top_pii.pii_type, "redact_static"
            )  # type: ignore[assignment]
            rules.append(
                MaskPiiRule(
                    id=next_id("pii"),
                    category="privacy",
                    severity="critical"
                    if top_pii.pii_type in ("ssn", "credit_card", "api_key")
                    else "high",
                    estimated_rows_affected=top_pii.match_count,
                    rationale=f"Mask {top_pii.pii_type} values in '{col.name}' using {strategy}.",
                    column=col.name,
                    pii_type=top_pii.pii_type,
                    strategy=strategy,
                )
            )

    # 7. Deduplication: run LAST so trimmed/normalized/masked duplicates collapse cleanly!
    rules.append(
        DropExactDuplicatesRule(
            id=next_id("dedup"),
            category="deduplication",
            severity="high" if fingerprint.exact_duplicate_row_count > 0 else "low",
            estimated_rows_affected=fingerprint.exact_duplicate_row_count,
            rationale="Drop exact duplicate rows across the unified multi-file dataset.",
            columns=[],
        )
    )

    recipe = CleaningRecipe(
        schema_version="1.0",
        job_id=fingerprint.job_id,
        summary=(
            f"Deterministic rule plan covering {len(rules)} validated step(s) across "
            f"{fingerprint.unified_column_count} unified column(s) with zero LLM tokens."
        ),
        rules=rules[:120],
        output_compression="zstd",
        output_format="parquet",
        safety_guarantee=SafetyGuarantee(contains_raw_sql=False, whitelisted_ops_only=True),
    )
    return CleaningRecipe.model_validate(recipe.model_dump(by_alias=True, mode="json"))
