"""Pass 1: Zero-LLM-token out-of-core statistical & schema profiler over multi-file folders."""

from __future__ import annotations

import json
import math
from collections import Counter
from typing import Callable

import duckdb

from qengine.models import (
    DISGUISED_NULL_TOKENS,
    ColumnProfile,
    DatasetFingerprint,
    DisguisedNullCount,
    FileSummaryStats,
    InputManifestFile,
    NumericStats,
    PiiSignal,
    PiiType,
    PrivacyGuarantee,
    SchemaDriftEvent,
    utc_now_iso,
)
from qengine.pii import (
    PII_PATTERNS,
    detect_column_name_pii_types,
    is_sensitive_identifier_column,
)
from qengine.storage import (
    StorageBackend,
    build_reader_sql,
    quote_ident_readonly,
    quote_sql_literal,
)

# Shared regex matching optional currency/thousands formatting before DOUBLE cast.
NUMERIC_CLEAN_REGEX = r"^-?\$?-?[0-9][0-9,]*(\.[0-9]+)?([eE][+-]?[0-9]+)?$"
BIGINT_CLEAN_REGEX = r"^-?[0-9][0-9,]*$"
BOOL_CLEAN_REGEX = r"(?i)^(true|false|yes|no)$"
DATE_PATTERNS: tuple[str, ...] = (
    "%Y-%m-%d",
    "%m/%d/%Y",
    "%d/%m/%Y",
    "%Y/%m/%d",
    "%d-%m-%Y",
)
TIMESTAMP_PATTERNS: tuple[str, ...] = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M:%SZ",
)

# Trimmed disguised-null tokens (excludes "" and " " which are matched explicitly).
_TRIMMED_DISGUISED_TOKENS: tuple[str, ...] = tuple(
    t for t in DISGUISED_NULL_TOKENS if t not in ("", " ")
)


def safe_double_expr(col_sql: str) -> str:
    """Safe RE2-free SQL expression casting formatted numeric strings (e.g. '$1,234.50') to DOUBLE."""
    s = f"trim(CAST({col_sql} AS VARCHAR))"
    return (
        f"TRY_CAST(CASE WHEN regexp_matches({s}, '{NUMERIC_CLEAN_REGEX}') "
        f"THEN replace(replace({s}, ',', ''), '$', '') ELSE {s} END AS DOUBLE)"
    )


def safe_bigint_expr(col_sql: str) -> str:
    """Safe SQL expression casting integer strings (with optional commas) to BIGINT."""
    s = f"trim(CAST({col_sql} AS VARCHAR))"
    return (
        f"TRY_CAST(CASE WHEN regexp_matches({s}, '{BIGINT_CLEAN_REGEX}') "
        f"THEN replace({s}, ',', '') ELSE {s} END AS BIGINT)"
    )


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
    quoted_tokens = ", ".join(quote_sql_literal(t) for t in _TRIMMED_DISGUISED_TOKENS)
    return f"({trimmed_expr} IS NOT NULL AND {trimmed_expr} <> '' AND {trimmed_expr} NOT IN ({quoted_tokens}))"


