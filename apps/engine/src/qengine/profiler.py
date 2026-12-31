"""Pass 1: Zero-LLM-token out-of-core statistical & schema profiler over multi-file folders."""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from pathlib import Path
from typing import Callable, Literal

import duckdb

from qengine.models import (
    DISGUISED_NULL_TOKENS,
    LOWER_DISGUISED_NULL_TOKENS,
    AlgebraicInvariant,
    ColumnProfile,
    DatasetFingerprint,
    DisguisedNullCount,
    DomainConstraint,
    FileSummaryStats,
    FunctionalDependency,
    HistogramBin,
    InputManifestFile,
    NumericStats,
    PiiSignal,
    PiiType,
    PrivacyGuarantee,
    SchemaDriftEvent,
    ShapePatternCount,
    utc_now_iso,
)
from qengine.pii import (
    PII_PATTERNS,
    detect_column_name_pii_types,
    duckdb_luhn_sql_expr,
    is_sensitive_identifier_column,
)
from qengine.storage import (
    LocalStorageBackend,
    S3StorageBackend,
    StorageBackend,
    build_reader_sql,
    extract_zip_member_streaming,
    inspect_zip_local,
    materialize_robust_tabular_csv,
    quote_ident_readonly,
    quote_sql_literal,
    single_thread_copy,
)

# Currency symbols ($ € £ ₹), commas, trailing %, and accounting negatives (123.45).
NUMERIC_CLEAN_REGEX = r"^\(?-?[\$€£₹]?\s*-?[0-9][0-9,]*(\.[0-9]+)?([eE][+-]?[0-9]+)?\s*%?\)?$"
BIGINT_CLEAN_REGEX = r"^\(?-?[0-9][0-9,]*(\.0+)?\)?$"
BOOL_CLEAN_REGEX = r"(?i)^(true|false|yes|no|y|n)$"

DATE_PATTERNS: tuple[str, ...] = (
    "%Y-%m-%d",
    "%m/%d/%Y",
    "%d/%m/%Y",
    "%Y/%m/%d",
    "%d-%m-%Y",
    "%m-%d-%Y",
    "%Y.%m.%d",
    "%d.%m.%Y",
    "%m/%d/%y",
    "%d/%m/%y",
    "%d-%b-%Y",
    "%b %d, %Y",
)
TIMESTAMP_PATTERNS: tuple[str, ...] = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M:%SZ",
    "%d/%m/%Y %H:%M:%S",
    "%m/%d/%Y %H:%M:%S",
)

# Representative canonical token string for each lowercase disguised null key.
_CANONICAL_TOKEN_BY_LOWER: dict[str, str] = {}
for _tok in DISGUISED_NULL_TOKENS:
    if _tok in ("", " "):
        continue
    _low = _tok.lower()
    if _low not in _CANONICAL_TOKEN_BY_LOWER:
        _CANONICAL_TOKEN_BY_LOWER[_low] = _tok

_NON_CONTINUOUS_TOKENS: frozenset[str] = frozenset(
    {
        "id",
        "uuid",
        "guid",
        "zip",
        "zipcode",
        "postal",
        "postcode",
        "pincode",
        "year",
        "month",
        "day",
        "quarter",
        "rating",
        "stars",
        "phone",
        "mobile",
        "ssn",
        "index",
        "unnamed",
        "code",
        "sku",
        "rank",
    }
)
_KEY_TOKENS: frozenset[str] = frozenset(
    {"id", "uuid", "guid", "key", "pk", "sku", "order", "transaction", "customer", "employee", "user"}
)
_NON_NEGATIVE_TOKENS: frozenset[str] = frozenset(
    {
        "price",
        "cost",
        "qty",
        "quantity",
        "amount",
        "total",
        "spent",
        "salary",
        "wage",
        "income",
        "revenue",
        "sales",
        "count",
        "units",
        "fee",
        "tax",
        "discount",
        "weight",
        "height",
        "distance",
        "duration",
        "balance",
    }
)
_AGE_TOKENS: frozenset[str] = frozenset({"age", "ages", "yearsold"})
_PERCENT_TOKENS: frozenset[str] = frozenset({"pct", "percent", "percentage", "completion", "ratio"})
_PAST_DATE_TOKENS: frozenset[str] = frozenset(
    {"dob", "birth", "birthdate", "birthday", "transaction", "order", "signup", "joined", "created", "hired"}
)


def _header_tokens(col_name: str) -> set[str]:
    clean = re.sub(r"[^a-z0-9]+", "_", col_name.strip().lower()).strip("_")
    return {t for t in clean.split("_") if t}


def sanitize_header_to_snake(raw_name: str, index: int, used: set[str]) -> str:
    """Convert any raw header (with BOM, symbols, spaces, or leading digit) into safe snake_case."""
    cleaned = raw_name.replace("\ufeff", "").replace("\u00a0", " ").strip()
    if not cleaned:
        cleaned = f"col_{index + 1}"
    # Preserve semantic currency/unit tags when stripping symbols.
    cleaned = cleaned.replace("($)", "_usd").replace("(€)", "_eur").replace("(£)", "_gbp").replace("(₹)", "_inr")
    cleaned = cleaned.replace("$", "usd ").replace("%", " pct ").replace("#", " num ")
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", cleaned.lower()).strip("_")
    if not cleaned:
        cleaned = f"col_{index + 1}"
    if cleaned[0].isdigit():
        cleaned = f"col_{cleaned}"
    cleaned = cleaned[:120]
    candidate = cleaned
    suffix = 2
    while candidate in used:
        candidate = f"{cleaned[:112]}_{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def is_safe_write_header(name: str) -> bool:
    return bool(re.fullmatch(r"^[A-Za-z_][A-Za-z0-9_.\- /]{0,127}$", name)) and (
        "--" not in name and "/*" not in name and "*/" not in name and ";" not in name
    )


def needs_header_normalization(name: str) -> bool:
    """True if header has spaces, uppercase/symbols, leading digit, or unsafe SQL chars."""
    if not is_safe_write_header(name):
        return True
    if name != name.strip() or "  " in name or "\ufeff" in name:
        return True
    if not re.fullmatch(r"^[a-z_][a-z0-9_]*$", name):
        return True
    return False


def is_non_continuous_numeric_column(col_name: str) -> bool:
    """True for identifiers, years, zip codes, ratings, or phone/SSN columns (skip IQR clipping)."""
    if is_sensitive_identifier_column(col_name):
        return True
    tokens = _header_tokens(col_name)
    if tokens & _NON_CONTINUOUS_TOKENS:
        return True
    lower = col_name.lower().strip()
    if lower.endswith("_no") or lower.endswith("_num") or lower.startswith("unnamed"):
        return True
    return False


def detect_domain_constraint(col_name: str, effective_type: str) -> DomainConstraint | None:
    """Return a safe domain constraint hint inferred strictly from column name and type."""
    tokens = _header_tokens(col_name)
    if effective_type in ("DATE", "TIMESTAMP"):
        if tokens & _PAST_DATE_TOKENS:
            return "not_future_date"
        return None
    if effective_type in ("BIGINT", "DOUBLE"):
        if tokens & _AGE_TOKENS:
            return "age_0_120"
        if tokens & _PERCENT_TOKENS:
            return "percent_0_100"
        if tokens & _NON_NEGATIVE_TOKENS:
            return "non_negative"
    return None


def normalized_text_expr(col_sql: str) -> str:
    """Unicode-safe whitespace/BOM/NBSP cleanup expression for VARCHAR inspection & hygiene."""
    return (
        f"trim(regexp_replace("
        f"replace(replace(CAST({col_sql} AS VARCHAR), chr(160), ' '), chr(65279), ''), "
        f"'\\s+', ' ', 'g'))"
    )


def safe_double_expr(col_sql: str) -> str:
    """Parse formatted numeric strings ('$1,234.50', '€99', '(42.5)', '45%') into finite DOUBLE (never Inf/NaN)."""
    s = normalized_text_expr(col_sql)
    stripped = (
        f"CASE WHEN left({s}, 1) = '(' AND right({s}, 1) = ')' "
        f"THEN concat('-', regexp_replace(substring({s}, 2, length({s}) - 2), '[\\$€£₹,%\\s]', '', 'g')) "
        f"ELSE regexp_replace({s}, '[\\$€£₹,%\\s]', '', 'g') END"
    )
    # CRITICAL: ELSE NULL + isfinite prevents 'Inf'/'NaN'/'infinity' strings from becoming non-finite floats.
    parsed = f"TRY_CAST(CASE WHEN regexp_matches({s}, '{NUMERIC_CLEAN_REGEX}') THEN {stripped} ELSE NULL END AS DOUBLE)"
    return f"CASE WHEN isfinite({parsed}) THEN {parsed} ELSE NULL END"


def safe_bigint_expr(col_sql: str) -> str:
    """Parse strict integer strings (commas, accounting negatives, or '.0') into BIGINT without rounding decimals."""
    s = normalized_text_expr(col_sql)
    stripped = (
        f"CASE WHEN left({s}, 1) = '(' AND right({s}, 1) = ')' "
        f"THEN concat('-', regexp_replace(regexp_replace(substring({s}, 2, length({s}) - 2), ',', '', 'g'), '\\.0+$', '')) "
        f"ELSE regexp_replace(regexp_replace({s}, ',', '', 'g'), '\\.0+$', '') END"
    )
    # CRITICAL: ELSE NULL prevents DuckDB TRY_CAST('1.5' AS BIGINT) from silently rounding decimals to 2.
    return f"TRY_CAST(CASE WHEN regexp_matches({s}, '{BIGINT_CLEAN_REGEX}') THEN {stripped} ELSE NULL END AS BIGINT)"


def _normalize_duckdb_type(raw_type: str) -> str:
    t = raw_type.upper()
    if any(k in t for k in ("TINYINT", "SMALLINT", "INTEGER", "INT", "BIGINT", "HUGEINT")):
        return "BIGINT"
    if any(k in t for k in ("FLOAT", "DOUBLE", "DECIMAL", "NUMERIC", "REAL")):
        return "DOUBLE"
    if "BOOL" in t:
        return "BOOLEAN"
    if "TIMESTAMP" in t or "TIMESTAMPTZ" in t:
        return "TIMESTAMP"
    if t == "DATE":
        return "DATE"
    return "VARCHAR"


def _finite_or_none(val: object) -> float | None:
    if val is None:
        return None
    f = float(val)
    if not math.isfinite(f):
        return None
    return round(f, 6)


def _build_date_coalesce(col_expr: str, patterns: tuple[str, ...]) -> str:
    calls = [f"try_strptime({col_expr}, '{p}')" for p in patterns]
    return f"COALESCE({', '.join(calls)})"


def _non_disguised_predicate(trimmed_expr: str) -> str:
    lower_expr = f"lower({trimmed_expr})"
    quoted_tokens = ", ".join(quote_sql_literal(t) for t in LOWER_DISGUISED_NULL_TOKENS)
    return f"({trimmed_expr} IS NOT NULL AND {trimmed_expr} <> '' AND {lower_expr} NOT IN ({quoted_tokens}))"


