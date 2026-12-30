"""Deterministic 5-phase Pass 2 recipe generator (0 LLM tokens).

Follows the official analyst workflow:
  Phase 2: Structural & schema prep (header snake_case, blank rows, empty/junk columns)
  Phase 3: Core 7 fixes (hygiene -> disguised nulls -> dates/types -> case/clustering ->
           invalid outliers/IQR -> imputation -> PII masking -> deduplication LAST)
  Phase 4: Optional ML preprocessing (disabled by default for readable BI/Excel outputs)
"""

from __future__ import annotations

from qengine.models import (
    AllowedDateFormat,
    BinNumericRule,
    CastTypeRule,
    CleaningRecipe,
    CleaningRule,
    ClipOutliersIqrRule,
    ClusterCategoriesKeyCollisionRule,
    DatasetFingerprint,
    DeduplicateByKeysRule,
    DropColumnRule,
    DropEmptyRowsRule,
    DropExactDuplicatesRule,
    EncodeOneHotRule,
    FlagOutliersIqrRule,
    ImputeMissingRule,
    MaskPiiRule,
    NormalizeDateFormatRule,
    NormalizeDisguisedNullsRule,
    PiiMaskStrategy,
    RecoverAlgebraicRule,
    RecoverFunctionalDepRule,
    RenameColumnRule,
    ResolveInvalidValuesRule,
    SafetyGuarantee,
    ScaleNumericRule,
    StandardizeCaseRule,
    TrimWhitespaceRule,
)
from qengine.profiler import (
    DATE_PATTERNS,
    TIMESTAMP_PATTERNS,
    detect_domain_constraint,
    is_non_continuous_numeric_column,
    needs_header_normalization,
    sanitize_header_to_snake,
)

_DEFAULT_DATE_INPUT_FORMATS: list[AllowedDateFormat] = list(
    (DATE_PATTERNS + TIMESTAMP_PATTERNS)[:16]
)

_DEFAULT_MASK_BY_PII = {
    "email": "hash_sha256_salted",
    "phone": "hash_sha256_salted",
    "ssn": "hash_sha256_salted",
    "credit_card": "hash_sha256_salted",
    "ip_address": "hash_sha256_salted",
    "date_of_birth": "hash_sha256_salted",
    "api_key": "redact_static",
}

_TITLE_CASE_HINTS = ("city", "county", "country", "state", "region", "name", "category", "item", "product", "location", "department")
_SIGNAL_COLUMN_HINTS = ("alert", "warning", "indicator", "flag", "log")
_STRICT_RECORD_ID_TOKENS = frozenset({"id", "uuid", "guid", "key", "pk", "sku", "order", "transaction", "txn", "invoice"})


def _is_unnamed_index_header(name: str) -> bool:
    low = name.strip().lower()
    return low.startswith("unnamed:") or low.startswith("unnamed ") or low in {"_c0", "index"}


def _is_signal_header(name: str) -> bool:
    low = name.strip().lower()
    return any(h in low for h in _SIGNAL_COLUMN_HINTS)


def _is_strict_record_key_name(name: str) -> bool:
    tokens = {t for t in name.strip().lower().replace("-", "_").split("_") if t}
    return bool(tokens & _STRICT_RECORD_ID_TOKENS)