def compute_quality_score(
    *,
    columns: list[ColumnProfile],
    exact_duplicate_rate: float,
    drift_event_count: int,
    total_rows: int,
    total_pii_matches: int,
) -> float:
    """Deterministic weighted 0-100 dataset quality score used identically before & after cleaning."""
    if not columns or total_rows <= 0:
        return 100.0 if not columns else 100.0

    n_cols = len(columns)
    avg_null_rate = sum(c.null_rate for c in columns) / n_cols
    avg_disguised_rate = sum(c.disguised_null_count / total_rows for c in columns) / n_cols
    avg_whitespace_rate = sum(c.whitespace_issue_count / total_rows for c in columns) / n_cols
    mixed_case_ratio = sum(1 for c in columns if c.mixed_case_likelihood) / n_cols
    avg_outlier_rate = (
        sum(c.numeric_stats.iqr_outlier_rate for c in columns if c.numeric_stats) / n_cols
    )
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
    dup_penalty = min(18.0, exact_duplicate_rate * 60.0)
    drift_penalty = min(12.0, drift_event_count * 3.0)
    hygiene_penalty = min(10.0, avg_whitespace_rate * 50.0 + mixed_case_ratio * 4.0)
    outlier_penalty = min(10.0, avg_outlier_rate * 80.0)
    pii_penalty = min(25.0, pii_col_ratio * 25.0 + total_pii_rate * 15.0)
    type_penalty = min(10.0, type_mismatch_cols * 3.0)

    score = 100.0 - (
        null_penalty
        + disguised_penalty
        + dup_penalty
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

    # Pass 1 compaction: drop wide per-file column lists first.
    for fs in raw["fileSummaries"]:
        fs["columns"] = []
    if len(json.dumps(raw, separators=(",", ":"), ensure_ascii=False).encode("utf-8")) <= max_bytes:
        return DatasetFingerprint.model_validate(raw)

    # Pass 2 compaction: cap disguised null tokens and risk reasons per column.
    for col in raw["columns"]:
        col["disguisedNullTokens"] = col["disguisedNullTokens"][:5]
        col["riskReasons"] = [r[:100] for r in col["riskReasons"][:3]]
    if len(json.dumps(raw, separators=(",", ":"), ensure_ascii=False).encode("utf-8")) <= max_bytes:
        return DatasetFingerprint.model_validate(raw)

    # Pass 3 compaction: cap file summaries to 25 while preserving totalFiles count.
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
    if not is_sensitive and int_hits / valid_count >= 0.85:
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
) -> list[PiiSignal]:
    """Run RE2-safe DuckDB regex PII detection (zero matched strings returned)."""
    if total_rows <= 0:
        return []
    qcol = quote_ident_readonly(col_name)
    as_str = f"CAST({qcol} AS VARCHAR)"
    name_hints = detect_column_name_pii_types(col_name)

    # Check non-DOB regexes unconditionally; check date_of_birth only when column name hints DOB.
    checked_types: list[PiiType] = [
        "email",
        "phone",
        "ssn",
        "credit_card",
        "ip_address",
        "api_key",
    ]
    if "date_of_birth" in name_hints:
        checked_types.append("date_of_birth")

    select_parts: list[str] = []
    params: list[str] = []
    for ptype in checked_types:
        select_parts.append(
            f"COUNT(*) FILTER (WHERE {qcol} IS NOT NULL AND regexp_matches({as_str}, ?))::BIGINT"
        )
        params.append(PII_PATTERNS[ptype])

    row = conn.execute(
        f"SELECT {', '.join(select_parts)} FROM {table_sql}",
        params,
    ).fetchone()
    assert row is not None

    signals: list[PiiSignal] = []
    for ptype, count_raw in zip(checked_types, row):
        match_count = int(count_raw or 0)
        name_hit = ptype in name_hints
        if match_count == 0 and not name_hit:
            continue

        match_rate = min(1.0, match_count / total_rows)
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