def compute_quality_score(
    *,
    columns: list[ColumnProfile],
    exact_duplicate_rate: float,
    drift_event_count: int,
    total_rows: int,
    total_pii_matches: int,
    empty_row_count: int = 0,
) -> float:
    """Deterministic weighted 0-100 dataset quality score used identically before & after cleaning."""
    if not columns or total_rows <= 0:
        return 100.0

    n_cols = len(columns)
    avg_null_rate = sum(c.null_rate for c in columns) / n_cols
    avg_disguised_rate = sum(c.disguised_null_count / total_rows for c in columns) / n_cols
    avg_whitespace_rate = sum(c.whitespace_issue_count / total_rows for c in columns) / n_cols
    mixed_case_ratio = sum(1 for c in columns if c.mixed_case_likelihood) / n_cols
    avg_outlier_rate = (
        sum(c.numeric_stats.iqr_outlier_rate for c in columns if c.numeric_stats) / n_cols
    )
    avg_domain_err_rate = sum(c.domain_invalid_count / total_rows for c in columns) / n_cols
    cluster_col_ratio = sum(1 for c in columns if c.clusterable_variant_count > 0) / n_cols
    empty_row_rate = min(1.0, empty_row_count / max(1, total_rows))
    junk_col_ratio = sum(1 for c in columns if c.is_empty_or_junk) / n_cols
    pii_col_ratio = (
        sum(1 for c in columns if any(s.match_count > 0 for s in c.pii_signals)) / n_cols
    )
    total_pii_rate = min(1.0, total_pii_matches / max(1, total_rows * n_cols))
    type_mismatch_cols = sum(
        1
        for c in columns
        if c.suggested_type is not None and c.suggested_type != c.inferred_type
    )

    null_penalty = min(15.0, avg_null_rate * 20.0)
    disguised_penalty = min(20.0, avg_disguised_rate * 80.0)
    dup_penalty = min(15.0, exact_duplicate_rate * 60.0)
    empty_penalty = min(10.0, empty_row_rate * 40.0 + junk_col_ratio * 10.0)
    drift_penalty = min(10.0, drift_event_count * 3.0)
    hygiene_penalty = min(10.0, avg_whitespace_rate * 50.0 + mixed_case_ratio * 4.0 + cluster_col_ratio * 6.0)
    outlier_penalty = min(12.0, avg_outlier_rate * 60.0 + avg_domain_err_rate * 80.0)
    pii_penalty = min(22.0, pii_col_ratio * 22.0 + total_pii_rate * 12.0)
    type_penalty = min(10.0, type_mismatch_cols * 3.0)

    score = 100.0 - (
        null_penalty
        + disguised_penalty
        + dup_penalty
        + empty_penalty
        + drift_penalty
        + hygiene_penalty
        + outlier_penalty
        + pii_penalty
        + type_penalty
    )
    return round(max(0.0, min(100.0, score)), 1)