def build_deterministic_recipe(fingerprint: DatasetFingerprint) -> CleaningRecipe:
    """Build an ordered, safe 5-phase CleaningRecipe purely from a metadata-only DatasetFingerprint."""
    rules: list[CleaningRule] = []
    counter = 0

    def next_id(prefix: str) -> str:
        nonlocal counter
        counter += 1
        return f"{prefix}_{counter:03d}"

    # ------------------------------------------------------------------
    # PHASE 2: Structural & Schema Preparation
    # ------------------------------------------------------------------
    has_missing_col_drift = any(
        d.kind in ("missing_column", "extra_column") for d in fingerprint.schema_drift
    ) or fingerprint.schema_compatibility == "disjoint_tables"
    surviving_cols = []
    dropped_count = 0
    total_cols = len(fingerprint.columns)

    for col in fingerprint.columns:
        is_all_null = fingerprint.unified_row_count > 0 and col.null_count >= fingerprint.unified_row_count
        is_unnamed = _is_unnamed_index_header(col.name)
        is_signal = _is_signal_header(col.name)
        # Preserve cross-table columns when stacking mismatched-schema files (e.g. multi-table ZIPs)
        # and sparse signal/alert columns unless 100% empty or an explicit unnamed index column.
        protect_drift = has_missing_col_drift and not is_all_null and not is_unnamed
        protect_signal = is_signal and not is_all_null and not is_unnamed
        if col.is_empty_or_junk and (total_cols - dropped_count) > 1 and not protect_drift and not protect_signal:
            rules.append(
                DropColumnRule(
                    id=next_id("dropcol"),
                    category="structural",
                    severity="medium",
                    estimated_rows_affected=fingerprint.unified_row_count,
                    rationale=f"Drop empty, >=95% missing, constant, or index column '{col.name}'.",
                    column=col.name,
                )
            )
            dropped_count += 1
            continue
        surviving_cols.append(col)

    if fingerprint.empty_row_count > 0:
        rules.append(
            DropEmptyRowsRule(
                id=next_id("droprows"),
                category="structural",
                severity="medium",
                estimated_rows_affected=fingerprint.empty_row_count,
                rationale=f"Remove {fingerprint.empty_row_count} completely blank or disguised-null spacer row(s).",
            )
        )

    # Rename unsafe or messy headers to clean snake_case so NO column is ever silently skipped.
    used_names: set[str] = set()
    live_name_map: dict[str, str] = {}
    for idx, col in enumerate(surviving_cols):
        if needs_header_normalization(col.name):
            clean_name = sanitize_header_to_snake(col.name, idx, used_names)
            live_name_map[col.name] = clean_name
            if clean_name != col.name:
                rules.append(
                    RenameColumnRule(
                        id=next_id("rename"),
                        category="structural",
                        severity="low",
                        estimated_rows_affected=0,
                        rationale=f"Normalize header '{col.name}' to safe snake_case '{clean_name}'.",
                        column=col.name,
                        new_name=clean_name,
                    )
                )
        else:
            used_names.add(col.name)
            live_name_map[col.name] = col.name

    # Collect invariant participant columns BEFORE emitting blind statistical imputation.
    fd_cols: set[str] = set()
    alg_cols: set[str] = set()
    for fd in fingerprint.functional_dependencies:
        if fd.determinant in live_name_map and fd.dependent in live_name_map:
            fd_cols.add(live_name_map[fd.determinant])
            fd_cols.add(live_name_map[fd.dependent])
    for inv in fingerprint.algebraic_invariants:
        if inv.col_a in live_name_map and inv.col_b in live_name_map and inv.col_c in live_name_map:
            alg_cols.add(live_name_map[inv.col_a])
            alg_cols.add(live_name_map[inv.col_b])
            alg_cols.add(live_name_map[inv.col_c])

    # Track detected date/timestamp column for key-based deduplication ordering.
    # Prefer updated/modified timestamps over plain transaction/event dates.
    date_order_col: str | None = None
    date_order_score = -1
    key_candidates: list[str] = []

    # ------------------------------------------------------------------
    # PHASE 3: Core Cleaning (Pre-Recovery Hygiene -> Types/Dates -> Case/Cluster ->
    #          Hard Domain Invalids -> Deterministic Recovery -> Safe Imputation -> PII -> Dedup)
    # ------------------------------------------------------------------
    deferred_post_recovery: list[CleaningRule] = []
    for col in surviving_cols:
        name = live_name_map[col.name]
        has_regex_pii = any(s.match_count > 0 for s in col.pii_signals)
        top_pii = max(col.pii_signals, key=lambda s: s.match_count, default=None)
        effective_type = col.suggested_type or col.inferred_type
        if effective_type in ("DATE", "TIMESTAMP"):
            low_name = name.lower()
            score = 0
            if any(h in low_name for h in ("updated", "modified", "last_update", "synced")):
                score += 30
            elif any(h in low_name for h in ("created", "ingested", "event_time")):
                score += 10
            if effective_type == "TIMESTAMP":
                score += 5
            if score > date_order_score:
                date_order_score = score
                date_order_col = name
        if (
            col.is_key_candidate
            and col.null_rate <= 0.15
            and col.cardinality_ratio >= 0.85
            and _is_strict_record_key_name(name)
        ):
            key_candidates.append(name)

        # 3a. Deep whitespace, NBSP, BOM, control-char & multi-space hygiene.
        if col.whitespace_issue_count > 0:
            rules.append(
                TrimWhitespaceRule(
                    id=next_id("trim"),
                    category="hygiene",
                    severity="low",
                    estimated_rows_affected=col.whitespace_issue_count,
                    rationale=f"Trim edges, strip NBSP/BOM, and collapse repeated spaces in '{name}'.",
                    column=name,
                )
            )

        # 3b. Case-insensitive disguised null normalization (catches ERROR, #N/A, UNKNOWN, etc.).
        if col.disguised_null_count > 0 and col.disguised_null_tokens:
            tok_list = [item.token for item in col.disguised_null_tokens[:40]]
            if " " in tok_list and "" not in tok_list:
                tok_list.append("")
            rules.append(
                NormalizeDisguisedNullsRule(
                    id=next_id("nulls"),
                    category="hygiene",
                    severity="medium",
                    estimated_rows_affected=col.disguised_null_count,
                    rationale=f"Normalize {col.disguised_null_count} disguised null token(s) (case-insensitive) in '{name}' to SQL NULL.",
                    column=name,
                    tokens=tok_list,
                )
            )

        # 3c. Date standardization & type conversion (skip PII columns).
        if not has_regex_pii and col.suggested_type and col.suggested_type != col.inferred_type:
            if col.suggested_type in ("DATE", "TIMESTAMP"):
                rules.append(
                    NormalizeDateFormatRule(
                        id=next_id("date"),
                        category="schema",
                        severity="medium",
                        estimated_rows_affected=None,
                        rationale=f"Standardize mixed date strings in '{name}' to canonical ISO-8601 format.",
                        column=name,
                        input_formats=_DEFAULT_DATE_INPUT_FORMATS,
                    )
                )
            rules.append(
                CastTypeRule(
                    id=next_id("cast"),
                    category="schema",
                    severity="medium",
                    estimated_rows_affected=None,
                    rationale=f"Cast '{name}' from {col.inferred_type} to {col.suggested_type}.",
                    column=name,
                    target_type=col.suggested_type,  # type: ignore[arg-type]
                )
            )

        # 3d. Case standardization & OpenRefine-style key-collision clustering.
        # Never title/lower-case short uppercase code columns (e.g., US states 'CA', bearings 'NNW', ISO codes).
        if (
            col.mixed_case_likelihood
            and not col.is_short_upper_code
            and not has_regex_pii
            and col.cardinality_ratio <= 0.85
        ):
            low_name = name.lower()
            case_mode = "title" if any(h in low_name for h in _TITLE_CASE_HINTS) else "lower"
            rules.append(
                StandardizeCaseRule(
                    id=next_id("case"),
                    category="hygiene",
                    severity="low",
                    estimated_rows_affected=None,
                    rationale=f"Standardize inconsistent casing in '{name}' to {case_mode} case.",
                    column=name,
                    case_mode=case_mode,
                )
            )

        if col.clusterable_variant_count > 0 and not has_regex_pii and effective_type == "VARCHAR":
            rules.append(
                ClusterCategoriesKeyCollisionRule(
                    id=next_id("cluster"),
                    category="hygiene",
                    severity="medium",
                    estimated_rows_affected=col.clusterable_variant_count,
                    rationale=f"Merge {col.clusterable_variant_count} spelling/punctuation variant(s) in '{name}' via key-collision clustering.",
                    column=name,
                )
            )

        # 3e. Hard domain-invalid errors ONLY (nullify). Statistical extremes are FLAGGED, NEVER silently capped.
        domain_constraint = detect_domain_constraint(name, effective_type)
        if domain_constraint is not None and col.domain_invalid_count > 0 and not has_regex_pii:
            rules.append(
                ResolveInvalidValuesRule(
                    id=next_id("domain"),
                    category="outliers",
                    severity="high",
                    estimated_rows_affected=col.domain_invalid_count,
                    rationale=f"Nullify {col.domain_invalid_count} impossible value(s) violating '{domain_constraint}' in '{name}'.",
                    column=name,
                    constraint=domain_constraint,
                    action="nullify",
                )
            )

        if (
            not has_regex_pii
            and not is_non_continuous_numeric_column(name)
            and col.numeric_stats is not None
            and col.numeric_stats.iqr_outlier_count > 0
            and effective_type in ("DOUBLE", "BIGINT")
        ):
            deferred_post_recovery.append(
                FlagOutliersIqrRule(
                    id=next_id("flag_iqr"),
                    category="outliers",
                    severity="low",
                    estimated_rows_affected=col.numeric_stats.iqr_outlier_count,
                    rationale=f"Flag {col.numeric_stats.iqr_outlier_count} statistical IQR extreme(s) in '{name}' without mutating valid values.",
                    column=name,
                    multiplier=1.5,
                )
            )
            deferred_post_recovery.append(
                ClipOutliersIqrRule(
                    id=next_id("iqr"),
                    category="outliers",
                    severity="medium",
                    enabled=False,
                    estimated_rows_affected=col.numeric_stats.iqr_outlier_count,
                    rationale=f"Optional (OFF by default): winsorize {col.numeric_stats.iqr_outlier_count} extreme IQR value(s) in '{name}' to 1.5x IQR bounds.",
                    column=name,
                    multiplier=1.5,
                )
            )

        # 3f. Missingness-aware safe imputation (deferred until AFTER deterministic FD/algebraic recovery).
        total_missing = col.null_count + col.disguised_null_count + col.domain_invalid_count
        missing_rate = (total_missing / max(1, fingerprint.unified_row_count)) if fingerprint.unified_row_count > 0 else 0.0
        if (
            total_missing > 0
            and not has_regex_pii
            and not col.is_key_candidate
            and not is_non_continuous_numeric_column(name)
            and effective_type in ("DOUBLE", "BIGINT", "VARCHAR")
        ):
            if effective_type == "BIGINT" and not col.has_fractional_values:
                # Preserve integer fidelity; skip blind fill on algebraic participants so math stays exact.
                if name not in alg_cols and missing_rate <= 0.15:
                    deferred_post_recovery.append(
                        ImputeMissingRule(
                            id=next_id("impute"),
                            category="hygiene",
                            severity="medium",
                            estimated_rows_affected=total_missing,
                            rationale=f"Impute remaining missing whole-number value(s) in '{name}' using integer-rounded median.",
                            column=name,
                            strategy="median",
                        )
                    )
            elif effective_type in ("DOUBLE", "BIGINT"):
                if name not in alg_cols and name not in fd_cols and missing_rate <= 0.15:
                    skew = col.numeric_stats.skewness if col.numeric_stats else None
                    strategy = "median" if (skew is None or abs(skew) > 1.0) else "mean"
                    deferred_post_recovery.append(
                        ImputeMissingRule(
                            id=next_id("impute"),
                            category="hygiene",
                            severity="medium",
                            estimated_rows_affected=total_missing,
                            rationale=f"Impute remaining missing value(s) in '{name}' using column {strategy}.",
                            column=name,
                            strategy=strategy,  # type: ignore[arg-type]
                        )
                    )
            elif col.approx_distinct <= 25 and col.cardinality_ratio <= 0.60:
                if missing_rate <= 0.04 and name not in fd_cols:
                    deferred_post_recovery.append(
                        ImputeMissingRule(
                            id=next_id("impute"),
                            category="hygiene",
                            severity="medium",
                            estimated_rows_affected=total_missing,
                            rationale=f"Impute low-missingness ({missing_rate * 100:.1f}%) categorical '{name}' using the mode.",
                            column=name,
                            strategy="mode",
                        )
                    )
                # Above 4% missingness (or FD participant), preserve SQL NULL instead of inventing
                # placeholder tokens or mode-skewing class shares; documented in Pass 5 audit report.

        # 3g. Privacy: mask detected PII columns (deferred after recovery).
        if top_pii is not None and top_pii.match_count > 0:
            strategy: PiiMaskStrategy = _DEFAULT_MASK_BY_PII.get(
                top_pii.pii_type, "redact_static"
            )  # type: ignore[assignment]
            deferred_post_recovery.append(
                MaskPiiRule(
                    id=next_id("pii"),
                    category="privacy",
                    severity="critical"
                    if top_pii.pii_type in ("ssn", "credit_card", "api_key")
                    else "high",
                    estimated_rows_affected=top_pii.match_count,
                    rationale=f"Mask {top_pii.pii_type} values in '{name}' using {strategy}.",
                    column=name,
                    pii_type=top_pii.pii_type,
                    strategy=strategy,
                )
            )

    # 3e-bis. Deterministic recovery FIRST (fixed-point loop runs FD <-> Algebraic inside executor).
    for fd in fingerprint.functional_dependencies:
        det_name = live_name_map.get(fd.determinant)
        dep_name = live_name_map.get(fd.dependent)
        if det_name and dep_name and det_name != dep_name:
            rules.append(
                RecoverFunctionalDepRule(
                    id=next_id("recfd"),
                    category="schema",
                    severity="high",
                    estimated_rows_affected=fd.recoverable_dependent + fd.recoverable_determinant_unique,
                    rationale=(
                        f"Deterministically recover missing cells via 100%-pure lookup '{det_name} -> {dep_name}' "
                        "(and unique reverse mappings) before statistical imputation."
                    ),
                    determinant=det_name,
                    dependent=dep_name,
                    bidirectional_unique=True,
                    min_purity=1.0,
                )
            )
    for inv in fingerprint.algebraic_invariants:
        ca = live_name_map.get(inv.col_a)
        cb = live_name_map.get(inv.col_b)
        cc = live_name_map.get(inv.col_c)
        if ca and cb and cc and len({ca, cb, cc}) == 3:
            sym = "*" if inv.op == "multiply" else "+"
            rules.append(
                RecoverAlgebraicRule(
                    id=next_id("recalg"),
                    category="schema",
                    severity="high",
                    estimated_rows_affected=inv.recoverable_a + inv.recoverable_b + inv.recoverable_c,
                    rationale=(
                        f"Deterministically recover missing operands via '{ca} {sym} {cb} == {cc}' "
                        f"({inv.match_rate * 100:.2f}% complete-row match) before statistical imputation."
                    ),
                    relation=inv.op,
                    col_a=ca,
                    col_b=cb,
                    col_c=cc,
                    min_match_rate=0.98,
                )
            )

    # Append outlier flags, safe missingness-aware imputation, and PII masking after deterministic recovery.
    rules.extend(deferred_post_recovery)

    # 3h. Deduplication LAST so trimmed/normalized/masked/imputed duplicates collapse cleanly.
    rules.append(
        DropExactDuplicatesRule(
            id=next_id("dedup"),
            category="deduplication",
            severity="high" if fingerprint.exact_duplicate_row_count > 0 else "low",
            estimated_rows_affected=fingerprint.exact_duplicate_row_count,
            rationale="Drop exact duplicate rows across the unified cleaned dataset.",
            columns=[],
        )
    )

    if key_candidates and not has_missing_col_drift:
        pk = key_candidates[0]
        rules.append(
            DeduplicateByKeysRule(
                id=next_id("dedupkey"),
                category="deduplication",
                severity="medium",
                estimated_rows_affected=None,
                rationale=(
                    f"Deduplicate repeated key '{pk}'"
                    + (f" keeping latest '{date_order_col}'." if date_order_col else " keeping first row.")
                ),
                keys=[pk],
                order_by=date_order_col,
                keep="last" if date_order_col else "first",
            )
        )

    # ------------------------------------------------------------------
    # PHASE 4: Optional ML Preprocessing (OFF by default for BI/Excel)
    # ------------------------------------------------------------------
    for col in surviving_cols:
        name = live_name_map[col.name]
        has_regex_pii = any(s.match_count > 0 for s in col.pii_signals)
        effective_type = col.suggested_type or col.inferred_type
        if has_regex_pii or col.is_key_candidate or is_non_continuous_numeric_column(name):
            continue
        if len(rules) >= 190:
            break
        if effective_type in ("DOUBLE", "BIGINT") and col.numeric_stats is not None:
            rules.append(
                ScaleNumericRule(
                    id=next_id("scale"),
                    category="ml_prep",
                    severity="low",
                    enabled=False,
                    estimated_rows_affected=None,
                    rationale=f"Optional ML scaling: add '{name}_scaled' using Min-Max normalization (0 to 1).",
                    column=name,
                    method="minmax",
                )
            )
            rules.append(
                BinNumericRule(
                    id=next_id("bin"),
                    category="ml_prep",
                    severity="low",
                    enabled=False,
                    estimated_rows_affected=None,
                    rationale=f"Optional ML binning: add '{name}_bin' (low / medium / high quantile tiers).",
                    column=name,
                    bins=3,
                    strategy="quantile",
                )
            )
        elif effective_type == "VARCHAR" and 2 <= col.approx_distinct <= 12:
            rules.append(
                EncodeOneHotRule(
                    id=next_id("onehot"),
                    category="ml_prep",
                    severity="low",
                    enabled=False,
                    estimated_rows_affected=None,
                    rationale=f"Optional ML encoding: add binary one-hot indicator columns for '{name}'.",
                    column=name,
                    max_categories=8,
                )
            )

    active_count = sum(1 for r in rules if r.enabled)
    recipe = CleaningRecipe(
        schema_version="1.0",
        job_id=fingerprint.job_id,
        summary=(
            f"5-phase cleaning plan with {active_count} active rule(s) across "
            f"{fingerprint.unified_column_count} column(s) "
            f"({len(rules) - active_count} optional ML step(s) disabled by default)."
        ),
        rules=rules[:200],
        output_compression="zstd",
        output_format="parquet",
        safety_guarantee=SafetyGuarantee(contains_raw_sql=False, whitelisted_ops_only=True),
    )
    return CleaningRecipe.model_validate(recipe.model_dump(by_alias=True, mode="json"))