def _compute_numeric_stats(
    conn: duckdb.DuckDBPyConnection,
    table_sql: str,
    col_name: str,
    *,
    is_typed_numeric: bool,
) -> NumericStats | None:
    """Compute out-of-core quantiles, skewness, and IQR outlier counts via DuckDB."""
    qcol = quote_ident_readonly(col_name)
    num_expr = f"CAST({qcol} AS DOUBLE)" if is_typed_numeric else safe_double_expr(qcol)

    row = conn.execute(
        f"""
        WITH vals AS (
            SELECT {num_expr} AS v
            FROM {table_sql}
            WHERE {num_expr} IS NOT NULL AND isfinite({num_expr})
        )
        SELECT
            COUNT(*)::BIGINT,
            MIN(v),
            approx_quantile(v, [0.01, 0.25, 0.50, 0.75, 0.99]),
            MAX(v),
            AVG(v),
            STDDEV_SAMP(v),
            SKEWNESS(v)
        FROM vals
        """
    ).fetchone()
    if row is None or int(row[0] or 0) == 0:
        return None

    cnt = int(row[0])
    min_v = _finite_or_none(row[1])
    qs = row[2] or [None, None, None, None, None]
    p01, p25, p50, p75, p99 = (_finite_or_none(x) for x in qs)
    max_v = _finite_or_none(row[3])
    mean_v = _finite_or_none(row[4])
    std_v = _finite_or_none(row[5])
    skew_v = _finite_or_none(row[6])

    outlier_count = 0
    if cnt >= 4 and p25 is not None and p75 is not None and (p75 - p25) > 0:
        iqr = p75 - p25
        low = p25 - 1.5 * iqr
        high = p75 + 1.5 * iqr
        out_row = conn.execute(
            f"""
            SELECT COUNT(*)::BIGINT
            FROM {table_sql}
            WHERE {num_expr} IS NOT NULL AND isfinite({num_expr})
              AND ({num_expr} < ? OR {num_expr} > ?)
            """,
            [low, high],
        ).fetchone()
        outlier_count = int(out_row[0] or 0) if out_row else 0

    return NumericStats(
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


def profile_unified_table(
    conn: duckdb.DuckDBPyConnection,
    table_sql: str,
    *,
    column_types: dict[str, str],
    presence_map: dict[str, int] | None = None,
    total_files: int = 1,
    drift_event_count: int = 0,
) -> tuple[int, int, float, list[ColumnProfile], int, int, int, float]:
    """Profile any DuckDB table/view (used for both Pass 1 before & Pass 3/4 after verification)."""
    desc_rows = conn.execute(f"DESCRIBE SELECT * FROM {table_sql}").fetchall()
    col_names = [str(r[0]) for r in desc_rows]
    native_types = {str(r[0]): _normalize_duckdb_type(str(r[1])) for r in desc_rows}

    dup_row = conn.execute(
        f"""
        SELECT
            COUNT(*)::BIGINT AS total_rows,
            COUNT(*)::BIGINT - (SELECT COUNT(*)::BIGINT FROM (SELECT DISTINCT * FROM {table_sql})) AS dup_rows
        FROM {table_sql}
        """
    ).fetchone()
    total_rows = int(dup_row[0] or 0) if dup_row else 0
    exact_dup_count = max(0, int(dup_row[1] or 0)) if dup_row else 0
    exact_dup_rate = round(min(1.0, exact_dup_count / total_rows), 6) if total_rows > 0 else 0.0

    profiles: list[ColumnProfile] = []
    anomalies_count = 0
    pii_column_count = 0
    total_pii_matches = 0

    for col in col_names:
        qcol = quote_ident_readonly(col)
        as_str = f"CAST({qcol} AS VARCHAR)"
        trimmed = f"trim({as_str})"
        valid_pred = _non_disguised_predicate(trimmed)
        native_type = native_types.get(col, "VARCHAR")
        inferred_type = column_types.get(col, native_type)
        is_typed_numeric = native_type in ("BIGINT", "DOUBLE")

        # Core single-pass column statistics + disguised null dictionary counts.
        token_agg_sqls = [
            f"COUNT(*) FILTER (WHERE {as_str} = '')::BIGINT",
            f"COUNT(*) FILTER (WHERE {as_str} <> '' AND {trimmed} = '')::BIGINT",
        ]
        token_params: list[str] = []
        for tok in _TRIMMED_DISGUISED_TOKENS:
            token_agg_sqls.append(f"COUNT(*) FILTER (WHERE {trimmed} = ?)::BIGINT")
            token_params.append(tok)

        date_coalesce = _build_date_coalesce(trimmed, DATE_PATTERNS)
        ts_coalesce = _build_date_coalesce(trimmed, TIMESTAMP_PATTERNS)

        stats_row = conn.execute(
            f"""
            SELECT
                COUNT(*) FILTER (WHERE {qcol} IS NULL)::BIGINT,
                approx_count_distinct({qcol})::BIGINT,
                COUNT(*) FILTER (WHERE {qcol} IS NOT NULL AND {as_str} <> '' AND {trimmed} <> '' AND {as_str} <> {trimmed})::BIGINT,
                COUNT(DISTINCT {trimmed}) FILTER (WHERE {valid_pred})::BIGINT,
                COUNT(DISTINCT lower({trimmed})) FILTER (WHERE {valid_pred})::BIGINT,
                MIN(length({as_str})) FILTER (WHERE {qcol} IS NOT NULL),
                MAX(length({as_str})) FILTER (WHERE {qcol} IS NOT NULL),
                COUNT(*) FILTER (WHERE {valid_pred})::BIGINT,
                COUNT(*) FILTER (WHERE {valid_pred} AND regexp_matches({trimmed}, '{BOOL_CLEAN_REGEX}'))::BIGINT,
                COUNT(*) FILTER (WHERE {valid_pred} AND {safe_bigint_expr(qcol)} IS NOT NULL)::BIGINT,
                COUNT(*) FILTER (WHERE {valid_pred} AND {safe_double_expr(qcol)} IS NOT NULL)::BIGINT,
                COUNT(*) FILTER (WHERE {valid_pred} AND {date_coalesce} IS NOT NULL)::BIGINT,
                COUNT(*) FILTER (WHERE {valid_pred} AND {ts_coalesce} IS NOT NULL)::BIGINT,
                {", ".join(token_agg_sqls)}
            FROM {table_sql}
            """,
            token_params,
        ).fetchone()
        assert stats_row is not None

        null_count = int(stats_row[0] or 0)
        approx_distinct = int(stats_row[1] or 0)
        whitespace_issues = int(stats_row[2] or 0)
        distinct_trimmed = int(stats_row[3] or 0)
        distinct_lower = int(stats_row[4] or 0)
        min_len = int(stats_row[5]) if stats_row[5] is not None else None
        max_len = int(stats_row[6]) if stats_row[6] is not None else None
        valid_count = int(stats_row[7] or 0)
        bool_hits = int(stats_row[8] or 0)
        int_hits = int(stats_row[9] or 0)
        double_hits = int(stats_row[10] or 0)
        date_hits = int(stats_row[11] or 0)
        ts_hits = int(stats_row[12] or 0)

        token_counts_raw = stats_row[13:]
        all_tokens_ordered = ("", " ") + _TRIMMED_DISGUISED_TOKENS
        disguised_items: list[DisguisedNullCount] = []
        disguised_total = 0
        for tok, cnt_raw in zip(all_tokens_ordered, token_counts_raw):
            cnt = int(cnt_raw or 0)
            if cnt > 0:
                disguised_total += cnt
                disguised_items.append(DisguisedNullCount(token=tok, count=cnt))
        disguised_items.sort(key=lambda item: item.count, reverse=True)
        disguised_items = disguised_items[:12]

        # Infer natural & suggested type.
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
            if inferred_type != "VARCHAR":
                col_inferred = inferred_type
                if suggested_type == inferred_type:
                    suggested_type = None

        pii_signals = _profile_column_pii(conn, table_sql, col, total_rows)
        if pii_signals:
            pii_column_count += 1
            total_pii_matches += sum(s.match_count for s in pii_signals)

        # Numeric statistics if column is numeric or strongly numeric candidate.
        numeric_stats: NumericStats | None = None
        if is_typed_numeric or suggested_type in ("BIGINT", "DOUBLE") or (
            not is_sensitive_identifier_column(col)
            and valid_count >= 4
            and double_hits / max(1, valid_count) >= 0.80
        ):
            numeric_stats = _compute_numeric_stats(
                conn, table_sql, col, is_typed_numeric=is_typed_numeric
            )

        null_rate = round(min(1.0, null_count / total_rows), 6) if total_rows > 0 else 0.0
        cardinality_ratio = (
            round(min(1.0, approx_distinct / total_rows), 6) if total_rows > 0 else 0.0
        )

        # Avoid flagging mixed case on emails, API keys, numeric/date columns.
        pii_types_here = {s.pii_type for s in pii_signals}
        skip_case = bool(
            pii_types_here & {"email", "api_key", "ssn", "credit_card", "ip_address"}
        ) or suggested_type in ("BIGINT", "DOUBLE", "DATE", "TIMESTAMP") or native_type != "VARCHAR"
        mixed_case_likelihood = (not skip_case) and (distinct_trimmed > distinct_lower)

        # Risk classification & anomaly counting.
        risk_reasons: list[str] = []
        risk_rank = 0  # 0=low, 1=medium, 2=high, 3=critical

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

        if disguised_total > 0:
            bump(2 if disguised_total / max(1, total_rows) >= 0.05 else 1, f"{disguised_total} disguised null token(s)")
            anomalies_count += disguised_total

        if whitespace_issues > 0:
            bump(1, f"{whitespace_issues} leading/trailing whitespace value(s)")
            anomalies_count += whitespace_issues

        if mixed_case_likelihood:
            bump(1, "Inconsistent casing across distinct values")
            anomalies_count += 1

        if suggested_type and suggested_type != col_inferred:
            bump(1, f"Stored as {col_inferred}, suggested cast to {suggested_type}")
            anomalies_count += 1

        if numeric_stats and numeric_stats.iqr_outlier_count > 0:
            bump(
                2 if numeric_stats.iqr_outlier_rate >= 0.05 else 1,
                f"{numeric_stats.iqr_outlier_count} numeric IQR outlier(s)",
            )
            anomalies_count += numeric_stats.iqr_outlier_count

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
    )
    anomalies_count += exact_dup_count + drift_event_count

    return (
        total_rows,
        exact_dup_count,
        exact_dup_rate,
        profiles,
        anomalies_count,
        pii_column_count,
        total_pii_matches,
        score,
    )