def _compact_fingerprint_to_budget(
    fp: DatasetFingerprint,
    max_bytes: int,
) -> DatasetFingerprint:
    """Ensure serialized metadata fingerprint stays strictly under max_bytes."""
    raw = fp.model_dump(by_alias=True, mode="json")
    encoded = json.dumps(raw, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(encoded) <= max_bytes:
        return fp

    for fs in raw["fileSummaries"]:
        fs["columns"] = []
    if len(json.dumps(raw, separators=(",", ":"), ensure_ascii=False).encode("utf-8")) <= max_bytes:
        return DatasetFingerprint.model_validate(raw)

    for col in raw["columns"]:
        col["disguisedNullTokens"] = col["disguisedNullTokens"][:5]
        col["histogramBins"] = col["histogramBins"][:5]
        col["shapePatterns"] = col.get("shapePatterns", [])[:3]
        col["riskReasons"] = [r[:100] for r in col["riskReasons"][:3]]
    if len(json.dumps(raw, separators=(",", ":"), ensure_ascii=False).encode("utf-8")) <= max_bytes:
        return DatasetFingerprint.model_validate(raw)

    for col in raw["columns"]:
        col["histogramBins"] = []
        col["shapePatterns"] = []
    raw["fileSummaries"] = raw["fileSummaries"][:25]
    raw["schemaDrift"] = raw["schemaDrift"][:32]
    return DatasetFingerprint.model_validate(raw)


def _infer_column_type_from_counts(
    *,
    col_name: str,
    valid_count: int,
    bool_hits: int,
    int_hits: int,
    double_hits: int,
    date_hits: int,
    ts_hits: int,
) -> tuple[str, str | None]:
    """Return (inferred_type, suggested_type) from valid non-disguised-null value counts."""
    if valid_count <= 0:
        return "VARCHAR", None

    is_sensitive = is_sensitive_identifier_column(col_name)

    if not is_sensitive and bool_hits / valid_count >= 0.90:
        return "VARCHAR", "BOOLEAN"
    # Never cast to BIGINT if ANY valid numeric value has a non-zero fractional part.
    if not is_sensitive and int_hits > 0 and int_hits == double_hits and int_hits / valid_count >= 0.80:
        return "VARCHAR", "BIGINT"
    if not is_sensitive and double_hits / valid_count >= 0.80:
        return "VARCHAR", "DOUBLE"
    if ts_hits / valid_count >= 0.75:
        return "VARCHAR", "TIMESTAMP"
    if (date_hits + ts_hits) / valid_count >= 0.75:
        return "VARCHAR", "DATE"
    return "VARCHAR", None


def _profile_column_pii(
    conn: duckdb.DuckDBPyConnection,
    table_sql: str,
    col_name: str,
    total_rows: int,
    *,
    effective_type: str = "VARCHAR",
    max_length: int | None = None,
    has_fractional_values: bool = False,
    min_numeric: float | None = None,
) -> list[PiiSignal]:
    """Run RE2-safe, type-aware DuckDB PII detection with Luhn validation (0 raw values returned)."""
    if total_rows <= 0:
        return []
    name_hints = detect_column_name_pii_types(col_name)

    # Never run regex PII on floats/decimals, dates, timestamps, or booleans (kills GPS/distance false positives).
    if effective_type in ("DOUBLE", "DATE", "TIMESTAMP", "BOOLEAN") or has_fractional_values:
        if "date_of_birth" in name_hints and effective_type in ("DATE", "TIMESTAMP"):
            return [
                PiiSignal(
                    pii_type="date_of_birth",
                    match_count=0,
                    match_rate=0.0,
                    confidence="low",
                    detected_by="column_name",
                )
            ]
        return []

    is_bigint = effective_type == "BIGINT"
    if is_bigint:
        if min_numeric is not None and min_numeric < 0 and not name_hints:
            return []
        checked_types: list[PiiType] = [
            t for t in ("credit_card", "phone", "ssn")
            if (t in name_hints or min_numeric is None or min_numeric >= 0)
        ]
        if not checked_types:
            return []
    else:
        checked_types = [
            "email",
            "phone",
            "ssn",
            "credit_card",
            "ip_address",
            "api_key",
        ]
        if "date_of_birth" in name_hints:
            checked_types.append("date_of_birth")

    qcol = quote_ident_readonly(col_name)
    as_str = f"CAST({qcol} AS VARCHAR)"
    luhn_sql = duckdb_luhn_sql_expr(as_str)

    if is_bigint:
        cheap_guards: dict[PiiType, str] = {
            "credit_card": f"(length({as_str}) BETWEEN 13 AND 19 AND {luhn_sql})",
            "phone": f"(length({as_str}) = 10)",
            "ssn": f"(length({as_str}) = 9)",
        }
        select_parts: list[str] = []
        params: list[str] = []
        for ptype in checked_types:
            select_parts.append(f"COUNT(*) FILTER (WHERE {qcol} IS NOT NULL AND {cheap_guards[ptype]})::BIGINT")
    else:
        cheap_guards = {
            "email": f"(length({as_str}) >= 6 AND contains({as_str}, '@') AND contains({as_str}, '.'))",
            "phone": (
                f"(length({as_str}) >= 8 AND (contains({as_str}, '-') OR contains({as_str}, '+') "
                f"OR contains({as_str}, '.') OR contains({as_str}, ' ')))"
            ),
            "ssn": f"(length({as_str}) >= 11 AND contains({as_str}, '-'))",
            "credit_card": f"(length({as_str}) BETWEEN 13 AND 23 AND NOT contains({as_str}, '.') AND {luhn_sql})",
            "ip_address": f"(length({as_str}) >= 7 AND contains({as_str}, '.'))",
            "date_of_birth": f"(length({as_str}) >= 8 AND (contains({as_str}, '-') OR contains({as_str}, '/')))",
            "api_key": f"(length({as_str}) >= 15)",
        }
        select_parts = []
        params = []
        for ptype in checked_types:
            guard = cheap_guards[ptype]
            select_parts.append(
                f"COUNT(*) FILTER (WHERE CASE WHEN {qcol} IS NOT NULL AND {guard} "
                f"THEN regexp_matches({as_str}, ?) ELSE FALSE END)::BIGINT"
            )
            params.append(PII_PATTERNS[ptype])

    row = conn.execute(
        f"SELECT {', '.join(select_parts)} FROM {table_sql}",
        params,
    ).fetchone()
    assert row is not None

    is_long_prose = (max_length or 0) > 128
    signals: list[PiiSignal] = []
    for ptype, count_raw in zip(checked_types, row):
        match_count = int(count_raw or 0)
        name_hit = ptype in name_hints
        match_rate = min(1.0, match_count / total_rows)
        if not name_hit:
            if is_bigint and match_rate < 0.05:
                continue
            if ptype == "phone" and is_long_prose and match_rate < 0.05:
                continue
        if match_count == 0 and not name_hit:
            continue

        if match_count > 0 and name_hit:
            detected_by = "regex_and_name"
            confidence = "high"
        elif match_count > 0:
            detected_by = "regex"
            confidence = "high" if match_rate >= 0.05 or match_count >= 2 else "medium"
        else:
            detected_by = "column_name"
            confidence = "low"

        signals.append(
            PiiSignal(
                pii_type=ptype,
                match_count=match_count,
                match_rate=round(match_rate, 6),
                confidence=confidence,
                detected_by=detected_by,
            )
        )

    return signals[:7]


def _profile_column_shapes_and_code(
    conn: duckdb.DuckDBPyConnection,
    table_sql: str,
    col_name: str,
    valid_pred: str,
    trimmed_expr: str,
    *,
    max_length: int | None,
    valid_count: int,
    pii_present: bool,
) -> tuple[list[ShapePatternCount], bool]:
    """Extract privacy-safe masked shapes (A/a/9, count >= 5, len <= 40) & detect short uppercase codes."""
    del col_name
    if pii_present or valid_count < 5 or (max_length or 0) > 40:
        return [], False
    shape_sql = (
        f"regexp_replace(regexp_replace(regexp_replace({trimmed_expr}, '[A-Z]', 'A', 'g'), "
        "'[a-z]', 'a', 'g'), '[0-9]', '9', 'g')"
    )
    rows = conn.execute(
        f"""
        SELECT {shape_sql} AS __sh, COUNT(*)::BIGINT AS __c
        FROM {table_sql}
        WHERE {valid_pred} AND length({trimmed_expr}) BETWEEN 1 AND 40
        GROUP BY 1
        HAVING COUNT(*) >= 5
        ORDER BY __c DESC, __sh ASC
        LIMIT 6
        """
    ).fetchall()
    shapes = [ShapePatternCount(pattern=str(r[0])[:40], count=int(r[1])) for r in rows]

    is_short_upper_code = False
    if (max_length or 0) <= 12:
        code_row = conn.execute(
            f"""
            SELECT
                COUNT(*)::BIGINT,
                COUNT(*) FILTER (WHERE regexp_matches({trimmed_expr}, '^[A-Z]{{1,4}}$'))::BIGINT
            FROM {table_sql}
            WHERE {valid_pred}
            """
        ).fetchone()
        if code_row and int(code_row[0] or 0) >= 5:
            tot_v, up_v = int(code_row[0]), int(code_row[1] or 0)
            if (up_v / tot_v) >= 0.50:
                is_short_upper_code = True
    return shapes, is_short_upper_code


def _batch_numeric_stats_and_histograms(
    conn: duckdb.DuckDBPyConnection,
    table_sql: str,
    col_specs: list[tuple[str, bool]],
) -> dict[str, tuple[NumericStats | None, list[HistogramBin]]]:
    """Compute quantiles, skew, IQR outliers, and 10-bin histograms for a batch in 2 scans total."""
    if not col_specs:
        return {}
    cte_proj: list[str] = []
    agg_exprs: list[str] = []
    for idx, (col_name, is_typed_numeric) in enumerate(col_specs):
        qcol = quote_ident_readonly(col_name)
        num_expr = f"CAST({qcol} AS DOUBLE)" if is_typed_numeric else safe_double_expr(qcol)
        alias = f"__v{idx}"
        fin = f"({alias} IS NOT NULL AND isfinite({alias}))"
        cte_proj.append(f"{num_expr} AS {alias}")
        agg_exprs.extend(
            [
                f"COUNT(*) FILTER (WHERE {fin})::BIGINT",
                f"MIN({alias}) FILTER (WHERE {fin})",
                f"approx_quantile({alias}, [0.01, 0.25, 0.50, 0.75, 0.99]) FILTER (WHERE {fin})",
                f"MAX({alias}) FILTER (WHERE {fin})",
                f"AVG({alias}) FILTER (WHERE {fin})",
                f"STDDEV_SAMP({alias}) FILTER (WHERE {fin})",
                f"SKEWNESS({alias}) FILTER (WHERE {fin})",
            ]
        )

    row1 = conn.execute(
        f"WITH _qn AS (SELECT {', '.join(cte_proj)} FROM {table_sql}) SELECT {', '.join(agg_exprs)} FROM _qn"
    ).fetchone()
    if row1 is None:
        return {col_name: (None, []) for col_name, _ in col_specs}

    parsed: dict[str, tuple[int, float | None, float | None, float | None, float | None, float | None, float | None, float | None, float | None, float | None, float | None, int]] = {}
    pass2_exprs: list[str] = []
    pass2_params: list[float] = []
    pass2_slices: dict[str, tuple[int | None, tuple[int, int] | None, int, float | None, float | None]] = {}
    cursor = 0

    for idx, (col_name, _is_typed) in enumerate(col_specs):
        base = idx * 7
        cnt = int(row1[base] or 0)
        if cnt == 0:
            continue
        min_v = _finite_or_none(row1[base + 1])
        qs = row1[base + 2] or [None, None, None, None, None]
        p01, p25, p50, p75, p99 = (_finite_or_none(x) for x in qs)
        max_v = _finite_or_none(row1[base + 3])
        mean_v = _finite_or_none(row1[base + 4])
        std_v = _finite_or_none(row1[base + 5])
        skew_v = _finite_or_none(row1[base + 6])
        parsed[col_name] = (cnt, min_v, p01, p25, p50, p75, p99, max_v, mean_v, std_v, skew_v, idx)

        alias = f"__v{idx}"
        fin = f"({alias} IS NOT NULL AND isfinite({alias}))"
        iqr_pos: int | None = None
        if cnt >= 4 and p25 is not None and p75 is not None and (p75 - p25) > 0:
            iqr = p75 - p25
            low = p25 - 1.5 * iqr
            high = p75 + 1.5 * iqr
            iqr_pos = cursor
            pass2_exprs.append(f"COUNT(*) FILTER (WHERE {fin} AND ({alias} < ? OR {alias} > ?))::BIGINT")
            pass2_params.extend([low, high])
            cursor += 1

        hist_span: tuple[int, int] | None = None
        num_bins = 0
        width: float | None = None
        if cnt >= 2 and min_v is not None and max_v is not None and max_v > min_v:
            num_bins = min(10, max(3, int(math.sqrt(cnt))))
            width = (max_v - min_v) / num_bins
            hist_span = (cursor, num_bins)
            for b in range(num_bins):
                pass2_exprs.append(
                    f"COUNT(*) FILTER (WHERE {fin} AND LEAST({num_bins - 1}, GREATEST(0, CAST(floor(({alias} - ?) / ?) AS INTEGER))) = {b})::BIGINT"
                )
                pass2_params.extend([min_v, width])
            cursor += num_bins

        pass2_slices[col_name] = (iqr_pos, hist_span, num_bins, min_v, width)

    row2: tuple[object, ...] | None = None
    if pass2_exprs:
        active_indices = [parsed[c][11] for c in parsed if c in pass2_slices]
        cte2 = ", ".join(cte_proj[i] for i in active_indices)
        row2 = conn.execute(
            f"WITH _qn AS (SELECT {cte2} FROM {table_sql}) SELECT {', '.join(pass2_exprs)} FROM _qn",
            pass2_params,
        ).fetchone()

    out: dict[str, tuple[NumericStats | None, list[HistogramBin]]] = {}
    for col_name, _ in col_specs:
        if col_name not in parsed:
            out[col_name] = (None, [])
            continue
        cnt, min_v, p01, p25, p50, p75, p99, max_v, mean_v, std_v, skew_v, _ = parsed[col_name]
        iqr_pos, hist_span, num_bins, h_min, h_width = pass2_slices[col_name]
        outlier_count = int(row2[iqr_pos] or 0) if (row2 is not None and iqr_pos is not None) else 0
        histogram_bins: list[HistogramBin] = []
        if row2 is not None and hist_span is not None and h_min is not None and h_width is not None:
            start_i, n_b = hist_span
            for b_idx in range(n_b):
                histogram_bins.append(
                    HistogramBin(
                        lower=round(h_min + b_idx * h_width, 4),
                        upper=round(h_min + (b_idx + 1) * h_width, 4),
                        count=int(row2[start_i + b_idx] or 0),
                    )
                )
        stats = NumericStats(
            min=min_v,
            p01=p01,
            p25=p25,
            p50=p50,
            p75=p75,
            p99=p99,
            max=max_v,
            mean=mean_v,
            stddev=std_v,
            skewness=skew_v,
            iqr_outlier_count=outlier_count,
            iqr_outlier_rate=round(min(1.0, outlier_count / cnt), 6),
        )
        out[col_name] = (stats, histogram_bins)
    return out


def _compute_numeric_stats_and_histogram(
    conn: duckdb.DuckDBPyConnection,
    table_sql: str,
    col_name: str,
    *,
    is_typed_numeric: bool,
) -> tuple[NumericStats | None, list[HistogramBin]]:
    """Compute out-of-core quantiles, skewness, IQR outliers, and 10 count-only histogram bins."""
    return _batch_numeric_stats_and_histograms(conn, table_sql, [(col_name, is_typed_numeric)])[col_name]


def _count_domain_invalids(
    conn: duckdb.DuckDBPyConnection,
    table_sql: str,
    col_name: str,
    constraint: DomainConstraint,
    *,
    is_typed_numeric: bool,
    is_typed_date: bool,
) -> int:
    qcol = quote_ident_readonly(col_name)
    if constraint == "not_future_date":
        if is_typed_date:
            d_expr = f"CAST({qcol} AS DATE)"
        else:
            trimmed = normalized_text_expr(qcol)
            d_expr = f"CAST(COALESCE({_build_date_coalesce(trimmed, DATE_PATTERNS + TIMESTAMP_PATTERNS)}, TRY_CAST({trimmed} AS TIMESTAMP)) AS DATE)"
        row = conn.execute(
            f"SELECT COUNT(*)::BIGINT FROM {table_sql} WHERE {d_expr} IS NOT NULL AND {d_expr} > CURRENT_DATE"
        ).fetchone()
        return int(row[0] or 0) if row else 0

    num_expr = f"CAST({qcol} AS DOUBLE)" if is_typed_numeric else safe_double_expr(qcol)
    if constraint == "non_negative":
        cond = f"{num_expr} < 0"
    elif constraint == "age_0_120":
        cond = f"({num_expr} < 0 OR {num_expr} > 120)"
    else:  # percent_0_100
        cond = f"({num_expr} < 0 OR {num_expr} > 100)"
    row = conn.execute(
        f"SELECT COUNT(*)::BIGINT FROM {table_sql} WHERE {num_expr} IS NOT NULL AND isfinite({num_expr}) AND {cond}"
    ).fetchone()
    return int(row[0] or 0) if row else 0


def profile_unified_table(
    conn: duckdb.DuckDBPyConnection,
    table_sql: str,
    *,
    column_types: dict[str, str],
    presence_map: dict[str, int] | None = None,
    total_files: int = 1,
    drift_event_count: int = 0,
    stratified_sample_sql: str | None = None,
) -> tuple[int, int, int, float, list[ColumnProfile], int, int, int, float]:
    """Profile any DuckDB table/view in bounded 8-column batches (used for Pass 1 before & Pass 5 after)."""
    desc_rows = conn.execute(f"DESCRIBE SELECT * FROM {table_sql}").fetchall()
    col_names = [str(r[0]) for r in desc_rows]
    native_types = {str(r[0]): _normalize_duckdb_type(str(r[1])) for r in desc_rows}

    total_row_res = conn.execute(f"SELECT COUNT(*)::BIGINT FROM {table_sql}").fetchone()
    total_rows = int(total_row_res[0] or 0) if total_row_res else 0

    SAMPLE_THRESHOLD_ROWS = 250_000
    BATCH_SIZE = 8
    is_sampled = total_rows > SAMPLE_THRESHOLD_ROWS
    use_approx_distinct = total_rows > 50_000
    sample_table_sql = table_sql
    sample_rows = total_rows
    sample_scale = 1.0
    created_sample = False
    exact_non_nulls: dict[str, int] = {}
    col_scale_map: dict[str, float] = {}

    if is_sampled:
        # 1) Single vectorized scan across all columns for exact non-null counts (eliminates 1.0-null sampling illusions).
        if col_names:
            count_exprs = ", ".join(f"COUNT({quote_ident_readonly(c)})::BIGINT" for c in col_names)
            exact_row = conn.execute(f"SELECT {count_exprs} FROM {table_sql}").fetchone()
            if exact_row is not None:
                exact_non_nulls = {c: int(exact_row[i] or 0) for i, c in enumerate(col_names)}

        if stratified_sample_sql:
            sample_table_sql = stratified_sample_sql
        else:
            # Bounded deterministic Bernoulli stream sample (~250k rows) prevents wide-table OOM under 256-512MB RAM.
            pct = min(100.0, (SAMPLE_THRESHOLD_ROWS * 1.15 / max(1, total_rows)) * 100.0)
            sample_table_sql = "_qprof_sample_250k"
            conn.execute(
                f"""
                CREATE OR REPLACE TEMP TABLE {sample_table_sql} AS
                SELECT * FROM {table_sql} USING SAMPLE {pct:.4f} PERCENT (bernoulli, 42)
                LIMIT {SAMPLE_THRESHOLD_ROWS}
                """
            )
            created_sample = True
        sr = conn.execute(f"SELECT COUNT(*)::BIGINT FROM {sample_table_sql}").fetchone()
        sample_rows = int(sr[0] or 0) if sr else 0
        if sample_rows > 0:
            sample_scale = total_rows / sample_rows

    try:
        # Count exact duplicates (full table <= 250k rows; bounded 10k sample hash-check above 250k rows).
        if is_sampled:
            dup_sample_n = min(sample_rows, 10_000)
            dup_row = conn.execute(
                f"SELECT {dup_sample_n}::BIGINT - (SELECT COUNT(*)::BIGINT FROM (SELECT DISTINCT * FROM (SELECT * FROM {sample_table_sql} LIMIT {dup_sample_n})))"
            ).fetchone()
            exact_dup_count = (
                int(round(max(0, int(dup_row[0] or 0)) * (total_rows / max(1, dup_sample_n))))
                if dup_row
                else 0
            )
        else:
            dup_row = conn.execute(
                f"SELECT COUNT(*)::BIGINT - (SELECT COUNT(*)::BIGINT FROM (SELECT DISTINCT * FROM {table_sql})) FROM {table_sql}"
            ).fetchone()
            exact_dup_count = max(0, int(dup_row[0] or 0)) if dup_row else 0
        exact_dup_rate = round(min(1.0, exact_dup_count / total_rows), 6) if total_rows > 0 else 0.0

        empty_row_count = 0
        if sample_rows > 0 and col_names:
            empty_preds = [
                f"{quote_ident_readonly(c)} IS NULL"
                if native_types.get(c, "VARCHAR") != "VARCHAR"
                else f"NOT {_non_disguised_predicate(normalized_text_expr(quote_ident_readonly(c)))}"
                for c in col_names
            ]
            erow = conn.execute(
                f"SELECT COUNT(*)::BIGINT FROM {sample_table_sql} WHERE {' AND '.join(empty_preds)}"
            ).fetchone()
            empty_row_count = int(round(int(erow[0] or 0) * sample_scale)) if erow else 0

        profiles: list[ColumnProfile] = []
        anomalies_count = 0
        pii_column_count = 0
        total_pii_matches = 0
        num_tokens = len(LOWER_DISGUISED_NULL_TOKENS)

        # Profile columns in batches of 8, precomputing trimmed/lower text ONCE per column in a CTE
        # so DuckDB never repeats RE2 regexp_replace 60x per row per VARCHAR column.
        quoted_disg_list = ", ".join(quote_sql_literal(t) for t in LOWER_DISGUISED_NULL_TOKENS)
        max_disg_len = max((len(t) for t in LOWER_DISGUISED_NULL_TOKENS), default=16)
        for b_start in range(0, len(col_names), BATCH_SIZE):
            batch_cols = col_names[b_start : b_start + BATCH_SIZE]
            cte_proj: list[str] = []
            select_exprs: list[str] = []
            batch_params: list[str] = []
            col_slices: list[tuple[str, int, int]] = []
            cursor = 0

            for bi, col in enumerate(batch_cols):
                qcol = quote_ident_readonly(col)
                native_type = native_types.get(col, "VARCHAR")
                if native_type != "VARCHAR":
                    d_sql = f"approx_count_distinct({qcol})::BIGINT" if use_approx_distinct else f"COUNT(DISTINCT {qcol})::BIGINT"
                    col_exprs = [
                        f"COUNT(*) FILTER (WHERE {qcol} IS NULL)::BIGINT",
                        f"approx_count_distinct({qcol})::BIGINT",
                        "0::BIGINT",
                        d_sql,
                        d_sql,
                        "0::BIGINT",
                        "NULL::INTEGER",
                        "NULL::INTEGER",
                        f"COUNT(*) FILTER (WHERE {qcol} IS NOT NULL)::BIGINT",
                        "0::BIGINT",
                        "0::BIGINT",
                        "0::BIGINT",
                        "0::BIGINT",
                        "0::BIGINT",
                        *(["0::BIGINT"] * (2 + num_tokens)),
                    ]
                    cte_proj.append(qcol)
                    col_slices.append((col, cursor, len(col_exprs)))
                    select_exprs.extend(col_exprs)
                    cursor += len(col_exprs)
                    continue

                raw_a = f"__r{bi}"
                tr_a = f"__t{bi}"
                lo_a = f"__l{bi}"
                as_str = f"CAST({qcol} AS VARCHAR)"
                trimmed_once = normalized_text_expr(qcol)
                cte_proj.append(f"{as_str} AS {raw_a}")
                cte_proj.append(f"{trimmed_once} AS {tr_a}")
                cte_proj.append(f"lower({trimmed_once}) AS {lo_a}")

                valid_pred = f"({tr_a} IS NOT NULL AND {tr_a} <> '' AND NOT (length({lo_a}) <= {max_disg_len} AND {lo_a} IN ({quoted_disg_list})))"
                short_date_guard = f"length({tr_a}) BETWEEN 6 AND 40"
                date_coalesce = f"CASE WHEN {short_date_guard} THEN {_build_date_coalesce(tr_a, DATE_PATTERNS)} ELSE NULL END"
                ts_coalesce = f"CASE WHEN {short_date_guard} THEN {_build_date_coalesce(tr_a, TIMESTAMP_PATTERNS)} ELSE NULL END"
                key_coll_expr = f"CASE WHEN length({tr_a}) <= 128 THEN lower(regexp_replace({tr_a}, '[^A-Za-z0-9]+', '', 'g')) ELSE NULL END"
                # Lightweight numeric checks reusing pre-trimmed __t{bi} with CASE WHEN length guard (avoids RE2 on prose).
                dbl_strip = (
                    f"CASE WHEN left({tr_a}, 1) = '(' AND right({tr_a}, 1) = ')' "
                    f"THEN concat('-', regexp_replace(substring({tr_a}, 2, length({tr_a}) - 2), '[\\$€£₹,%\\s]', '', 'g')) "
                    f"ELSE regexp_replace({tr_a}, '[\\$€£₹,%\\s]', '', 'g') END"
                )
                dbl_parsed = f"CASE WHEN length({tr_a}) <= 40 THEN TRY_CAST(CASE WHEN regexp_matches({tr_a}, '{NUMERIC_CLEAN_REGEX}') THEN {dbl_strip} ELSE NULL END AS DOUBLE) ELSE NULL END"
                bi_strip = (
                    f"CASE WHEN left({tr_a}, 1) = '(' AND right({tr_a}, 1) = ')' "
                    f"THEN concat('-', regexp_replace(regexp_replace(substring({tr_a}, 2, length({tr_a}) - 2), ',', '', 'g'), '\\.0+$', '')) "
                    f"ELSE regexp_replace(regexp_replace({tr_a}, ',', '', 'g'), '\\.0+$', '') END"
                )
                bi_parsed = f"CASE WHEN length({tr_a}) <= 40 THEN TRY_CAST(CASE WHEN regexp_matches({tr_a}, '{BIGINT_CLEAN_REGEX}') THEN {bi_strip} ELSE NULL END AS BIGINT) ELSE NULL END"

                if use_approx_distinct:
                    d_trim_sql = f"approx_count_distinct({tr_a}) FILTER (WHERE {valid_pred})::BIGINT"
                    d_low_sql = f"approx_count_distinct({lo_a}) FILTER (WHERE {valid_pred})::BIGINT"
                    d_key_sql = f"approx_count_distinct({key_coll_expr}) FILTER (WHERE {valid_pred} AND length({tr_a}) <= 128 AND {key_coll_expr} <> '')::BIGINT"
                else:
                    d_trim_sql = f"COUNT(DISTINCT {tr_a}) FILTER (WHERE {valid_pred})::BIGINT"
                    d_low_sql = f"COUNT(DISTINCT {lo_a}) FILTER (WHERE {valid_pred})::BIGINT"
                    d_key_sql = f"COUNT(DISTINCT {key_coll_expr}) FILTER (WHERE {valid_pred} AND length({tr_a}) <= 128 AND {key_coll_expr} <> '')::BIGINT"

                token_agg_sqls = [
                    f"COUNT(*) FILTER (WHERE {raw_a} = '')::BIGINT",
                    f"COUNT(*) FILTER (WHERE {raw_a} <> '' AND {tr_a} = '')::BIGINT",
                ]
                for low_tok in LOWER_DISGUISED_NULL_TOKENS:
                    token_agg_sqls.append(f"COUNT(*) FILTER (WHERE length({lo_a}) <= {max_disg_len} AND {lo_a} = ?)::BIGINT")
                    batch_params.append(low_tok)

                col_exprs = [
                    f"COUNT(*) FILTER (WHERE {raw_a} IS NULL)::BIGINT",
                    f"approx_count_distinct({raw_a})::BIGINT",
                    f"COUNT(*) FILTER (WHERE {raw_a} IS NOT NULL AND {raw_a} <> '' AND {tr_a} <> '' AND {raw_a} <> {tr_a})::BIGINT",
                    d_trim_sql,
                    d_low_sql,
                    d_key_sql,
                    f"MIN(length({raw_a})) FILTER (WHERE {raw_a} IS NOT NULL)",
                    f"MAX(length({raw_a})) FILTER (WHERE {raw_a} IS NOT NULL)",
                    f"COUNT(*) FILTER (WHERE {valid_pred})::BIGINT",
                    f"COUNT(*) FILTER (WHERE {valid_pred} AND length({tr_a}) <= 5 AND regexp_matches({tr_a}, '{BOOL_CLEAN_REGEX}'))::BIGINT",
                    f"COUNT(*) FILTER (WHERE {valid_pred} AND length({tr_a}) <= 40 AND {bi_parsed} IS NOT NULL)::BIGINT",
                    f"COUNT(*) FILTER (WHERE {valid_pred} AND length({tr_a}) <= 40 AND isfinite({dbl_parsed}))::BIGINT",
                    f"COUNT(*) FILTER (WHERE {valid_pred} AND {short_date_guard} AND {date_coalesce} IS NOT NULL)::BIGINT",
                    f"COUNT(*) FILTER (WHERE {valid_pred} AND {short_date_guard} AND ({ts_coalesce} IS NOT NULL OR (regexp_matches({tr_a}, '[:T]') AND TRY_CAST({tr_a} AS TIMESTAMP) IS NOT NULL)))::BIGINT",
                    *token_agg_sqls,
                ]
                col_slices.append((col, cursor, len(col_exprs)))
                select_exprs.extend(col_exprs)
                cursor += len(col_exprs)

            batch_row = conn.execute(
                f"WITH _qb AS (SELECT {', '.join(cte_proj)} FROM {sample_table_sql}) SELECT {', '.join(select_exprs)} FROM _qb",
                batch_params,
            ).fetchone()
            assert batch_row is not None

            # Precompute numeric stats/histograms for ALL numeric columns in this 8-col batch in 2 scans total.
            numeric_specs: list[tuple[str, bool]] = []
            batch_parsed: list[tuple[str, str, str, str, str, int, int, int, int, int, int, int | None, int | None, int, int, int, int, int, list[DisguisedNullCount], int, str, str | None]] = []
            for col, start_i, width in col_slices:
                stats_row = batch_row[start_i : start_i + width]
                native_type = native_types.get(col, "VARCHAR")
                is_typed_numeric = native_type in ("BIGINT", "DOUBLE")
                null_raw = int(stats_row[0] or 0)
                sample_non_null = max(0, sample_rows - null_raw)
                exact_non_null = exact_non_nulls.get(col)
                if is_sampled and exact_non_null is not None:
                    null_count = max(0, total_rows - exact_non_null)
                    col_scale = (exact_non_null / sample_non_null) if sample_non_null > 0 else sample_scale
                else:
                    null_count = int(round(null_raw * sample_scale)) if is_sampled else null_raw
                    col_scale = sample_scale
                col_scale_map[col] = col_scale

                approx_distinct = int(stats_row[1] or 0)
                ws_raw = int(stats_row[2] or 0)
                whitespace_issues = int(round(ws_raw * col_scale)) if is_sampled else ws_raw
                distinct_trimmed = int(stats_row[3] or 0)
                distinct_lower = int(stats_row[4] or 0)
                distinct_key_coll = int(stats_row[5] or 0)
                min_len = int(stats_row[6]) if stats_row[6] is not None else None
                max_len = int(stats_row[7]) if stats_row[7] is not None else None
                valid_count = int(stats_row[8] or 0)
                bool_hits = int(stats_row[9] or 0)
                int_hits = int(stats_row[10] or 0)
                double_hits = int(stats_row[11] or 0)
                date_hits = int(stats_row[12] or 0)
                ts_hits = int(stats_row[13] or 0)

                token_counts_raw = stats_row[14 : 14 + 2 + num_tokens]
                all_keys_ordered = ("", " ") + LOWER_DISGUISED_NULL_TOKENS
                disguised_items: list[DisguisedNullCount] = []
                disguised_total = 0
                for key_tok, cnt_raw in zip(all_keys_ordered, token_counts_raw):
                    cnt_sample = int(cnt_raw or 0)
                    if cnt_sample > 0:
                        cnt = int(round(cnt_sample * col_scale)) if is_sampled else cnt_sample
                        canonical = key_tok if key_tok in ("", " ") else _CANONICAL_TOKEN_BY_LOWER[key_tok]
                        disguised_total += cnt
                        disguised_items.append(DisguisedNullCount(token=canonical, count=cnt))  # type: ignore[arg-type]
                disguised_items.sort(key=lambda item: item.count, reverse=True)
                disguised_items = disguised_items[:12]

                if native_type != "VARCHAR":
                    col_inferred = native_type
                    suggested_type = None
                else:
                    col_inferred, suggested_type = _infer_column_type_from_counts(
                        col_name=col,
                        valid_count=valid_count,
                        bool_hits=bool_hits,
                        int_hits=int_hits,
                        double_hits=double_hits,
                        date_hits=date_hits,
                        ts_hits=ts_hits,
                    )

                if is_typed_numeric or suggested_type in ("BIGINT", "DOUBLE") or (
                    not is_sensitive_identifier_column(col)
                    and valid_count >= 4
                    and double_hits / max(1, valid_count) >= 0.80
                ):
                    numeric_specs.append((col, is_typed_numeric))

                qcol = quote_ident_readonly(col)
                trimmed = normalized_text_expr(qcol)
                batch_parsed.append(
                    (
                        col,
                        native_type,
                        trimmed,
                        f"lower({trimmed})",
                        _non_disguised_predicate(trimmed),
                        null_count,
                        approx_distinct,
                        whitespace_issues,
                        distinct_trimmed,
                        distinct_lower,
                        distinct_key_coll,
                        min_len,
                        max_len,
                        valid_count,
                        bool_hits,
                        int_hits,
                        double_hits,
                        date_hits,
                        disguised_items,
                        disguised_total,
                        col_inferred,
                        suggested_type,
                    )
                )

            batched_num_stats = _batch_numeric_stats_and_histograms(conn, sample_table_sql, numeric_specs)

            for (
                col,
                native_type,
                trimmed,
                lower_trimmed,
                valid_pred,
                null_count,
                approx_distinct,
                whitespace_issues,
                distinct_trimmed,
                distinct_lower,
                distinct_key_coll,
                min_len,
                max_len,
                valid_count,
                bool_hits,
                int_hits,
                double_hits,
                date_hits,
                disguised_items,
                disguised_total,
                col_inferred,
                suggested_type,
            ) in batch_parsed:
                is_typed_numeric = native_type in ("BIGINT", "DOUBLE")
                is_typed_date = native_type in ("DATE", "TIMESTAMP")
                del bool_hits, date_hits
                effective_type = suggested_type or col_inferred

                col_scale = col_scale_map.get(col, sample_scale)
                numeric_stats, histogram_bins = batched_num_stats.get(col, (None, []))
                if is_sampled and numeric_stats is not None:
                    numeric_stats = numeric_stats.model_copy(
                        update={"iqr_outlier_count": int(round(numeric_stats.iqr_outlier_count * col_scale))}
                    )

                pii_signals = (
                    _profile_column_pii(
                        conn,
                        sample_table_sql,
                        col,
                        sample_rows,
                        effective_type=effective_type,
                        max_length=max_len,
                        has_fractional_values=(double_hits > int_hits),
                        min_numeric=(numeric_stats.min if numeric_stats else None),
                    )
                    if (native_type == "VARCHAR" or native_type == "BIGINT")
                    else []
                )
                if pii_signals:
                    if is_sampled:
                        pii_signals = [
                            s.model_copy(update={"match_count": int(round(s.match_count * col_scale))})
                            for s in pii_signals
                        ]
                    pii_column_count += 1
                    total_pii_matches += sum(s.match_count for s in pii_signals)

                shape_patterns: list[ShapePatternCount] = []
                is_short_upper_code = False
                if effective_type == "VARCHAR" and not pii_signals and (max_len or 0) <= 40:
                    shape_patterns, is_short_upper_code = _profile_column_shapes_and_code(
                        conn,
                        sample_table_sql,
                        col,
                        valid_pred,
                        trimmed,
                        max_length=max_len,
                        valid_count=valid_count,
                        pii_present=bool(pii_signals),
                    )

                domain_invalid_count = 0
                domain_constraint = detect_domain_constraint(col, effective_type)
                if domain_constraint is not None and not pii_signals:
                    di_raw = _count_domain_invalids(
                        conn,
                        sample_table_sql,
                        col,
                        domain_constraint,
                        is_typed_numeric=is_typed_numeric,
                        is_typed_date=is_typed_date,
                    )
                    domain_invalid_count = int(round(di_raw * col_scale)) if is_sampled else di_raw

                null_rate = round(min(1.0, null_count / total_rows), 6) if total_rows > 0 else 0.0
                cardinality_ratio = (
                    round(min(1.0, approx_distinct / sample_rows), 6) if sample_rows > 0 else 0.0
                )

                dominant_value_share: float | None = None
                if (
                    not pii_signals
                    and effective_type == "VARCHAR"
                    and valid_count >= 10
                    and 1 <= distinct_trimmed <= 30
                    and (max_len or 0) <= 128
                ):
                    top_cnt_row = conn.execute(
                        f"""
                        SELECT MAX(c)::BIGINT FROM (
                            SELECT COUNT(*)::BIGINT AS c
                            FROM {sample_table_sql}
                            WHERE {valid_pred}
                            GROUP BY {lower_trimmed}
                        )
                        """
                    ).fetchone()
                    if top_cnt_row and top_cnt_row[0]:
                        dominant_value_share = round(min(1.0, int(top_cnt_row[0]) / valid_count), 4)

                pii_types_here = {s.pii_type for s in pii_signals}
                is_long_text = (max_len or 0) > 128
                skip_case = (
                    bool(pii_types_here & {"email", "api_key", "ssn", "credit_card", "ip_address"})
                    or effective_type in ("BIGINT", "DOUBLE", "DATE", "TIMESTAMP", "BOOLEAN")
                    or is_long_text
                )
                if use_approx_distinct:
                    mixed_case_likelihood = (not skip_case) and (distinct_trimmed > max(1, int(distinct_lower * 1.02)))
                else:
                    mixed_case_likelihood = (not skip_case) and (distinct_trimmed > distinct_lower)
                clusterable_variant_count = (
                    0
                    if (skip_case or distinct_key_coll == 0 or distinct_trimmed > 500)
                    else max(0, distinct_trimmed - distinct_key_coll)
                )
                if use_approx_distinct and clusterable_variant_count <= max(1, int(distinct_trimmed * 0.02)):
                    clusterable_variant_count = 0

                col_lower = col.strip().lower()
                effective_missing_rate = (null_count + disguised_total) / total_rows if total_rows > 0 else 0.0
                is_empty_or_junk = (
                    col_lower.startswith("unnamed:")
                    or col_lower.startswith("unnamed ")
                    or (total_rows > 0 and effective_missing_rate >= 0.95)
                    or (total_rows >= 10 and valid_count > 0 and distinct_trimmed <= 1)
                )

                col_tokens = _header_tokens(col)
                is_key_candidate = (
                    bool(col_tokens & _KEY_TOKENS)
                    and valid_count >= 5
                    and effective_missing_rate <= 0.15
                    and 0.70 <= (distinct_trimmed / max(1, valid_count)) < 1.0
                )

                risk_reasons: list[str] = []
                risk_rank = 0

                def bump(rank: int, reason: str) -> None:
                    nonlocal risk_rank
                    if rank > risk_rank:
                        risk_rank = rank
                    if len(risk_reasons) < 6:
                        risk_reasons.append(reason[:160])

                if pii_signals:
                    top_pii = ", ".join(s.pii_type for s in pii_signals)
                    if any(s.pii_type in ("ssn", "credit_card", "api_key") and s.match_count > 0 for s in pii_signals):
                        bump(3, f"High-sensitivity PII detected ({top_pii})")
                    elif any(s.match_count > 0 for s in pii_signals):
                        bump(2, f"PII detected ({top_pii})")
                    else:
                        bump(1, f"PII column name heuristic ({top_pii})")
                    anomalies_count += sum(max(1, s.match_count) for s in pii_signals)

                if is_empty_or_junk:
                    bump(2, "Empty, sparse (>=95% missing), constant, or Unnamed index column")
                    anomalies_count += 1

                if disguised_total > 0:
                    bump(
                        2 if disguised_total / max(1, total_rows) >= 0.05 else 1,
                        f"{disguised_total} disguised null token(s)",
                    )
                    anomalies_count += disguised_total

                if domain_invalid_count > 0:
                    bump(2, f"{domain_invalid_count} domain-invalid value(s) ({domain_constraint})")
                    anomalies_count += domain_invalid_count

                if whitespace_issues > 0:
                    bump(1, f"{whitespace_issues} whitespace/control-char value(s)")
                    anomalies_count += whitespace_issues

                if mixed_case_likelihood:
                    bump(1, "Inconsistent casing across distinct values")
                    anomalies_count += 1

                if clusterable_variant_count > 0:
                    bump(1, f"{clusterable_variant_count} spelling/punctuation variant(s) clusterable")
                    anomalies_count += clusterable_variant_count

                if suggested_type and suggested_type != col_inferred:
                    bump(1, f"Stored as {col_inferred}, suggested cast to {suggested_type}")
                    anomalies_count += 1

                if numeric_stats and numeric_stats.iqr_outlier_count > 0 and not is_non_continuous_numeric_column(col):
                    bump(
                        2 if numeric_stats.iqr_outlier_rate >= 0.05 else 1,
                        f"{numeric_stats.iqr_outlier_count} numeric IQR outlier(s)",
                    )
                    anomalies_count += numeric_stats.iqr_outlier_count

                if dominant_value_share is not None and dominant_value_share >= 0.85:
                    bump(1, f"High class imbalance / bias ({dominant_value_share * 100:.0f}% dominant value)")

                if null_rate >= 0.30:
                    bump(2, f"High null rate ({null_rate * 100:.1f}%)")
                elif null_rate >= 0.10:
                    bump(1, f"Elevated null rate ({null_rate * 100:.1f}%)")

                present_in = presence_map.get(col, total_files) if presence_map else total_files
                if present_in < total_files:
                    bump(1, f"Present in {present_in}/{total_files} files")

                risk_level_map = ("low", "medium", "high", "critical")
                profiles.append(
                    ColumnProfile(
                        name=col[:128],
                        inferred_type=col_inferred,
                        suggested_type=suggested_type,
                        present_in_files=max(1, min(present_in, total_files)),
                        total_files=max(1, total_files),
                        null_count=null_count,
                        null_rate=null_rate,
                        disguised_null_count=disguised_total,
                        disguised_null_tokens=disguised_items,
                        approx_distinct=approx_distinct,
                        cardinality_ratio=cardinality_ratio,
                        whitespace_issue_count=whitespace_issues,
                        mixed_case_likelihood=mixed_case_likelihood,
                        min_length=min_len,
                        max_length=max_len,
                        numeric_stats=numeric_stats,
                        histogram_bins=histogram_bins,
                        domain_invalid_count=domain_invalid_count,
                        clusterable_variant_count=clusterable_variant_count,
                        dominant_value_share=dominant_value_share,
                        is_key_candidate=is_key_candidate,
                        is_empty_or_junk=is_empty_or_junk,
                        has_fractional_values=(double_hits > int_hits),
                        is_short_upper_code=is_short_upper_code,
                        shape_patterns=shape_patterns,
                        pii_signals=pii_signals,
                        risk_level=risk_level_map[risk_rank],
                        risk_reasons=risk_reasons,
                    )
                )

        score = compute_quality_score(
            columns=profiles,
            exact_duplicate_rate=exact_dup_rate,
            drift_event_count=drift_event_count,
            total_rows=total_rows,
            total_pii_matches=total_pii_matches,
            empty_row_count=empty_row_count,
        )
        anomalies_count += exact_dup_count + empty_row_count + drift_event_count

        return (
            total_rows,
            empty_row_count,
            exact_dup_count,
            exact_dup_rate,
            profiles,
            anomalies_count,
            pii_column_count,
            total_pii_matches,
            score,
        )
    finally:
        if created_sample:
            conn.execute(f"DROP TABLE IF EXISTS {sample_table_sql}")


def _discover_algebraic_invariants(
    conn: duckdb.DuckDBPyConnection,
    table_sql: str,
    columns: list[ColumnProfile],
    total_rows: int,
) -> list[AlgebraicInvariant]:
    """Discover row-level a * b == c and a + b == c equations purely inside DuckDB (0 raw values exposed)."""
    if total_rows < 10:
        return []
    num_cols = [
        c.name
        for c in columns
        if not c.is_empty_or_junk
        and not c.pii_signals
        and (c.suggested_type or c.inferred_type) in ("BIGINT", "DOUBLE")
        and not is_sensitive_identifier_column(c.name)
    ][:12]
    if len(num_cols) < 3:
        return []

    # Materialize clean numeric projections using a reservoir sample for unbiased fast scanning.
    aliases = {col: f"__n{i}" for i, col in enumerate(num_cols)}
    proj = ", ".join(
        f"{safe_double_expr(quote_ident_readonly(col))} AS {aliases[col]}"
        for col in num_cols
    )
    sample_sql = " USING SAMPLE 20000 ROWS (reservoir, 42)" if total_rows > 20_000 else ""
    conn.execute(f"CREATE OR REPLACE TEMP TABLE _qalg_probe AS SELECT {proj} FROM {table_sql}{sample_sql}")
    found: list[AlgebraicInvariant] = []
    try:
        for ci, col_c in enumerate(num_cols):
            ac = aliases[col_c]
            agg_parts: list[str] = []
            meta_list: list[tuple[str, str, str]] = []
            for i, col_a in enumerate(num_cols):
                if i == ci:
                    continue
                aa = aliases[col_a]
                for j in range(i + 1, len(num_cols)):
                    if j == ci:
                        continue
                    col_b = num_cols[j]
                    ab = aliases[col_b]
                    for op in ("multiply", "add"):
                        pred = f"({aa} * {ab})" if op == "multiply" else f"({aa} + {ab})"
                        triv_expr = (
                            f"(abs({aa}) <= 1e-6 OR abs({ab}) <= 1e-6 OR abs({ac}) <= 1e-6 OR abs({aa} - 1.0) <= 1e-6 OR abs({ab} - 1.0) <= 1e-6)"
                            if op == "multiply"
                            else f"(abs({aa}) <= 1e-6 OR abs({ab}) <= 1e-6)"
                        )
                        rec_a_expr = (
                            f"({aa} IS NULL AND {ab} IS NOT NULL AND {ac} IS NOT NULL AND abs({ab}) > 1e-9)"
                            if op == "multiply"
                            else f"({aa} IS NULL AND {ab} IS NOT NULL AND {ac} IS NOT NULL)"
                        )
                        rec_b_expr = (
                            f"({ab} IS NULL AND {aa} IS NOT NULL AND {ac} IS NOT NULL AND abs({aa}) > 1e-9)"
                            if op == "multiply"
                            else f"({ab} IS NULL AND {aa} IS NOT NULL AND {ac} IS NOT NULL)"
                        )
                        agg_parts.extend(
                            [
                                f"COUNT(*) FILTER (WHERE {aa} IS NOT NULL AND {ab} IS NOT NULL AND {ac} IS NOT NULL)::BIGINT",
                                f"COUNT(*) FILTER (WHERE {aa} IS NOT NULL AND {ab} IS NOT NULL AND {ac} IS NOT NULL AND abs({pred} - {ac}) <= GREATEST(1e-4, abs({pred}) * 1e-4))::BIGINT",
                                f"COUNT(*) FILTER (WHERE {aa} IS NOT NULL AND {ab} IS NOT NULL AND {ac} IS NOT NULL AND {triv_expr})::BIGINT",
                                f"COUNT(*) FILTER (WHERE {rec_a_expr})::BIGINT",
                                f"COUNT(*) FILTER (WHERE {rec_b_expr})::BIGINT",
                                f"COUNT(*) FILTER (WHERE {ac} IS NULL AND {aa} IS NOT NULL AND {ab} IS NOT NULL)::BIGINT",
                            ]
                        )
                        meta_list.append((op, col_a, col_b))
            if not agg_parts:
                continue
            row = conn.execute(f"SELECT {', '.join(agg_parts)} FROM _qalg_probe").fetchone()
            if not row:
                continue
            for idx_m, (op, col_a, col_b) in enumerate(meta_list):
                base = idx_m * 6
                complete, matches, trivial, rec_a, rec_b, rec_c = (int(row[base + k] or 0) for k in range(6))
                if complete < 10 or (complete - trivial) < 5 or (trivial / complete) > 0.90:
                    continue
                rate = matches / complete
                if rate >= 0.98:
                    # Confirm both exact recoverable counts AND full-table match rate on table_sql.
                    qa, qb, qc = quote_ident_readonly(col_a), quote_ident_readonly(col_b), quote_ident_readonly(col_c)
                    ea, eb, ec = safe_double_expr(qa), safe_double_expr(qb), safe_double_expr(qc)
                    full_pred = f"({ea} * {eb})" if op == "multiply" else f"({ea} + {eb})"
                    ra_e = f"({ea} IS NULL AND {eb} IS NOT NULL AND {ec} IS NOT NULL AND abs({eb}) > 1e-9)" if op == "multiply" else f"({ea} IS NULL AND {eb} IS NOT NULL AND {ec} IS NOT NULL)"
                    rb_e = f"({eb} IS NULL AND {ea} IS NOT NULL AND {ec} IS NOT NULL AND abs({ea}) > 1e-9)" if op == "multiply" else f"({eb} IS NULL AND {ea} IS NOT NULL AND {ec} IS NOT NULL)"
                    rc_full = conn.execute(
                        f"""
                        SELECT
                            COUNT(*) FILTER (WHERE {ea} IS NOT NULL AND {eb} IS NOT NULL AND {ec} IS NOT NULL)::BIGINT,
                            COUNT(*) FILTER (WHERE {ea} IS NOT NULL AND {eb} IS NOT NULL AND {ec} IS NOT NULL AND abs({full_pred} - {ec}) <= GREATEST(1e-4, abs({full_pred}) * 1e-4))::BIGINT,
                            COUNT(*) FILTER (WHERE {ra_e})::BIGINT,
                            COUNT(*) FILTER (WHERE {rb_e})::BIGINT,
                            COUNT(*) FILTER (WHERE {ec} IS NULL AND {ea} IS NOT NULL AND {eb} IS NOT NULL)::BIGINT
                        FROM {table_sql}
                        """
                    ).fetchone()
                    if rc_full:
                        f_comp, f_match, rec_a, rec_b, rec_c = (int(rc_full[k] or 0) for k in range(5))
                        if f_comp < 10 or (f_match / f_comp) < 0.98:
                            continue
                        complete = f_comp
                        rate = f_match / f_comp
                    found.append(
                        AlgebraicInvariant(
                            op=op,  # type: ignore[arg-type]
                            col_a=col_a,
                            col_b=col_b,
                            col_c=col_c,
                            complete_rows=complete,
                            match_rate=round(rate, 6),
                            recoverable_a=rec_a,
                            recoverable_b=rec_b,
                            recoverable_c=rec_c,
                        )
                    )
    finally:
        conn.execute("DROP TABLE IF EXISTS _qalg_probe")
    return found[:24]


def _discover_functional_dependencies(
    conn: duckdb.DuckDBPyConnection,
    table_sql: str,
    columns: list[ColumnProfile],
    total_rows: int,
) -> list[FunctionalDependency]:
    """Discover 100%-pure N:1 / 1:1 functional dependencies X -> Y purely inside DuckDB (0 raw literals exposed)."""
    if total_rows < 20:
        return []
    det_candidates = [
        c
        for c in columns
        if not c.is_empty_or_junk
        and not c.pii_signals
        and not c.is_key_candidate
        and (c.suggested_type or c.inferred_type) == "VARCHAR"
        and 2 <= c.approx_distinct <= 500
        and (c.max_length or 0) <= 128
    ][:12]
    dep_candidates = [
        c
        for c in columns
        if not c.is_empty_or_junk
        and not c.pii_signals
        and not c.is_key_candidate
        and (c.suggested_type or c.inferred_type) in ("VARCHAR", "BIGINT", "DOUBLE")
        and (c.max_length or 0) <= 128
    ][:16]
    found: list[FunctionalDependency] = []

    for det in det_candidates:
        qdet = quote_ident_readonly(det.name)
        det_trim = normalized_text_expr(qdet)
        det_low = f"lower({det_trim})"
        det_valid = _non_disguised_predicate(det_trim)
        for dep in dep_candidates:
            if dep.name == det.name:
                continue
            qdep = quote_ident_readonly(dep.name)
            dep_eff = dep.suggested_type or dep.inferred_type
            if dep_eff in ("BIGINT", "DOUBLE"):
                dep_norm = f"CAST({safe_double_expr(qdep)} AS VARCHAR)"
                dep_valid = f"({safe_double_expr(qdep)} IS NOT NULL AND isfinite({safe_double_expr(qdep)}))"
            else:
                dt = normalized_text_expr(qdep)
                dl = f"lower({dt})"
                dep_norm = dl
                dep_valid = _non_disguised_predicate(dt)

            row = conn.execute(
                f"""
                WITH pairs AS (
                    SELECT {det_low} AS __x, {dep_norm} AS __y
                    FROM {table_sql}
                    WHERE {det_valid} AND {dep_valid}
                ),
                fwd AS (
                    SELECT __x, COUNT(DISTINCT __y)::BIGINT AS ycnt
                    FROM pairs
                    GROUP BY __x
                ),
                rev AS (
                    SELECT __y, COUNT(DISTINCT __x)::BIGINT AS xcnt
                    FROM pairs
                    GROUP BY __y
                )
                SELECT
                    (SELECT COUNT(*)::BIGINT FROM pairs),
                    (SELECT COUNT(*)::BIGINT FROM fwd),
                    (SELECT COUNT(*) FILTER (WHERE ycnt = 1)::BIGINT FROM fwd),
                    (SELECT COUNT(*)::BIGINT FROM rev),
                    (SELECT COUNT(*) FILTER (WHERE xcnt = 1)::BIGINT FROM rev)
                """
            ).fetchone()
            if not row:
                continue
            complete, dist_x, pure_x, dist_y, rev_uniq = (int(v or 0) for v in row)
            if complete < 20 or dist_x < 2 or dist_y < 2:
                continue
            if (complete / dist_x) < 2.0:
                continue
            purity = pure_x / dist_x
            if purity < 1.0:
                continue

            rec_row = conn.execute(
                f"""
                WITH valid_pairs AS (
                    SELECT {det_low} AS __x, {dep_norm} AS __y
                    FROM {table_sql}
                    WHERE {det_valid} AND {dep_valid}
                ),
                fwd_keys AS (SELECT DISTINCT __x FROM valid_pairs),
                rev_uniq_keys AS (
                    SELECT __y FROM valid_pairs GROUP BY __y HAVING COUNT(DISTINCT __x) = 1
                )
                SELECT
                    (SELECT COUNT(*)::BIGINT FROM {table_sql} WHERE {det_valid} AND NOT ({dep_valid}) AND {det_low} IN (SELECT __x FROM fwd_keys)),
                    (SELECT COUNT(*)::BIGINT FROM {table_sql} WHERE NOT ({det_valid}) AND {dep_valid} AND {dep_norm} IN (SELECT __y FROM rev_uniq_keys))
                """
            ).fetchone()
            rec_dep = int(rec_row[0] or 0) if rec_row else 0
            rec_det = int(rec_row[1] or 0) if rec_row else 0
            found.append(
                FunctionalDependency(
                    determinant=det.name,
                    dependent=dep.name,
                    complete_rows=complete,
                    distinct_determinants=dist_x,
                    purity=round(purity, 6),
                    reverse_unique_count=rev_uniq,
                    recoverable_dependent=rec_dep,
                    recoverable_determinant_unique=rec_det,
                )
            )
    return found[:24]


def _stage_file_to_parquet(
    conn: duckdb.DuckDBPyConnection,
    uri: str,
    file_format: str,
    staged_pq: Path,
    *,
    source_name: str | None = None,
    single_thread: bool = True,
    row_group_size: int = 50_000,
    row_group_size_bytes: str = "16MB",
) -> None:
    """Stage CSV/TSV/GZ into local Zstd Parquet once for bounded RAM & zero repeated S3 scans."""
    reader = build_reader_sql(uri, file_format, all_varchar=True, source_name=source_name)  # type: ignore[arg-type]
    opts = f"(FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE {int(row_group_size)}, ROW_GROUP_SIZE_BYTES '{row_group_size_bytes}')"
    try:
        with single_thread_copy(conn, enabled=single_thread):
            conn.execute(f"COPY (SELECT * FROM {reader}) TO {quote_sql_literal(staged_pq.as_posix())} {opts}")
    except duckdb.Error:
        np_reader = reader.replace("auto_detect=true)", "auto_detect=true, parallel=false)")
        try:
            with single_thread_copy(conn, enabled=single_thread):
                conn.execute(f"COPY (SELECT * FROM {np_reader}) TO {quote_sql_literal(staged_pq.as_posix())} {opts}")
        except duckdb.Error:
            if file_format not in ("csv", "tsv", "gz"):
                raise
            permissive_reader = np_reader.replace("ignore_errors=false", "ignore_errors=true")
            with single_thread_copy(conn, enabled=single_thread):
                conn.execute(f"COPY (SELECT * FROM {permissive_reader}) TO {quote_sql_literal(staged_pq.as_posix())} {opts}")


def cluster_schema_groups(
    file_column_sets: list[set[str]],
    *,
    jaccard_threshold: float = 0.40,
) -> list[list[int]]:
    """Group file indices into compatible table schemas via connected-component header overlap."""
    n = len(file_column_sets)
    if n <= 1:
        return [list(range(n))] if n == 1 else []

    non_empty_indices = [i for i, cols in enumerate(file_column_sets) if cols]
    empty_indices = [i for i, cols in enumerate(file_column_sets) if not cols]
    if not non_empty_indices:
        return [list(range(n))]

    adj: dict[int, set[int]] = {i: set() for i in non_empty_indices}
    for pos_a, i in enumerate(non_empty_indices):
        ca = file_column_sets[i]
        for j in non_empty_indices[pos_a + 1 :]:
            cb = file_column_sets[j]
            union_sz = len(ca | cb)
            if union_sz > 0 and (len(ca & cb) / union_sz) >= jaccard_threshold:
                adj[i].add(j)
                adj[j].add(i)

    visited: set[int] = set()
    groups: list[list[int]] = []
    for i in non_empty_indices:
        if i in visited:
            continue
        stack = [i]
        comp: list[int] = []
        visited.add(i)
        while stack:
            cur = stack.pop()
            comp.append(cur)
            for nxt in adj[cur]:
                if nxt not in visited:
                    visited.add(nxt)
                    stack.append(nxt)
        groups.append(sorted(comp))

    if empty_indices and groups:
        groups[0].extend(empty_indices)
        groups[0].sort()
    return groups


def classify_schema_compatibility(
    file_summaries: list[FileSummaryStats],
    drift_events: list[SchemaDriftEvent],
) -> Literal["uniform", "minor_drift", "disjoint_tables"]:
    """Classify multi-file schemas as uniform, minor_drift, or disjoint relational tables."""
    if len(file_summaries) <= 1:
        return "uniform"
    groups = cluster_schema_groups([set(fs.columns) for fs in file_summaries])
    if len(groups) > 1:
        return "disjoint_tables"
    if drift_events:
        return "minor_drift"
    return "uniform"


def build_unified_raw_view(
    conn: duckdb.DuckDBPyConnection,
    storage: StorageBackend,
    files: list[InputManifestFile],
    *,
    view_name: str = "unified_raw",
    temp_dir: Path | None = None,
    single_thread: bool = True,
    row_group_size: int = 50_000,
    row_group_size_bytes: str = "16MB",
    progress_cb: Callable[[int, str, str], None] | None = None,
    out_file_selects: list[tuple[str, int, list[str], str]] | None = None,
) -> tuple[list[FileSummaryStats], list[SchemaDriftEvent], dict[str, int], dict[str, str]]:
    """Inspect every file (incl. streaming .zip/.gz), strip UTF-8 BOM from headers, compute drift, and union."""
    from pathlib import Path
    import tempfile

    file_summaries: list[FileSummaryStats] = []
    per_file_columns: list[tuple[InputManifestFile, list[str]]] = []
    col_presence: Counter[str] = Counter()
    col_observed_types: dict[str, set[str]] = {}
    col_type_files: dict[str, list[str]] = {}
    union_selects: list[str] = []

    norm_dir = (temp_dir / "_qnorm_inputs") if temp_dir is not None else Path(tempfile.mkdtemp(prefix="qnorm_"))

    # Expand any .zip archives via streaming extract -> Parquet stage -> immediate delete.
    expanded_items: list[tuple[InputManifestFile, str, str]] = []  # (manifest_file, uri, effective_format)
    for f_idx, f in enumerate(files):
        if f.file_format == "zip":
            norm_dir.mkdir(parents=True, exist_ok=True)
            dl_zip = norm_dir / f"arc_{f_idx}.zip"
            if isinstance(storage, LocalStorageBackend):
                zip_path = storage.resolve_path(f.object_key)
                owns_zip = False
            elif isinstance(storage, S3StorageBackend):
                storage._client.download_file(storage.bucket, f.object_key, str(dl_zip))
                zip_path = dl_zip
                owns_zip = True
            else:
                raise ValueError("Unsupported storage backend for ZIP archive.")

            try:
                inspection = inspect_zip_local(zip_path)
                for e_idx, entry in enumerate(inspection.entries):
                    extracted = norm_dir / f"zip_{f_idx}_{e_idx}_{Path(entry.relative_path).name}"
                    extract_zip_member_streaming(zip_path, entry.relative_path, extracted)
                    child_uri = extracted.as_posix()
                    child_fmt: str = entry.inner_format
                    try:
                        if child_fmt == "xlsx":
                            mat = materialize_robust_tabular_csv(extracted, "xlsx", norm_dir)
                            extracted.unlink(missing_ok=True)
                            if mat is not None:
                                staged_pq = norm_dir / f"zip_staged_{f_idx}_{e_idx}.parquet"
                                _stage_file_to_parquet(
                                    conn, mat.as_posix(), "csv", staged_pq,
                                    single_thread=single_thread, row_group_size=row_group_size,
                                    row_group_size_bytes=row_group_size_bytes,
                                )
                                mat.unlink(missing_ok=True)
                                child_uri = staged_pq.as_posix()
                                child_fmt = "parquet"
                        elif child_fmt in ("csv", "tsv", "gz"):
                            mat = (
                                materialize_robust_tabular_csv(extracted, child_fmt, norm_dir)  # type: ignore[arg-type]
                                if child_fmt in ("csv", "tsv")
                                else None
                            )
                            src_to_stage = mat if mat is not None else extracted
                            staged_pq = norm_dir / f"zip_staged_{f_idx}_{e_idx}.parquet"
                            _stage_file_to_parquet(
                                conn,
                                src_to_stage.as_posix(),
                                "csv" if mat is not None else child_fmt,
                                staged_pq,
                                source_name=entry.relative_path,
                                single_thread=single_thread,
                                row_group_size=row_group_size,
                                row_group_size_bytes=row_group_size_bytes,
                            )
                            if mat is not None:
                                mat.unlink(missing_ok=True)
                            extracted.unlink(missing_ok=True)
                            child_uri = staged_pq.as_posix()
                            child_fmt = "parquet"
                    except Exception:
                        extracted.unlink(missing_ok=True)
                        raise
                    child_file = InputManifestFile(
                        file_id=f"{f.file_id}:{e_idx}",
                        relative_path=f"{f.relative_path}/{entry.relative_path}"[:512],
                        file_name=Path(entry.relative_path).name[:255],
                        file_format=entry.inner_format,
                        size_bytes=entry.uncompressed_bytes,
                        object_key=f.object_key,
                        parent_file_id=f.file_id,
                        source_archive=f.relative_path,
                    )
                    expanded_items.append((child_file, child_uri, child_fmt))
            finally:
                if owns_zip:
                    dl_zip.unlink(missing_ok=True)
        else:
            effective_format = f.file_format
            uri = storage.duckdb_uri_for_key(f.object_key)
            if isinstance(storage, LocalStorageBackend):
                src_path = storage.resolve_path(f.object_key)
                if f.file_format in ("csv", "tsv", "xlsx"):
                    mat = materialize_robust_tabular_csv(src_path, f.file_format, norm_dir)
                    if mat is not None:
                        uri = mat.as_posix()
                        effective_format = "csv"
            elif isinstance(storage, S3StorageBackend) and f.file_format == "xlsx":
                norm_dir.mkdir(parents=True, exist_ok=True)
                dl_path = norm_dir / f"s3_{f_idx}.xlsx"
                storage._client.download_file(storage.bucket, f.object_key, str(dl_path))
                mat = materialize_robust_tabular_csv(dl_path, "xlsx", norm_dir)
                dl_path.unlink(missing_ok=True)
                if mat is not None:
                    uri = mat.as_posix()
                    effective_format = "csv"
            elif isinstance(storage, S3StorageBackend) and effective_format in ("csv", "tsv", "gz"):
                # Stage S3 CSV/TSV/GZ once to compressed local Zstd Parquet; fall back via robust sanitizer on non-UTF8.
                norm_dir.mkdir(parents=True, exist_ok=True)
                staged_pq = norm_dir / f"staged_{f_idx}.parquet"
                try:
                    _stage_file_to_parquet(
                        conn, uri, effective_format, staged_pq,
                        source_name=f.relative_path,
                        single_thread=single_thread,
                        row_group_size=row_group_size,
                        row_group_size_bytes=row_group_size_bytes,
                    )
                except duckdb.Error:
                    if effective_format not in ("csv", "tsv"):
                        raise
                    dl_csv = norm_dir / f"s3_fallback_{f_idx}.{effective_format}"
                    storage._client.download_file(storage.bucket, f.object_key, str(dl_csv))
                    try:
                        mat = materialize_robust_tabular_csv(dl_csv, effective_format, norm_dir)
                        src_csv = mat if mat is not None else dl_csv
                        _stage_file_to_parquet(
                            conn, src_csv.as_posix(), "csv", staged_pq,
                            source_name=f.relative_path,
                            single_thread=single_thread,
                            row_group_size=row_group_size,
                            row_group_size_bytes=row_group_size_bytes,
                        )
                    finally:
                        dl_csv.unlink(missing_ok=True)
                uri = staged_pq.as_posix()
                effective_format = "parquet"
            expanded_items.append((f, uri, effective_format))

    col_raw_types: dict[str, set[str]] = {}
    per_file_views: list[tuple[str, list[str], list[str]]] = []
    total_files = len(expanded_items)
    for idx, (f, uri, effective_format) in enumerate(expanded_items):
        raw_reader = build_reader_sql(uri, effective_format, all_varchar=True, source_name=f.relative_path)  # type: ignore[arg-type]
        temp_view = f"_file_raw_{idx}"
        try:
            conn.execute(f"CREATE OR REPLACE TEMP VIEW {temp_view} AS SELECT * FROM {raw_reader}")
            row_cnt_res = conn.execute(f"SELECT COUNT(*)::BIGINT FROM {temp_view}").fetchone()
        except duckdb.Error as first_err:
            if effective_format in ("csv", "tsv", "gz"):
                if "parallel=false" in str(first_err).lower() or "quoted new lines" in str(first_err).lower():
                    no_par_reader = raw_reader.replace("auto_detect=true)", "auto_detect=true, parallel=false)")
                    conn.execute(f"CREATE OR REPLACE TEMP VIEW {temp_view} AS SELECT * FROM {no_par_reader}")
                    try:
                        row_cnt_res = conn.execute(f"SELECT COUNT(*)::BIGINT FROM {temp_view}").fetchone()
                    except duckdb.Error:
                        fallback_reader = no_par_reader.replace("ignore_errors=false", "ignore_errors=true")
                        conn.execute(f"CREATE OR REPLACE TEMP VIEW {temp_view} AS SELECT * FROM {fallback_reader}")
                        row_cnt_res = conn.execute(f"SELECT COUNT(*)::BIGINT FROM {temp_view}").fetchone()
                else:
                    fallback_reader = raw_reader.replace("ignore_errors=false", "ignore_errors=true")
                    conn.execute(f"CREATE OR REPLACE TEMP VIEW {temp_view} AS SELECT * FROM {fallback_reader}")
                    row_cnt_res = conn.execute(f"SELECT COUNT(*)::BIGINT FROM {temp_view}").fetchone()
            else:
                raise

        desc = conn.execute(f"DESCRIBE SELECT * FROM {temp_view}").fetchall()
        raw_cols = [str(r[0]) for r in desc]
        # Strip invisible UTF-8 BOM from column headers & disambiguate any whitespace/BOM collisions cleanly.
        clean_cols: list[str] = []
        used_clean: set[str] = set()
        for ci, c in enumerate(raw_cols):
            base_c = c.replace("\ufeff", "").strip() or f"col_{ci + 1}"
            cand_c = base_c
            sfx = 2
            while cand_c in used_clean:
                cand_c = f"{base_c}_{sfx}"
                sfx += 1
            used_clean.add(cand_c)
            clean_cols.append(cand_c)
        row_cnt = int(row_cnt_res[0] or 0) if row_cnt_res else 0

        if effective_format in ("csv", "tsv", "gz"):
            try:
                typed_reader = build_reader_sql(
                    uri, effective_format, all_varchar=False, source_name=f.relative_path  # type: ignore[arg-type]
                )
                typed_desc = conn.execute(f"DESCRIBE SELECT * FROM {typed_reader}").fetchall()
                file_types = {
                    clean_cols[ci]: _normalize_duckdb_type(str(r[1]))
                    for ci, r in enumerate(typed_desc)
                    if ci < len(clean_cols)
                }
            except duckdb.Error:
                file_types = {c: "VARCHAR" for c in clean_cols}
        else:
            file_types = {clean_cols[ci]: _normalize_duckdb_type(str(r[1])) for ci, r in enumerate(desc)}

        raw_norm_map = {clean_cols[ci]: _normalize_duckdb_type(str(r[1])) for ci, r in enumerate(desc)}
        for col in clean_cols:
            col_presence[col] += 1
            norm_t = file_types.get(col, "VARCHAR")
            col_observed_types.setdefault(col, set()).add(norm_t)
            col_raw_types.setdefault(col, set()).add(raw_norm_map.get(col, "VARCHAR"))
            col_type_files.setdefault(col, []).append(f.relative_path[:120])

        if raw_cols:
            per_file_views.append((temp_view, raw_cols, clean_cols))

        file_summaries.append(
            FileSummaryStats(
                file_id=f.file_id,
                relative_path=f.relative_path[:512],
                format=f.file_format,
                size_bytes=f.size_bytes,
                row_count=row_cnt,
                column_count=len(clean_cols),
                columns=[c[:128] for c in clean_cols[:256]],
            )
        )
        per_file_columns.append((f, clean_cols))

        if progress_cb and (idx == 0 or idx == total_files - 1 or (idx + 1) % max(1, total_files // 5) == 0):
            pct = 10 + int(((idx + 1) / max(1, total_files)) * 30)
            progress_cb(pct, "profiling", f"Inspected file {idx + 1}/{total_files}: {f.relative_path}")

    # Preserve unanimous non-VARCHAR native types (e.g. Parquet DOUBLE/BOOLEAN/DATE/TIMESTAMP)
    # so Pass 1/Pass 5 never cast already-typed numeric/boolean columns to VARCHAR and regex-scan them.
    preserve_native = {
        col for col, ts in col_raw_types.items() if len(ts) == 1 and next(iter(ts)) != "VARCHAR"
    }
    for fs_idx, (t_view, r_cols, c_cols) in enumerate(per_file_views):
        projected = ", ".join(
            f"{quote_ident_readonly(raw_c)} AS {quote_ident_readonly(clean_c)}"
            if clean_c in preserve_native
            else f"CAST({quote_ident_readonly(raw_c)} AS VARCHAR) AS {quote_ident_readonly(clean_c)}"
            for raw_c, clean_c in zip(r_cols, c_cols)
        )
        sel_sql = f"SELECT {projected} FROM {t_view}"
        union_selects.append(sel_sql)
        if out_file_selects is not None:
            out_file_selects.append(
                (
                    sel_sql,
                    file_summaries[fs_idx].row_count,
                    list(c_cols),
                    file_summaries[fs_idx].relative_path,
                )
            )

    if not union_selects:
        raise ValueError("No readable columns found across input files")

    union_sql = " UNION ALL BY NAME ".join(union_selects)
    conn.execute(f"CREATE OR REPLACE TEMP VIEW {view_name} AS {union_sql}")

    drift_events: list[SchemaDriftEvent] = []
    if total_files > 1:
        majority_threshold = math.ceil(total_files / 2)
        for col, present_count in sorted(col_presence.items()):
            observed = sorted(col_observed_types.get(col, {"VARCHAR"}))
            if present_count < total_files:
                if present_count >= majority_threshold:
                    missing_labels = [
                        f.relative_path[:120]
                        for f, fcols in per_file_columns
                        if col not in fcols
                    ][:5]
                    affected = total_files - present_count
                    drift_events.append(
                        SchemaDriftEvent(
                            kind="missing_column",
                            column=col[:128],
                            affected_files_count=affected,
                            observed_types=observed[:8],
                            sample_file_labels=missing_labels,
                            severity="warning",
                            description=f"Column '{col}' missing in {affected}/{total_files} files; filled with NULL during union.",
                        )
                    )
                else:
                    extra_labels = [
                        f.relative_path[:120]
                        for f, fcols in per_file_columns
                        if col in fcols
                    ][:5]
                    drift_events.append(
                        SchemaDriftEvent(
                            kind="extra_column",
                            column=col[:128],
                            affected_files_count=present_count,
                            observed_types=observed[:8],
                            sample_file_labels=extra_labels,
                            severity="info",
                            description=f"Extra column '{col}' present only in {present_count}/{total_files} files.",
                        )
                    )

            if len(observed) > 1:
                drift_events.append(
                    SchemaDriftEvent(
                        kind="type_mismatch",
                        column=col[:128],
                        affected_files_count=present_count,
                        observed_types=observed[:8],
                        sample_file_labels=col_type_files.get(col, [])[:5],
                        severity="high",
                        description=f"Column '{col}' has conflicting types across files: {', '.join(observed)}.",
                    )
                )

    dominant_types = {
        col: (next(iter(ts)) if len(ts) == 1 else "VARCHAR")
        for col, ts in col_observed_types.items()
    }
    return file_summaries, drift_events[:64], dict(col_presence), dominant_types


def run_pass1_profile(
    conn: duckdb.DuckDBPyConnection,
    storage: StorageBackend,
    *,
    job_id: str,
    files: list[InputManifestFile],
    max_fingerprint_bytes: int = 24_000,
    temp_dir: Path | None = None,
    single_thread: bool = True,
    row_group_size: int = 50_000,
    row_group_size_bytes: str = "16MB",
    progress_cb: Callable[[int, str, str], None] | None = None,
) -> DatasetFingerprint:
    """Execute full Pass 1 profiling (0 LLM tokens) and return validated metadata-only DatasetFingerprint."""
    per_file_selects: list[tuple[str, int, list[str], str]] = []
    file_summaries, drift_events, col_presence, dominant_types = build_unified_raw_view(
        conn,
        storage,
        files,
        view_name="unified_raw",
        temp_dir=temp_dir,
        single_thread=single_thread,
        row_group_size=row_group_size,
        row_group_size_bytes=row_group_size_bytes,
        progress_cb=progress_cb,
        out_file_selects=per_file_selects,
    )

    if progress_cb:
        progress_cb(55, "profiling", "Computing global statistics, distributions, domain checks, and regex PII signals")

    MIN_PER_FILE_SAMPLE = 200
    SAMPLE_TARGET_ROWS = 250_000
    total_union_rows = sum(rc for _, rc, _, _ in per_file_selects)
    stratified_tbl: str | None = None
    if total_union_rows > SAMPLE_TARGET_ROWS and len(per_file_selects) > 1:
        strat_parts: list[str] = []
        for f_sel, rc, _, _ in per_file_selects:
            if rc <= 0:
                continue
            quota = min(rc, max(MIN_PER_FILE_SAMPLE, int(round(SAMPLE_TARGET_ROWS * (rc / total_union_rows)))))
            if quota >= rc:
                strat_parts.append(f"(SELECT * FROM ({f_sel}))")
            else:
                pct = min(100.0, (quota * 1.15 / max(1, rc)) * 100.0)
                strat_parts.append(
                    f"(SELECT * FROM ({f_sel}) USING SAMPLE {pct:.4f} PERCENT (bernoulli, 42) LIMIT {quota})"
                )
        if strat_parts:
            stratified_tbl = "_qprof_stratified_250k"
            conn.execute(
                f"CREATE OR REPLACE TEMP TABLE {stratified_tbl} AS {' UNION ALL BY NAME '.join(strat_parts)}"
            )

    try:
        (
            total_rows,
            empty_row_count,
            exact_dup_count,
            exact_dup_rate,
            columns,
            anomalies_count,
            pii_column_count,
            total_pii_matches,
            quality_score_before,
        ) = profile_unified_table(
            conn,
            "unified_raw",
            column_types=dominant_types,
            presence_map=col_presence,
            total_files=len(file_summaries) or len(files),
            drift_event_count=len(drift_events),
            stratified_sample_sql=stratified_tbl,
        )

        alg_sample_sql = stratified_tbl or "unified_raw"
        created_alg_sample = False
        if not stratified_tbl and total_rows > 250_000:
            pct = min(100.0, (250_000 * 1.15 / max(1, total_rows)) * 100.0)
            alg_sample_sql = "_qinv_sample_250k"
            conn.execute(
                f"CREATE OR REPLACE TEMP TABLE {alg_sample_sql} AS "
                f"SELECT * FROM unified_raw USING SAMPLE {pct:.4f} PERCENT (bernoulli, 42) LIMIT 250000"
            )
            created_alg_sample = True
        try:
            alg_rows = min(total_rows, 250_000)
            algebraic_invariants = _discover_algebraic_invariants(conn, alg_sample_sql, columns, alg_rows)
            functional_dependencies = _discover_functional_dependencies(conn, alg_sample_sql, columns, alg_rows)
        finally:
            if created_alg_sample:
                conn.execute(f"DROP TABLE IF EXISTS {alg_sample_sql}")
    finally:
        if stratified_tbl:
            conn.execute(f"DROP TABLE IF EXISTS {stratified_tbl}")

    schema_compat = classify_schema_compatibility(file_summaries, drift_events)
    total_bytes = sum(f.size_bytes for f in files)
    fp = DatasetFingerprint(
        schema_version="1.0",
        job_id=job_id,
        generated_at=utc_now_iso(),
        unified_row_count=total_rows,
        unified_column_count=len(columns),
        total_files=len(file_summaries) or len(files),
        total_bytes=total_bytes,
        is_sampled=(total_rows > 250_000),
        schema_compatibility=schema_compat,
        empty_row_count=empty_row_count,
        exact_duplicate_row_count=exact_dup_count,
        exact_duplicate_rate=exact_dup_rate,
        quality_score_before=quality_score_before,
        anomalies_count=anomalies_count,
        pii_column_count=pii_column_count,
        total_pii_matches=total_pii_matches,
        schema_drift=drift_events,
        file_summaries=file_summaries[:200],
        columns=columns[:256],
        algebraic_invariants=algebraic_invariants,
        functional_dependencies=functional_dependencies,
        privacy_guarantee=PrivacyGuarantee(
            contains_raw_rows=False,
            contains_sample_values=False,
            contains_pii_literals=False,
        ),
    )
    fp = _compact_fingerprint_to_budget(fp, max_fingerprint_bytes)
    if progress_cb:
        progress_cb(90, "profiling", "Pass 1 metadata fingerprint validated (0 raw rows exposed)")
    return DatasetFingerprint.model_validate(fp.model_dump(by_alias=True, mode="json"))