def build_unified_raw_view(
    conn: duckdb.DuckDBPyConnection,
    storage: StorageBackend,
    files: list[InputManifestFile],
    *,
    view_name: str = "unified_raw",
    progress_cb: Callable[[int, str, str], None] | None = None,
) -> tuple[list[FileSummaryStats], list[SchemaDriftEvent], dict[str, int], dict[str, str]]:
    """Inspect every file individually, compute schema drift, and register unified VARCHAR view."""
    file_summaries: list[FileSummaryStats] = []
    per_file_columns: list[tuple[InputManifestFile, list[str]]] = []
    col_presence: Counter[str] = Counter()
    col_observed_types: dict[str, set[str]] = {}
    col_type_files: dict[str, list[str]] = {}
    union_selects: list[str] = []

    total_files = len(files)
    for idx, f in enumerate(files):
        uri = storage.duckdb_uri_for_key(f.object_key)
        raw_reader = build_reader_sql(uri, f.file_format, all_varchar=True)
        temp_view = f"_file_raw_{idx}"
        conn.execute(f"CREATE OR REPLACE TEMP VIEW {temp_view} AS SELECT * FROM {raw_reader}")

        desc = conn.execute(f"DESCRIBE SELECT * FROM {temp_view}").fetchall()
        cols = [str(r[0]) for r in desc]
        row_cnt_res = conn.execute(f"SELECT COUNT(*)::BIGINT FROM {temp_view}").fetchone()
        row_cnt = int(row_cnt_res[0] or 0) if row_cnt_res else 0

        # Detect each file's natural column types for cross-file type_mismatch drift detection.
        if f.file_format in ("csv", "tsv"):
            try:
                typed_reader = build_reader_sql(uri, f.file_format, all_varchar=False)
                typed_desc = conn.execute(f"DESCRIBE SELECT * FROM {typed_reader}").fetchall()
                file_types = {str(r[0]): _normalize_duckdb_type(str(r[1])) for r in typed_desc}
            except duckdb.Error:
                file_types = {c: "VARCHAR" for c in cols}
        else:
            file_types = {str(r[0]): _normalize_duckdb_type(str(r[1])) for r in desc}

        for col in cols:
            col_presence[col] += 1
            norm_t = file_types.get(col, "VARCHAR")
            col_observed_types.setdefault(col, set()).add(norm_t)
            col_type_files.setdefault(col, []).append(f.relative_path[:120])

        # Cast every column to VARCHAR in the unified staging view so heterogeneous formats union cleanly.
        if cols:
            projected = ", ".join(
                f"CAST({quote_ident_readonly(c)} AS VARCHAR) AS {quote_ident_readonly(c)}"
                for c in cols
            )
            union_selects.append(f"SELECT {projected} FROM {temp_view}")

        file_summaries.append(
            FileSummaryStats(
                file_id=f.file_id,
                relative_path=f.relative_path[:512],
                format=f.file_format,
                size_bytes=f.size_bytes,
                row_count=row_cnt,
                column_count=len(cols),
                columns=[c[:128] for c in cols[:256]],
            )
        )
        per_file_columns.append((f, cols))

        if progress_cb and (idx == 0 or idx == total_files - 1 or (idx + 1) % max(1, total_files // 5) == 0):
            pct = 10 + int(((idx + 1) / max(1, total_files)) * 30)
            progress_cb(pct, "profiling", f"Inspected file {idx + 1}/{total_files}: {f.relative_path}")

    if not union_selects:
        raise ValueError("No readable columns found across input files")

    union_sql = " UNION ALL BY NAME ".join(union_selects)
    conn.execute(f"CREATE OR REPLACE TEMP VIEW {view_name} AS {union_sql}")

    # Compute cross-file SchemaDriftEvents.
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
    progress_cb: Callable[[int, str, str], None] | None = None,
) -> DatasetFingerprint:
    """Execute full Pass 1 profiling (0 LLM tokens) and return validated metadata-only DatasetFingerprint."""
    file_summaries, drift_events, col_presence, dominant_types = build_unified_raw_view(
        conn,
        storage,
        files,
        view_name="unified_raw",
        progress_cb=progress_cb,
    )

    if progress_cb:
        progress_cb(55, "profiling", "Computing global statistics, quantiles, duplicates, and regex PII signals")

    (
        total_rows,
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
        total_files=len(files),
        drift_event_count=len(drift_events),
    )

    # Note: unified columns may be truncated by contract max 256.
    total_bytes = sum(f.size_bytes for f in files)
    fp = DatasetFingerprint(
        schema_version="1.0",
        job_id=job_id,
        generated_at=utc_now_iso(),
        unified_row_count=total_rows,
        unified_column_count=len(columns),
        total_files=len(files),
        total_bytes=total_bytes,
        exact_duplicate_row_count=exact_dup_count,
        exact_duplicate_rate=exact_dup_rate,
        quality_score_before=quality_score_before,
        anomalies_count=anomalies_count,
        pii_column_count=pii_column_count,
        total_pii_matches=total_pii_matches,
        schema_drift=drift_events,
        file_summaries=file_summaries[:200],
        columns=columns[:256],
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
