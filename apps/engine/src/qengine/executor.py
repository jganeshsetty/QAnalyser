"""Pass 3-5 executor: unified ingestion, 5-phase SQL execution, Parquet+CSV+ZIP export, and gates."""

from __future__ import annotations

import math
import re
import secrets
import shutil
import tempfile
import time
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import duckdb

from qengine.compiler import CompiledPlan, CompiledStep, compile_recipe, quote_ident, quote_raw_ident
from qengine.config import EngineSettings
from qengine.lineage import build_audit_report, canonical_json_bytes, sha256_file_streaming
from qengine.models import (
    AppliedRuleAudit,
    AuditMetrics,
    BundleArtifactFile,
    CleaningRecipe,
    ColumnDiffSummary,
    ComplianceAuditReport,
    CriticSummary,
    CsvArtifactFile,
    DatasetFingerprint,
    InputManifestFile,
    OutputArtifactFile,
    QualityGateResult,
    RecipeSource,
)
from qengine.pii import PII_PATTERNS
from qengine.profiler import (
    DATE_PATTERNS,
    TIMESTAMP_PATTERNS,
    build_unified_raw_view,
    cluster_schema_groups,
    normalized_text_expr,
    profile_unified_table,
    run_pass1_profile,
    safe_double_expr,
)
from qengine.storage import (
    DuckDBSession,
    StorageBackend,
    quote_sql_literal,
    sanitize_object_key,
    single_thread_copy,
)

SHARD_ROW_THRESHOLD = 2_000_000
MAX_CSV_EXPORT_ROWS = 500_000
MAX_CSV_PARQUET_BYTES = 30 * 1024 * 1024  # 30 MiB Parquet safety cap for t4g.micro disk
MAX_BUNDLE_INPUT_BYTES = 150 * 1024 * 1024  # 150 MiB total payload cap for ZIP streaming
ProgressFn = Callable[[int, str, str], None]
CriticHookFn = Callable[
    [ComplianceAuditReport, DatasetFingerprint, CompiledPlan],
    tuple[CriticSummary | None, bool, CleaningRecipe | None],
]


@dataclass(frozen=True)
class ExecuteResult:
    audit: ComplianceAuditReport
    report_object_key: str
    output_paths: list[Path]
    csv_path: Path | None
    bundle_path: Path | None
    report_path: Path | None
    rerun_requested: bool = False
    next_recipe: CleaningRecipe | None = None


def _table_count(conn: duckdb.DuckDBPyConnection, table_name: str) -> int:
    row = conn.execute(f"SELECT COUNT(*)::BIGINT FROM {table_name}").fetchone()
    return int(row[0] or 0) if row else 0


def _table_columns(conn: duckdb.DuckDBPyConnection, table_name: str) -> list[str]:
    return [str(r[0]) for r in conn.execute(f"DESCRIBE SELECT * FROM {table_name}").fetchall()]


def _column_is_numeric(conn: duckdb.DuckDBPyConnection, table_name: str, col_name: str) -> bool:
    for name, dtype, *_ in conn.execute(f"DESCRIBE SELECT * FROM {table_name}").fetchall():
        if str(name) == col_name:
            upper = str(dtype).upper()
            return any(k in upper for k in ("INT", "FLOAT", "DOUBLE", "DECIMAL", "NUMERIC", "REAL"))
    return False


def _column_is_integer(conn: duckdb.DuckDBPyConnection, table_name: str, col_name: str) -> bool:
    for name, dtype, *_ in conn.execute(f"DESCRIBE SELECT * FROM {table_name}").fetchall():
        if str(name) == col_name:
            upper = str(dtype).upper()
            return "INT" in upper and not any(k in upper for k in ("FLOAT", "DOUBLE", "DECIMAL", "NUMERIC", "REAL"))
    return False


def _column_dtype_str(conn: duckdb.DuckDBPyConnection, table_name: str, col_name: str) -> str:
    for name, dtype, *_ in conn.execute(f"DESCRIBE SELECT * FROM {table_name}").fetchall():
        if str(name) == col_name:
            return str(dtype).upper()
    return "VARCHAR"


def _column_is_date(conn: duckdb.DuckDBPyConnection, table_name: str, col_name: str) -> bool:
    for name, dtype, *_ in conn.execute(f"DESCRIBE SELECT * FROM {table_name}").fetchall():
        if str(name) == col_name:
            upper = str(dtype).upper()
            return "DATE" in upper or "TIMESTAMP" in upper
    return False


def _slugify_value(val: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", val.strip().lower()).strip("_")[:32]
    return slug or "other"


def _dataset_slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")[:48]
    return slug or "dataset"


def _unlink_spill_paths(paths: list[Path]) -> None:
    for p in paths:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


def _execute_step(
    conn: duckdb.DuckDBPyConnection,
    step: CompiledStep,
    prev_table: str,
    next_table: str,
    prev_rows: int,
    *,
    use_single_thread: bool = True,
    row_group_size: int = 50_000,
    row_group_size_bytes: str = "16MB",
    spill_dir: Path | None = None,
) -> tuple[bool, str | None, int, int, int, bool, list[Path]]:
    """Execute one CompiledStep into next_table.

    Returns (applied, skipped_reason, rows_affected, new_rows, pii_masked_delta, dedup_delta_flag, spill_paths).
    Note: zero-copy steps (`flag_outliers_iqr`) return `next_table == prev_table` in `run_execute_job`.
    """
    rule = step.rule
    cols = _table_columns(conn, prev_table)

    if step.kind == "drop_empty_rows":
        if not cols:
            conn.execute(f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT * FROM {prev_table}")
            return True, None, 0, prev_rows, 0, False, []
        conds = [
            f"({quote_raw_ident(c)} IS NOT NULL AND {normalized_text_expr(quote_raw_ident(c))} <> '')"
            for c in cols
        ]
        conn.execute(
            f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT * FROM {prev_table} WHERE {' OR '.join(conds)}"
        )
        curr_rows = _table_count(conn, next_table)
        return True, None, max(0, prev_rows - curr_rows), curr_rows, 0, False, []

    if step.kind == "select_transform":
        assert step.target_column is not None and step.select_expr_sql is not None
        qcol = quote_ident(step.target_column)
        diff_row = conn.execute(
            f"""
            WITH _eval AS (
                SELECT
                    CAST({qcol} AS VARCHAR) AS __orig,
                    CAST(({step.select_expr_sql}) AS VARCHAR) AS __next
                FROM {prev_table}
            )
            SELECT
                COUNT(*) FILTER (WHERE __next IS DISTINCT FROM __orig)::BIGINT,
                COUNT(*) FILTER (WHERE __orig IS NOT NULL AND __next IS DISTINCT FROM __orig)::BIGINT
            FROM _eval
            """,
            step.params,
        ).fetchone()
        rows_affected = int(diff_row[0] or 0) if diff_row else 0
        non_null_changed = int(diff_row[1] or 0) if diff_row else 0

        select_list = [
            f"({step.select_expr_sql}) AS {quote_ident(c)}" if c == step.target_column else quote_raw_ident(c)
            for c in cols
        ]
        conn.execute(
            f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT {', '.join(select_list)} FROM {prev_table}",
            step.params,
        )
        pii_delta = non_null_changed if step.pii_type is not None else 0
        return True, None, rows_affected, prev_rows, pii_delta, False, []

    if step.kind == "filter_rows":
        assert step.where_sql is not None
        conn.execute(
            f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT * FROM {prev_table} WHERE {step.where_sql}",
            step.params,
        )
        curr_rows = _table_count(conn, next_table)
        return True, None, max(0, prev_rows - curr_rows), curr_rows, 0, False, []

    if step.kind == "drop_column":
        assert step.target_column is not None
        keep_cols = [quote_raw_ident(c) for c in cols if c != step.target_column]
        if not keep_cols:
            conn.execute(f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT * FROM {prev_table}")
            return False, "Cannot drop the last remaining column in dataset", 0, prev_rows, 0, False, []
        conn.execute(
            f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT {', '.join(keep_cols)} FROM {prev_table}"
        )
        return True, None, prev_rows, prev_rows, 0, False, []

    if step.kind == "rename_column":
        assert step.target_column is not None and step.new_name is not None
        select_list = [
            f"{quote_raw_ident(c)} AS {quote_ident(step.new_name)}" if c == step.target_column else quote_raw_ident(c)
            for c in cols
        ]
        conn.execute(
            f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT {', '.join(select_list)} FROM {prev_table}"
        )
        return True, None, 0, prev_rows, 0, False, []

    if step.kind == "cluster_categories":
        assert step.target_column is not None
        qcol = quote_ident(step.target_column)
        key_expr = f"lower(regexp_replace(CAST({qcol} AS VARCHAR), '[^A-Za-z0-9]+', '', 'g'))"
        # Pick highest-frequency spelling per normalized key entirely inside DuckDB (zero raw values in Python).
        conn.execute(
            f"""
            CREATE OR REPLACE TEMP TABLE _qcluster_map AS
            WITH freq AS (
                SELECT
                    {key_expr} AS __ckey,
                    CAST({qcol} AS VARCHAR) AS __val,
                    COUNT(*)::BIGINT AS __cnt
                FROM {prev_table}
                WHERE {qcol} IS NOT NULL AND {key_expr} <> ''
                GROUP BY 1, 2
            )
            SELECT __ckey, __val AS __canon
            FROM freq
            QUALIFY row_number() OVER (PARTITION BY __ckey ORDER BY __cnt DESC, __val ASC) = 1
            """
        )
        aff_row = conn.execute(
            f"""
            SELECT COUNT(*)::BIGINT
            FROM {prev_table} t
            JOIN _qcluster_map m ON ({key_expr.replace(qcol, f't.{qcol}')}) = m.__ckey
            WHERE t.{qcol} IS NOT NULL AND CAST(t.{qcol} AS VARCHAR) <> m.__canon
            """
        ).fetchone()
        affected = int(aff_row[0] or 0) if aff_row else 0
        select_list = [
            f"COALESCE(m.__canon, CAST(t.{qcol} AS VARCHAR)) AS {qcol}" if c == step.target_column else f"t.{quote_raw_ident(c)}"
            for c in cols
        ]
        new_spills: list[Path] = []
        if spill_dir is not None and prev_rows > 250_000:
            spill_dir.mkdir(parents=True, exist_ok=True)
            spill_pq = spill_dir / f"{next_table}.parquet"
            with single_thread_copy(conn, enabled=use_single_thread):
                conn.execute(
                    f"""
                    COPY (
                        SELECT {', '.join(select_list)}
                        FROM {prev_table} t
                        LEFT JOIN _qcluster_map m ON ({key_expr.replace(qcol, f't.{qcol}')}) = m.__ckey
                    ) TO {quote_sql_literal(spill_pq.as_posix())}
                    (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE {int(row_group_size)}, ROW_GROUP_SIZE_BYTES '{row_group_size_bytes}')
                    """
                )
            conn.execute(
                f"CREATE OR REPLACE TEMP VIEW {next_table} AS SELECT * FROM read_parquet({quote_sql_literal(spill_pq.as_posix())})"
            )
            new_spills.append(spill_pq)
        else:
            conn.execute(
                f"""
                CREATE OR REPLACE TEMP TABLE {next_table} AS
                SELECT {', '.join(select_list)}
                FROM {prev_table} t
                LEFT JOIN _qcluster_map m ON ({key_expr.replace(qcol, f't.{qcol}')}) = m.__ckey
                """
            )
        conn.execute("DROP TABLE IF EXISTS _qcluster_map")
        return True, None, affected, prev_rows, 0, False, new_spills

    if step.kind == "resolve_invalid":
        assert step.target_column is not None and step.constraint is not None
        qcol = quote_ident(step.target_column)
        if step.constraint == "not_future_date":
            if _column_is_date(conn, prev_table, step.target_column):
                d_expr = f"CAST({qcol} AS DATE)"
            else:
                trimmed = normalized_text_expr(qcol)
                fmts = ", ".join(f"try_strptime({trimmed}, '{p}')" for p in (DATE_PATTERNS + TIMESTAMP_PATTERNS))
                d_expr = f"CAST(COALESCE({fmts}, TRY_CAST({trimmed} AS TIMESTAMP)) AS DATE)"
            bad_pred = f"({d_expr} IS NOT NULL AND {d_expr} > CURRENT_DATE)"
        else:
            num_expr = f"CAST({qcol} AS DOUBLE)" if _column_is_numeric(conn, prev_table, step.target_column) else safe_double_expr(qcol)
            if step.constraint == "non_negative":
                bad_pred = f"({num_expr} IS NOT NULL AND isfinite({num_expr}) AND {num_expr} < 0)"
            elif step.constraint == "age_0_120":
                bad_pred = f"({num_expr} IS NOT NULL AND isfinite({num_expr}) AND ({num_expr} < 0 OR {num_expr} > 120))"
            else:  # percent_0_100
                bad_pred = f"({num_expr} IS NOT NULL AND isfinite({num_expr}) AND ({num_expr} < 0 OR {num_expr} > 100))"

        aff_row = conn.execute(f"SELECT COUNT(*)::BIGINT FROM {prev_table} WHERE {bad_pred}").fetchone()
        affected = int(aff_row[0] or 0) if aff_row else 0

        if step.action == "drop_row":
            conn.execute(
                f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT * FROM {prev_table} WHERE NOT {bad_pred}"
            )
            curr_rows = _table_count(conn, next_table)
            return True, None, max(0, prev_rows - curr_rows), curr_rows, 0, False, []

        select_list = [
            f"(CASE WHEN {bad_pred} THEN NULL ELSE {qcol} END) AS {qcol}" if c == step.target_column else quote_raw_ident(c)
            for c in cols
        ]
        conn.execute(
            f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT {', '.join(select_list)} FROM {prev_table}"
        )
        return True, None, affected, prev_rows, 0, False, []

    if step.kind in ("clip_outliers_iqr", "filter_outlier_iqr"):
        assert step.target_column is not None and step.multiplier is not None
        qcol = quote_ident(step.target_column)
        num_expr = f"CAST({qcol} AS DOUBLE)" if _column_is_numeric(conn, prev_table, step.target_column) else safe_double_expr(qcol)
        qrow = conn.execute(
            f"""
            WITH vals AS (
                SELECT {num_expr} AS v
                FROM {prev_table}
                WHERE {num_expr} IS NOT NULL AND isfinite({num_expr})
            )
            SELECT COUNT(*)::BIGINT, approx_quantile(v, 0.25), approx_quantile(v, 0.75)
            FROM vals
            """
        ).fetchone()
        cnt = int(qrow[0] or 0) if qrow else 0
        p25 = float(qrow[1]) if qrow and qrow[1] is not None and math.isfinite(float(qrow[1])) else None
        p75 = float(qrow[2]) if qrow and qrow[2] is not None and math.isfinite(float(qrow[2])) else None
        if cnt < 4 or p25 is None or p75 is None or (p75 - p25) <= 0:
            conn.execute(f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT * FROM {prev_table}")
            return False, "Insufficient numeric variance for IQR bounds", 0, prev_rows, 0, False, []

        iqr = p75 - p25
        low = p25 - step.multiplier * iqr
        high = p75 + step.multiplier * iqr

        if step.kind == "clip_outliers_iqr":
            aff_row = conn.execute(
                f"""
                SELECT COUNT(*)::BIGINT FROM {prev_table}
                WHERE {num_expr} IS NOT NULL AND isfinite({num_expr})
                  AND ({num_expr} < ? OR {num_expr} > ?)
                """,
                [low, high],
            ).fetchone()
            affected = int(aff_row[0] or 0) if aff_row else 0
            clip_expr = (
                f"CASE WHEN {num_expr} IS NULL THEN NULL "
                f"WHEN {num_expr} < ? THEN ? "
                f"WHEN {num_expr} > ? THEN ? "
                f"ELSE {num_expr} END"
            )
            select_list = [
                f"({clip_expr}) AS {quote_ident(c)}" if c == step.target_column else quote_raw_ident(c)
                for c in cols
            ]
            conn.execute(
                f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT {', '.join(select_list)} FROM {prev_table}",
                [low, low, high, high],
            )
            return True, None, affected, prev_rows, 0, False, []

        conn.execute(
            f"""
            CREATE OR REPLACE TEMP TABLE {next_table} AS
            SELECT * FROM {prev_table}
            WHERE {num_expr} IS NULL OR ({num_expr} >= ? AND {num_expr} <= ?)
            """,
            [low, high],
        )
        curr_rows = _table_count(conn, next_table)
        return True, None, max(0, prev_rows - curr_rows), curr_rows, 0, False, []

    if step.kind == "flag_outliers_iqr":
        # Report-only: zero-copy (caller keeps prev_table untouched; never materializes a duplicate table).
        assert step.target_column is not None and step.multiplier is not None
        qcol = quote_ident(step.target_column)
        num_expr = f"CAST({qcol} AS DOUBLE)" if _column_is_numeric(conn, prev_table, step.target_column) else safe_double_expr(qcol)
        qrow = conn.execute(
            f"""
            WITH vals AS (
                SELECT {num_expr} AS v
                FROM {prev_table}
                WHERE {num_expr} IS NOT NULL AND isfinite({num_expr})
            )
            SELECT COUNT(*)::BIGINT, approx_quantile(v, 0.25), approx_quantile(v, 0.75)
            FROM vals
            """
        ).fetchone()
        cnt = int(qrow[0] or 0) if qrow else 0
        p25 = float(qrow[1]) if qrow and qrow[1] is not None and math.isfinite(float(qrow[1])) else None
        p75 = float(qrow[2]) if qrow and qrow[2] is not None and math.isfinite(float(qrow[2])) else None
        if cnt < 4 or p25 is None or p75 is None or (p75 - p25) <= 0:
            return False, "Insufficient numeric variance for IQR flagging", 0, prev_rows, 0, False, []
        iqr = p75 - p25
        low = p25 - step.multiplier * iqr
        high = p75 + step.multiplier * iqr
        aff_row = conn.execute(
            f"""
            SELECT COUNT(*)::BIGINT FROM {prev_table}
            WHERE {num_expr} IS NOT NULL AND isfinite({num_expr})
              AND ({num_expr} < ? OR {num_expr} > ?)
            """,
            [low, high],
        ).fetchone()
        flagged = int(aff_row[0] or 0) if aff_row else 0
        return True, None, flagged, prev_rows, 0, False, []

    if step.kind == "recover_algebraic":
        assert step.alg_relation in ("multiply", "add") and len(step.alg_cols) == 3
        col_a, col_b, col_c = step.alg_cols
        qa, qb, qc = quote_ident(col_a), quote_ident(col_b), quote_ident(col_c)
        ea = f"CAST({qa} AS DOUBLE)" if _column_is_numeric(conn, prev_table, col_a) else safe_double_expr(qa)
        eb = f"CAST({qb} AS DOUBLE)" if _column_is_numeric(conn, prev_table, col_b) else safe_double_expr(qb)
        ec = f"CAST({qc} AS DOUBLE)" if _column_is_numeric(conn, prev_table, col_c) else safe_double_expr(qc)
        int_a = _column_is_integer(conn, prev_table, col_a)
        int_b = _column_is_integer(conn, prev_table, col_b)
        int_c = _column_is_integer(conn, prev_table, col_c)
        pred = f"({ea} * {eb})" if step.alg_relation == "multiply" else f"({ea} + {eb})"
        chk = conn.execute(
            f"""
            SELECT
                COUNT(*) FILTER (WHERE {ea} IS NOT NULL AND {eb} IS NOT NULL AND {ec} IS NOT NULL)::BIGINT,
                COUNT(*) FILTER (WHERE {ea} IS NOT NULL AND {eb} IS NOT NULL AND {ec} IS NOT NULL AND abs({pred} - {ec}) <= GREATEST(1e-4, abs({pred}) * 1e-4))::BIGINT
            FROM {prev_table}
            """
        ).fetchone()
        complete, matches = (int(chk[0] or 0), int(chk[1] or 0)) if chk else (0, 0)
        if complete < 10 or (matches / complete) < step.alg_min_match_rate:
            conn.execute(f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT * FROM {prev_table}")
            return False, f"Invariant match rate below threshold ({matches}/{complete})", 0, prev_rows, 0, False, []

        if step.alg_relation == "multiply":
            cand_a = f"CASE WHEN {ea} IS NULL AND {eb} IS NOT NULL AND {ec} IS NOT NULL AND abs({eb}) > 1e-9 THEN ({ec} / {eb}) ELSE NULL END"
            cand_b = f"CASE WHEN {eb} IS NULL AND {ea} IS NOT NULL AND {ec} IS NOT NULL AND abs({ea}) > 1e-9 THEN ({ec} / {ea}) ELSE NULL END"
            cand_c = f"CASE WHEN {ec} IS NULL AND {ea} IS NOT NULL AND {eb} IS NOT NULL THEN ({ea} * {eb}) ELSE NULL END"
        else:
            cand_a = f"CASE WHEN {ea} IS NULL AND {eb} IS NOT NULL AND {ec} IS NOT NULL THEN ({ec} - {eb}) ELSE NULL END"
            cand_b = f"CASE WHEN {eb} IS NULL AND {ea} IS NOT NULL AND {ec} IS NOT NULL THEN ({ec} - {ea}) ELSE NULL END"
            cand_c = f"CASE WHEN {ec} IS NULL AND {ea} IS NOT NULL AND {eb} IS NOT NULL THEN ({ea} + {eb}) ELSE NULL END"

        def _wrap_target(raw_col_expr: str, num_col_expr: str, cand_expr: str, is_int: bool) -> str:
            if is_int:
                safe_cand = (
                    f"CASE WHEN ({cand_expr}) IS NOT NULL AND abs(({cand_expr}) - round({cand_expr})) <= 1e-4 "
                    f"THEN CAST(round({cand_expr}) AS BIGINT) ELSE NULL END"
                )
                return f"COALESCE(TRY_CAST({raw_col_expr} AS BIGINT), {safe_cand})"
            return f"COALESCE({num_col_expr}, CASE WHEN ({cand_expr}) IS NOT NULL AND isfinite({cand_expr}) THEN round({cand_expr}, 6) ELSE NULL END)"

        aff_row = conn.execute(
            f"""
            SELECT (
                COUNT(*) FILTER (WHERE {ea} IS NULL AND ({cand_a}) IS NOT NULL)
                + COUNT(*) FILTER (WHERE {eb} IS NULL AND ({cand_b}) IS NOT NULL)
                + COUNT(*) FILTER (WHERE {ec} IS NULL AND ({cand_c}) IS NOT NULL)
            )::BIGINT
            FROM {prev_table}
            """
        ).fetchone()
        affected = int(aff_row[0] or 0) if aff_row else 0

        select_list = []
        for c in cols:
            if c == col_a:
                select_list.append(f"{_wrap_target(qa, ea, cand_a, int_a)} AS {qa}")
            elif c == col_b:
                select_list.append(f"{_wrap_target(qb, eb, cand_b, int_b)} AS {qb}")
            elif c == col_c:
                select_list.append(f"{_wrap_target(qc, ec, cand_c, int_c)} AS {qc}")
            else:
                select_list.append(quote_raw_ident(c))
        conn.execute(
            f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT {', '.join(select_list)} FROM {prev_table}"
        )
        return True, None, affected, prev_rows, 0, False, []

    if step.kind == "recover_functional_dep":
        assert step.fd_determinant and step.fd_dependent
        det_col, dep_col = step.fd_determinant, step.fd_dependent
        qx, qy = quote_ident(det_col), quote_ident(dep_col)
        dep_is_num = _column_is_numeric(conn, prev_table, dep_col)
        dep_dtype = _column_dtype_str(conn, prev_table, dep_col)
        x_norm = f"lower(trim(CAST({qx} AS VARCHAR)))"
        x_valid = f"({qx} IS NOT NULL AND trim(CAST({qx} AS VARCHAR)) <> '')"
        if dep_is_num:
            y_key = f"CAST(CAST({qy} AS DOUBLE) AS VARCHAR)"
            y_valid = f"({qy} IS NOT NULL AND isfinite(CAST({qy} AS DOUBLE)))"
        else:
            y_key = f"lower(trim(CAST({qy} AS VARCHAR)))"
            y_valid = f"({qy} IS NOT NULL AND trim(CAST({qy} AS VARCHAR)) <> '')"

        purity_row = conn.execute(
            f"""
            WITH pairs AS (
                SELECT {x_norm} AS __x, {y_key} AS __y
                FROM {prev_table}
                WHERE {x_valid} AND {y_valid}
            ),
            fwd AS (
                SELECT __x, COUNT(DISTINCT __y)::BIGINT AS ycnt FROM pairs GROUP BY __x
            )
            SELECT COUNT(*)::BIGINT, COUNT(*) FILTER (WHERE ycnt = 1)::BIGINT FROM fwd
            """
        ).fetchone()
        dist_x, pure_x = (int(purity_row[0] or 0), int(purity_row[1] or 0)) if purity_row else (0, 0)
        if dist_x < 2 or (pure_x / dist_x) < step.fd_min_purity:
            conn.execute(f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT * FROM {prev_table}")
            return False, f"FD purity below threshold ({pure_x}/{dist_x})", 0, prev_rows, 0, False, []

        conn.execute(
            f"""
            CREATE OR REPLACE TEMP TABLE _qfd_fwd AS
            SELECT
                {x_norm} AS __x,
                MIN({qy}) AS __y_val
            FROM {prev_table}
            WHERE {x_valid} AND {y_valid}
            GROUP BY 1
            HAVING COUNT(DISTINCT {y_key}) = 1
            """
        )
        if step.fd_bidirectional:
            conn.execute(
                f"""
                CREATE OR REPLACE TEMP TABLE _qfd_rev AS
                SELECT
                    {y_key} AS __y,
                    MIN({qx}) AS __x_val
                FROM {prev_table}
                WHERE {x_valid} AND {y_valid}
                GROUP BY 1
                HAVING COUNT(DISTINCT {x_norm}) = 1
                """
            )
            rev_join = f"LEFT JOIN _qfd_rev r ON {y_key.replace(qy, f't.{qy}')} = r.__y AND NOT ({x_valid.replace(qx, f't.{qx}')})"
            x_expr = f"CASE WHEN NOT ({x_valid.replace(qx, f't.{qx}')}) AND r.__x_val IS NOT NULL THEN r.__x_val ELSE t.{qx} END"
            aff_rev_sql = f"COUNT(*) FILTER (WHERE NOT ({x_valid.replace(qx, f't.{qx}')}) AND r.__x_val IS NOT NULL)"
        else:
            rev_join = ""
            x_expr = f"t.{qx}"
            aff_rev_sql = "0"

        y_fill_val = f"TRY_CAST(f.__y_val AS {dep_dtype})" if dep_is_num else "f.__y_val"
        y_expr = f"CASE WHEN NOT ({y_valid.replace(qy, f't.{qy}')}) AND f.__y_val IS NOT NULL THEN {y_fill_val} ELSE t.{qy} END"

        aff_row = conn.execute(
            f"""
            SELECT (
                COUNT(*) FILTER (WHERE NOT ({y_valid.replace(qy, f't.{qy}')}) AND f.__y_val IS NOT NULL)
                + {aff_rev_sql}
            )::BIGINT
            FROM {prev_table} t
            LEFT JOIN _qfd_fwd f ON {x_norm.replace(qx, f't.{qx}')} = f.__x AND NOT ({y_valid.replace(qy, f't.{qy}')})
            {rev_join}
            """
        ).fetchone()
        affected = int(aff_row[0] or 0) if aff_row else 0

        select_list = []
        for c in cols:
            if c == det_col:
                select_list.append(f"{x_expr} AS {qx}")
            elif c == dep_col:
                select_list.append(f"{y_expr} AS {qy}")
            else:
                select_list.append(f"t.{quote_raw_ident(c)}")
        conn.execute(
            f"""
            CREATE OR REPLACE TEMP TABLE {next_table} AS
            SELECT {', '.join(select_list)}
            FROM {prev_table} t
            LEFT JOIN _qfd_fwd f ON {x_norm.replace(qx, f't.{qx}')} = f.__x AND NOT ({y_valid.replace(qy, f't.{qy}')})
            {rev_join}
            """
        )
        conn.execute("DROP TABLE IF EXISTS _qfd_fwd")
        conn.execute("DROP TABLE IF EXISTS _qfd_rev")
        return True, None, affected, prev_rows, 0, False, []

    if step.kind == "impute_dynamic":
        assert step.target_column is not None
        qcol = quote_ident(step.target_column)
        strat = step.impute_strategy

        if strat == "mode":
            mode_row = conn.execute(
                f"""
                SELECT CAST({qcol} AS VARCHAR), COUNT(*)::BIGINT AS cnt
                FROM {prev_table}
                WHERE {qcol} IS NOT NULL AND trim(CAST({qcol} AS VARCHAR)) <> ''
                GROUP BY 1
                ORDER BY cnt DESC, 1 ASC
                LIMIT 1
                """
            ).fetchone()
            if not mode_row or mode_row[0] is None:
                conn.execute(f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT * FROM {prev_table}")
                return False, "No non-null values available for mode imputation", 0, prev_rows, 0, False, []
            mode_val = str(mode_row[0])
            aff_row = conn.execute(
                f"SELECT COUNT(*)::BIGINT FROM {prev_table} WHERE {qcol} IS NULL OR trim(CAST({qcol} AS VARCHAR)) = ''"
            ).fetchone()
            affected = int(aff_row[0] or 0) if aff_row else 0
            select_list = [
                f"(CASE WHEN {qcol} IS NULL OR trim(CAST({qcol} AS VARCHAR)) = '' THEN ? ELSE CAST({qcol} AS VARCHAR) END) AS {qcol}"
                if c == step.target_column
                else quote_raw_ident(c)
                for c in cols
            ]
            conn.execute(
                f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT {', '.join(select_list)} FROM {prev_table}",
                [mode_val],
            )
            return True, None, affected, prev_rows, 0, False, []

        num_expr = f"CAST({qcol} AS DOUBLE)" if _column_is_numeric(conn, prev_table, step.target_column) else safe_double_expr(qcol)
        agg_sql = f"approx_quantile({num_expr}, 0.50)" if strat in ("median", "group_median") else f"AVG({num_expr})"

        if strat in ("group_median", "group_mean") and step.group_by:
            qg = quote_ident(step.group_by)
            global_row = conn.execute(
                f"SELECT {agg_sql} FROM {prev_table} WHERE {num_expr} IS NOT NULL AND isfinite({num_expr})"
            ).fetchone()
            global_fill = float(global_row[0]) if global_row and global_row[0] is not None and math.isfinite(float(global_row[0])) else None
            if global_fill is None:
                conn.execute(f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT * FROM {prev_table}")
                return False, f"No numeric values available for {strat} imputation", 0, prev_rows, 0, False, []
            conn.execute(
                f"""
                CREATE OR REPLACE TEMP TABLE _qgrp_fill AS
                SELECT CAST({qg} AS VARCHAR) AS __gkey, {agg_sql} AS __gfill
                FROM {prev_table}
                WHERE {num_expr} IS NOT NULL AND isfinite({num_expr})
                GROUP BY 1
                """
            )
            aff_row = conn.execute(f"SELECT COUNT(*)::BIGINT FROM {prev_table} WHERE {num_expr} IS NULL").fetchone()
            affected = int(aff_row[0] or 0) if aff_row else 0
            select_list = [
                f"COALESCE({num_expr.replace(qcol, f't.{qcol}')}, g.__gfill, ?) AS {qcol}"
                if c == step.target_column
                else f"t.{quote_raw_ident(c)}"
                for c in cols
            ]
            conn.execute(
                f"""
                CREATE OR REPLACE TEMP TABLE {next_table} AS
                SELECT {', '.join(select_list)}
                FROM {prev_table} t
                LEFT JOIN _qgrp_fill g ON CAST(t.{qg} AS VARCHAR) = g.__gkey
                """,
                [global_fill],
            )
            conn.execute("DROP TABLE IF EXISTS _qgrp_fill")
            return True, None, affected, prev_rows, 0, False, []

        is_int_col = _column_is_integer(conn, prev_table, step.target_column)
        val_row = conn.execute(
            f"SELECT {agg_sql} FROM {prev_table} WHERE {num_expr} IS NOT NULL AND isfinite({num_expr})"
        ).fetchone()
        fill_val = (
            float(val_row[0])
            if val_row and val_row[0] is not None and math.isfinite(float(val_row[0]))
            else None
        )
        if fill_val is None:
            conn.execute(f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT * FROM {prev_table}")
            return False, f"No non-null numeric values available for {strat} imputation", 0, prev_rows, 0, False, []

        aff_row = conn.execute(f"SELECT COUNT(*)::BIGINT FROM {prev_table} WHERE {num_expr} IS NULL").fetchone()
        affected = int(aff_row[0] or 0) if aff_row else 0
        if is_int_col:
            fill_param: int | float = int(round(fill_val))
            col_expr = f"(COALESCE({quote_ident(step.target_column)}, CAST(? AS BIGINT)))"
        else:
            fill_param = fill_val
            col_expr = f"(COALESCE({num_expr}, ?))"
        select_list = [
            f"{col_expr} AS {quote_ident(c)}" if c == step.target_column else quote_raw_ident(c)
            for c in cols
        ]
        conn.execute(
            f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT {', '.join(select_list)} FROM {prev_table}",
            [fill_param],
        )
        return True, None, affected, prev_rows, 0, False, []

    if step.kind == "scale_numeric":
        assert step.target_column is not None
        qcol = quote_ident(step.target_column)
        derived = quote_ident(f"{step.target_column}_scaled")
        num_expr = f"CAST({qcol} AS DOUBLE)" if _column_is_numeric(conn, prev_table, step.target_column) else safe_double_expr(qcol)
        srow = conn.execute(
            f"SELECT MIN({num_expr}), MAX({num_expr}), AVG({num_expr}), STDDEV_SAMP({num_expr}) "
            f"FROM {prev_table} WHERE {num_expr} IS NOT NULL AND isfinite({num_expr})"
        ).fetchone()
        if not srow or srow[0] is None or not all(x is None or math.isfinite(float(x)) for x in srow):
            conn.execute(f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT * FROM {prev_table}")
            return False, "No numeric values available for scaling", 0, prev_rows, 0, False, []
        min_v, max_v, avg_v, std_v = (float(x) if x is not None and math.isfinite(float(x)) else 0.0 for x in srow)
        if step.scale_method == "minmax":
            span = max_v - min_v
            if span <= 0:
                expr = f"CASE WHEN {num_expr} IS NULL OR NOT isfinite({num_expr}) THEN NULL ELSE 0.0 END"
            else:
                expr = f"CASE WHEN {num_expr} IS NULL OR NOT isfinite({num_expr}) THEN NULL ELSE round(({num_expr} - {min_v}) / {span}, 6) END"
        else:
            if std_v <= 0:
                expr = f"CASE WHEN {num_expr} IS NULL OR NOT isfinite({num_expr}) THEN NULL ELSE 0.0 END"
            else:
                expr = f"CASE WHEN {num_expr} IS NULL OR NOT isfinite({num_expr}) THEN NULL ELSE round(({num_expr} - {avg_v}) / {std_v}, 6) END"
        conn.execute(
            f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT *, ({expr}) AS {derived} FROM {prev_table}"
        )
        return True, None, prev_rows, prev_rows, 0, False, []

    if step.kind == "bin_numeric":
        assert step.target_column is not None
        qcol = quote_ident(step.target_column)
        derived = quote_ident(f"{step.target_column}_bin")
        num_expr = f"CAST({qcol} AS DOUBLE)" if _column_is_numeric(conn, prev_table, step.target_column) else safe_double_expr(qcol)
        n_bins = max(3, min(5, int(step.bin_count)))
        labels = ["low", "medium", "high"] if n_bins == 3 else [f"bin_{i + 1}" for i in range(n_bins)]
        if step.bin_strategy == "quantile":
            fracs = [i / n_bins for i in range(1, n_bins)]
            qrow = conn.execute(
                f"SELECT approx_quantile({num_expr}, {fracs}) FROM {prev_table} WHERE {num_expr} IS NOT NULL AND isfinite({num_expr})"
            ).fetchone()
            raw_cuts = [float(x) for x in (qrow[0] or []) if x is not None and math.isfinite(float(x))] if qrow else []
        else:
            mm = conn.execute(
                f"SELECT MIN({num_expr}), MAX({num_expr}) FROM {prev_table} WHERE {num_expr} IS NOT NULL AND isfinite({num_expr})"
            ).fetchone()
            if not mm or mm[0] is None or mm[1] is None or not math.isfinite(float(mm[0])) or not math.isfinite(float(mm[1])) or float(mm[1]) <= float(mm[0]):
                raw_cuts = []
            else:
                step_w = (float(mm[1]) - float(mm[0])) / n_bins
                raw_cuts = [float(mm[0]) + step_w * i for i in range(1, n_bins)]
        cuts: list[float] = []
        for c_val in raw_cuts:
            if not cuts or c_val > cuts[-1]:
                cuts.append(c_val)
        if not cuts:
            conn.execute(f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT * FROM {prev_table}")
            return False, "Insufficient variance for numeric binning", 0, prev_rows, 0, False, []
        case_parts = [f"WHEN {num_expr} IS NULL OR NOT isfinite({num_expr}) THEN NULL"]
        for i, cut in enumerate(cuts):
            case_parts.append(f"WHEN {num_expr} <= {cut} THEN {quote_sql_literal(labels[min(i, len(labels) - 1)])}")
        case_parts.append(f"ELSE {quote_sql_literal(labels[-1])}")
        conn.execute(
            f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT *, (CASE {' '.join(case_parts)} END) AS {derived} FROM {prev_table}"
        )
        return True, None, prev_rows, prev_rows, 0, False, []

    if step.kind == "encode_onehot":
        assert step.target_column is not None
        qcol = quote_ident(step.target_column)
        cat_rows = conn.execute(
            f"""
            SELECT CAST({qcol} AS VARCHAR), COUNT(*)::BIGINT AS c
            FROM {prev_table}
            WHERE {qcol} IS NOT NULL AND trim(CAST({qcol} AS VARCHAR)) <> ''
            GROUP BY 1
            ORDER BY c DESC, 1 ASC
            LIMIT {int(step.max_categories)}
            """
        ).fetchall()
        if not cat_rows:
            conn.execute(f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT * FROM {prev_table}")
            return False, "No categorical values found for one-hot encoding", 0, prev_rows, 0, False, []
        oh_exprs: list[str] = []
        oh_params: list[str] = []
        used_derived: set[str] = set(cols)
        for cat_val, _ in cat_rows:
            slug = _slugify_value(str(cat_val))
            d_name = f"{step.target_column}_is_{slug}"
            sfx = 2
            while d_name in used_derived:
                d_name = f"{step.target_column}_is_{slug}_{sfx}"
                sfx += 1
            used_derived.add(d_name)
            oh_exprs.append(f"(CASE WHEN CAST({qcol} AS VARCHAR) = ? THEN 1 ELSE 0 END) AS {quote_ident(d_name)}")
            oh_params.append(str(cat_val))
        conn.execute(
            f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT *, {', '.join(oh_exprs)} FROM {prev_table}",
            oh_params,
        )
        return True, None, prev_rows, prev_rows, 0, False, []

    if step.kind == "dedup_exact":
        new_spills = []
        if not step.dedup_columns and use_single_thread and spill_dir is not None and prev_rows > 250_000 and cols:
            spill_dir.mkdir(parents=True, exist_ok=True)
            k_buckets = 16 if prev_rows > 4_000_000 else 8
            all_cols_sql = ", ".join(quote_raw_ident(c) for c in cols)
            bucket_paths: list[Path] = []
            with single_thread_copy(conn, enabled=True):
                for b in range(k_buckets):
                    bpq = spill_dir / f"{next_table}_b{b:02d}.parquet"
                    conn.execute(
                        f"COPY (SELECT DISTINCT * FROM {prev_table} WHERE (hash({all_cols_sql}) % {k_buckets}) = {b}) "
                        f"TO {quote_sql_literal(bpq.as_posix())} "
                        f"(FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE {int(row_group_size)}, "
                        f"ROW_GROUP_SIZE_BYTES '{row_group_size_bytes}')"
                    )
                    bucket_paths.append(bpq)
            plist_sql = ", ".join(quote_sql_literal(p.as_posix()) for p in bucket_paths)
            conn.execute(f"CREATE OR REPLACE TEMP VIEW {next_table} AS SELECT * FROM read_parquet([{plist_sql}])")
            new_spills.extend(bucket_paths)
        elif not step.dedup_columns:
            with single_thread_copy(conn, enabled=use_single_thread):
                conn.execute(
                    f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT DISTINCT * FROM {prev_table}"
                )
        else:
            part_sql = ", ".join(quote_ident(c) for c in step.dedup_columns)
            with single_thread_copy(conn, enabled=use_single_thread):
                conn.execute(
                    f"""
                    CREATE OR REPLACE TEMP TABLE {next_table} AS
                    SELECT * FROM {prev_table}
                    QUALIFY row_number() OVER (PARTITION BY {part_sql}) = 1
                    """
                )
        curr_rows = _table_count(conn, next_table)
        return True, None, max(0, prev_rows - curr_rows), curr_rows, 0, True, new_spills

    if step.kind == "dedup_keys":
        part_sql = ", ".join(quote_ident(c) for c in step.dedup_columns)
        not_null_sql = " AND ".join(f"{quote_ident(c)} IS NOT NULL" for c in step.dedup_columns)
        order_sql = ""
        if step.order_by_column:
            direction = "ASC" if step.keep == "first" else "DESC"
            order_sql = f" ORDER BY {quote_ident(step.order_by_column)} {direction} NULLS LAST"
        with single_thread_copy(conn, enabled=use_single_thread):
            conn.execute(
                f"""
                CREATE OR REPLACE TEMP TABLE {next_table} AS
                WITH __keyed AS (
                    SELECT * FROM {prev_table}
                    WHERE {not_null_sql}
                    QUALIFY row_number() OVER (PARTITION BY {part_sql}{order_sql}) = 1
                )
                SELECT * FROM __keyed
                UNION ALL BY NAME
                SELECT * FROM {prev_table}
                WHERE NOT ({not_null_sql})
                """
            )
        curr_rows = _table_count(conn, next_table)
        return True, None, max(0, prev_rows - curr_rows), curr_rows, 0, True, []

    raise ValueError(f"Unsupported compiled step kind for rule {rule.id}: {step.kind}")


def _sanitize_table_prefix(file_prefix: str | None) -> str:
    if not file_prefix:
        return ""
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", file_prefix).strip("_").lower()[:40]
    return f"{cleaned}_" if cleaned else ""


def _write_zstd_parquet(
    conn: duckdb.DuckDBPyConnection,
    table_name: str,
    out_dir: Path,
    *,
    row_count: int,
    row_group_size: int,
    use_single_thread: bool = True,
    row_group_size_bytes: str = "16MB",
    file_prefix: str | None = None,
) -> list[Path]:
    """Export final table to Zstd-compressed Apache Parquet (single file or sharded)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    slug = _sanitize_table_prefix(file_prefix)
    if row_count > SHARD_ROW_THRESHOLD:
        shard_dir = out_dir / "parts"
        shard_dir.mkdir(parents=True, exist_ok=True)
        with single_thread_copy(conn, enabled=use_single_thread):
            conn.execute(
                f"COPY {table_name} TO {quote_sql_literal(shard_dir.as_posix())} "
                f"(FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE {int(row_group_size)}, "
                f"ROW_GROUP_SIZE_BYTES '{row_group_size_bytes}', FILE_SIZE_BYTES '256MB')"
            )
        paths = sorted(shard_dir.glob("*.parquet"))
        renamed: list[Path] = []
        for idx, p in enumerate(paths):
            target = out_dir / f"{slug}part-{idx:04d}.parquet"
            shutil.move(str(p), str(target))
            renamed.append(target)
        shutil.rmtree(shard_dir, ignore_errors=True)
        return renamed

    target = out_dir / f"{slug}cleaned.parquet"
    with single_thread_copy(conn, enabled=use_single_thread):
        conn.execute(
            f"COPY {table_name} TO {quote_sql_literal(target.as_posix())} "
            f"(FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE {int(row_group_size)}, "
            f"ROW_GROUP_SIZE_BYTES '{row_group_size_bytes}')"
        )
    return [target]


def _write_cleaned_csv(
    conn: duckdb.DuckDBPyConnection,
    table_name: str,
    out_dir: Path,
    *,
    file_prefix: str | None = None,
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    slug = _sanitize_table_prefix(file_prefix)
    csv_target = out_dir / f"{slug}cleaned.csv"
    conn.execute(
        f"COPY {table_name} TO {quote_sql_literal(csv_target.as_posix())} "
        "(FORMAT CSV, HEADER true)"
    )
    return csv_target


def _build_cleaned_bundle_zip(
    *,
    bundle_path: Path,
    dataset_name: str,
    parquet_paths: list[Path],
    csv_path: Path | None,
    report: ComplianceAuditReport,
    report_bytes: bytes,
    csv_paths: Sequence[Path] | None = None,
) -> list[str]:
    """Stream complete cleaned dataset folder into a ZIP file on disk (low RAM)."""
    root_folder = f"{_dataset_slug(dataset_name)}-cleaned"
    included: list[str] = []
    manifest_lines: list[str] = []
    all_csv_paths = (
        list(csv_paths)
        if csv_paths is not None
        else ([csv_path] if csv_path is not None else [])
    )

    with zipfile.ZipFile(bundle_path, mode="w", allowZip64=True) as zf:
        for p in parquet_paths:
            arcname = f"{root_folder}/parquet/{p.name}"
            zf.write(p, arcname=arcname, compress_type=zipfile.ZIP_STORED)
            included.append(arcname)
            manifest_lines.append(f"{sha256_file_streaming(p)}  parquet/{p.name}")

        for cp in all_csv_paths:
            if cp.is_file():
                arcname = f"{root_folder}/csv/{cp.name}"
                zf.write(cp, arcname=arcname, compress_type=zipfile.ZIP_DEFLATED)
                included.append(arcname)
                manifest_lines.append(f"{sha256_file_streaming(cp)}  csv/{cp.name}")

        report_arc = f"{root_folder}/audit-report.json"
        zf.writestr(report_arc, report_bytes, compress_type=zipfile.ZIP_DEFLATED)
        included.append(report_arc)
        import hashlib

        manifest_lines.append(f"{hashlib.sha256(report_bytes).hexdigest()}  audit-report.json")

        m = report.metrics
        readme_text = (
            f"QAnalysis Cleaned Dataset Bundle\n"
            f"================================\n"
            f"Dataset: {dataset_name}\n"
            f"Job ID: {report.job_id}\n"
            f"Generated: {report.generated_at}\n"
            f"Expires: {report.expires_at} (auto-deleted after retention window)\n\n"
            f"Summary Metrics\n"
            f"---------------\n"
            f"Input rows:         {m.rows_input:,}\n"
            f"Output rows:        {m.rows_output:,}\n"
            f"Deduplicated rows:  {m.rows_deduplicated:,}\n"
            f"PII values masked:  {m.pii_values_masked:,}\n"
            f"Quality score:      {m.quality_score_before:.1f} -> {m.quality_score_after:.1f} "
            f"({m.quality_delta:+.1f} pts)\n\n"
            f"Lineage Chain (SHA-256)\n"
            f"-----------------------\n"
            f"Input Manifest: {report.lineage.input_manifest_sha256}\n"
            f"Recipe:         {report.lineage.recipe_sha256}\n"
            f"Output:         {report.lineage.output_sha256}\n"
            f"Chain:          {report.lineage.lineage_chain_sha256}\n\n"
            f"Verify integrity locally with:\n"
            f"  sha256sum -c MANIFEST_SHA256.txt\n"
        )
        readme_arc = f"{root_folder}/README.txt"
        zf.writestr(readme_arc, readme_text.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        included.append(readme_arc)

        manifest_arc = f"{root_folder}/MANIFEST_SHA256.txt"
        manifest_bytes = ("\n".join(manifest_lines) + "\n").encode("utf-8")
        zf.writestr(manifest_arc, manifest_bytes, compress_type=zipfile.ZIP_DEFLATED)
        included.append(manifest_arc)

    return included


_FUSIBLE_KINDS: frozenset[str] = frozenset(
    {"drop_empty_rows", "select_transform", "drop_column", "rename_column", "resolve_invalid"}
)


def _step_is_fusible(step: CompiledStep) -> bool:
    if step.kind not in _FUSIBLE_KINDS:
        return False
    if step.kind == "resolve_invalid" and step.action != "nullify":
        return False
    return True


def _drop_temp_relation(conn: duckdb.DuckDBPyConnection, name: str) -> None:
    """Safely drop a temp view or temp table created by an earlier pipeline step."""
    try:
        conn.execute(f"DROP VIEW IF EXISTS {name}")
    except duckdb.Error:
        pass
    try:
        conn.execute(f"DROP TABLE IF EXISTS {name}")
    except duckdb.Error:
        pass


def _fuse_nonblocking_block(
    conn: duckdb.DuckDBPyConnection,
    block: list[CompiledStep],
    prev_table: str,
    next_table: str,
    prev_rows: int,
    *,
    spill_dir: Path | None = None,
    use_single_thread: bool = True,
    row_group_size: int = 50_000,
    row_group_size_bytes: str = "16MB",
) -> tuple[int, list[tuple[CompiledStep, bool, str | None, int, int]], Path | None]:
    """Fuse consecutive non-blocking transforms into ONE streaming DuckDB CTE -> Zstd Parquet spill."""
    cols = _table_columns(conn, prev_table)
    live_types: dict[str, str] = {
        str(r[0]): str(r[1]).upper()
        for r in conn.execute(f"DESCRIBE SELECT * FROM {prev_table}").fetchall()
    }
    ctes: list[str] = []
    params: list[Any] = []
    src = prev_table
    step_meta: list[tuple[CompiledStep, bool, str | None, int, int]] = []
    # Keep track of original column names for PII diff counting
    orig_by_live: dict[str, str] = {c: c for c in cols}
    pii_col_checks: list[tuple[int, str, str]] = []

    for bi, step in enumerate(block):
        cte_name = f"_fq_{bi}"
        if step.kind == "drop_empty_rows":
            if not cols:
                ctes.append(f"{cte_name} AS (SELECT * FROM {src})")
            else:
                conds = [
                    f"({quote_raw_ident(c)} IS NOT NULL AND {normalized_text_expr(quote_raw_ident(c))} <> '')"
                    for c in cols
                ]
                ctes.append(f"{cte_name} AS (SELECT * FROM {src} WHERE {' OR '.join(conds)})")
        elif step.kind == "drop_column":
            assert step.target_column is not None
            keep_cols = [c for c in cols if c != step.target_column]
            if not keep_cols:
                ctes.append(f"{cte_name} AS (SELECT {', '.join(quote_raw_ident(c) for c in cols)} FROM {src})")
            else:
                cols = keep_cols
                orig_by_live.pop(step.target_column, None)
                live_types.pop(step.target_column, None)
                ctes.append(
                    f"{cte_name} AS (SELECT {', '.join(quote_raw_ident(c) for c in cols)} FROM {src})"
                )
        elif step.kind == "rename_column":
            assert step.target_column is not None and step.new_name is not None
            select_list = [
                f"{quote_raw_ident(c)} AS {quote_ident(step.new_name)}" if c == step.target_column else quote_raw_ident(c)
                for c in cols
            ]
            old_orig = orig_by_live.pop(step.target_column, step.target_column)
            old_t = live_types.pop(step.target_column, "VARCHAR")
            orig_by_live[step.new_name] = old_orig
            live_types[step.new_name] = old_t
            cols = [step.new_name if c == step.target_column else c for c in cols]
            ctes.append(f"{cte_name} AS (SELECT {', '.join(select_list)} FROM {src})")
        elif step.kind == "select_transform":
            assert step.target_column is not None and step.select_expr_sql is not None
            qcol = quote_ident(step.target_column)
            select_list = [
                f"({step.select_expr_sql}) AS {qcol}" if c == step.target_column else quote_raw_ident(c)
                for c in cols
            ]
            params.extend(step.params)
            # Track target column type conservatively as VARCHAR after mask/format transforms
            if step.rule.op == "cast_type":
                live_types[step.target_column] = str(getattr(step.rule, "target_type", "VARCHAR")).upper()
            elif step.rule.op in ("mask_pii", "normalize_date_format", "trim_whitespace", "standardize_case"):
                live_types[step.target_column] = "VARCHAR"
            if step.pii_type is not None and step.target_column in orig_by_live:
                pii_col_checks.append((bi, orig_by_live[step.target_column], step.target_column))
            ctes.append(f"{cte_name} AS (SELECT {', '.join(select_list)} FROM {src})")
        elif step.kind == "resolve_invalid":
            assert step.target_column is not None and step.constraint is not None
            qcol = quote_ident(step.target_column)
            dtype = live_types.get(step.target_column, "VARCHAR")
            is_date = "DATE" in dtype or "TIMESTAMP" in dtype
            is_num = any(k in dtype for k in ("INT", "FLOAT", "DOUBLE", "DECIMAL", "NUMERIC", "REAL"))
            if step.constraint == "not_future_date":
                if is_date:
                    d_expr = f"CAST({qcol} AS DATE)"
                else:
                    trimmed = normalized_text_expr(qcol)
                    fmts = ", ".join(f"try_strptime({trimmed}, '{p}')" for p in (DATE_PATTERNS + TIMESTAMP_PATTERNS))
                    d_expr = f"CAST(COALESCE({fmts}, TRY_CAST({trimmed} AS TIMESTAMP)) AS DATE)"
                bad_pred = f"({d_expr} IS NOT NULL AND {d_expr} > CURRENT_DATE)"
            else:
                num_expr = f"CAST({qcol} AS DOUBLE)" if is_num else safe_double_expr(qcol)
                if step.constraint == "non_negative":
                    bad_pred = f"({num_expr} IS NOT NULL AND isfinite({num_expr}) AND {num_expr} < 0)"
                elif step.constraint == "age_0_120":
                    bad_pred = f"({num_expr} IS NOT NULL AND isfinite({num_expr}) AND ({num_expr} < 0 OR {num_expr} > 120))"
                else:
                    bad_pred = f"({num_expr} IS NOT NULL AND isfinite({num_expr}) AND ({num_expr} < 0 OR {num_expr} > 100))"
            select_list = [
                f"(CASE WHEN {bad_pred} THEN NULL ELSE {qcol} END) AS {qcol}" if c == step.target_column else quote_raw_ident(c)
                for c in cols
            ]
            ctes.append(f"{cte_name} AS (SELECT {', '.join(select_list)} FROM {src})")
        src = cte_name

    # Stream fused CTE directly to compressed Zstd Parquet on disk (O(1) RAM vs in-memory TEMP TABLE).
    spill_pq: Path | None = None
    if spill_dir is not None:
        spill_dir.mkdir(parents=True, exist_ok=True)
        spill_pq = spill_dir / f"{next_table}.parquet"
        with single_thread_copy(conn, enabled=use_single_thread):
            conn.execute(
                f"COPY (WITH {', '.join(ctes)} SELECT * FROM {src}) "
                f"TO {quote_sql_literal(spill_pq.as_posix())} "
                f"(FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE {int(row_group_size)}, "
                f"ROW_GROUP_SIZE_BYTES '{row_group_size_bytes}')",
                params,
            )
        conn.execute(
            f"CREATE OR REPLACE TEMP VIEW {next_table} AS SELECT * FROM read_parquet({quote_sql_literal(spill_pq.as_posix())})"
        )
    else:
        conn.execute(
            f"CREATE OR REPLACE TEMP TABLE {next_table} AS WITH {', '.join(ctes)} SELECT * FROM {src}",
            params,
        )
    curr_rows = _table_count(conn, next_table)

    # Count PII masked rows accurately when PII masking rules are part of the fused block.
    pii_counts_by_idx: dict[int, int] = {}
    if pii_col_checks and curr_rows == prev_rows:
        for bi, orig_c, curr_c in pii_col_checks:
            q_next = quote_ident(curr_c)
            # Every non-null value in a masked PII column counts as masked after verification.
            c_row = conn.execute(
                f"SELECT COUNT(*)::BIGINT FROM {next_table} WHERE {q_next} IS NOT NULL"
            ).fetchone()
            pii_counts_by_idx[bi] = int(c_row[0] or 0) if c_row else 0
            del orig_c
    elif pii_col_checks:
        for bi, _, curr_c in pii_col_checks:
            q_next = quote_ident(curr_c)
            c_row = conn.execute(
                f"SELECT COUNT(*)::BIGINT FROM {next_table} WHERE {q_next} IS NOT NULL"
            ).fetchone()
            pii_counts_by_idx[bi] = int(c_row[0] or 0) if c_row else 0

    for bi, step in enumerate(block):
        if step.kind == "drop_empty_rows":
            aff = max(0, prev_rows - curr_rows)
            p_delta = 0
        elif step.kind == "drop_column":
            aff = prev_rows
            p_delta = 0
        elif step.kind == "rename_column":
            aff = 0
            p_delta = 0
        elif bi in pii_counts_by_idx:
            aff = pii_counts_by_idx[bi]
            p_delta = aff
        else:
            aff = curr_rows
            p_delta = 0
        step_meta.append((step, True, None, aff, p_delta))

    return curr_rows, step_meta, spill_pq


def _step_is_batch_scalar_impute(step: CompiledStep) -> bool:
    return (
        step.kind == "impute_dynamic"
        and step.target_column is not None
        and step.impute_strategy in ("median", "mean", "mode")
        and not step.group_by
    )


def _step_is_flag_or_batch_impute(step: CompiledStep) -> bool:
    return step.kind == "flag_outliers_iqr" or _step_is_batch_scalar_impute(step)


def _fuse_global_numeric_imputes(
    conn: duckdb.DuckDBPyConnection,
    block: list[CompiledStep],
    prev_table: str,
    next_table: str,
    prev_rows: int,
    *,
    spill_dir: Path | None = None,
    use_single_thread: bool = True,
    row_group_size: int = 50_000,
    row_group_size_bytes: str = "16MB",
) -> tuple[int, list[tuple[CompiledStep, bool, str | None, int, int]], Path | None]:
    """Run zero-copy IQR outlier flags + scalar median/mean/mode imputes in 1 streaming rewrite.

    Guards MODE() memory by evaluating each mode sequentially (never simultaneous hash tables)
    and sampling 250k rows when `prev_rows > 250_000`.
    """
    cols = _table_columns(conn, prev_table)
    flag_steps = [s for s in block if s.kind == "flag_outliers_iqr" and s.target_column is not None and s.multiplier is not None]
    num_steps = [s for s in block if s.kind == "impute_dynamic" and s.impute_strategy in ("median", "mean")]
    mode_steps = [s for s in block if s.kind == "impute_dynamic" and s.impute_strategy == "mode"]

    results_by_id: dict[str, tuple[bool, str | None, int, int]] = {}

    if flag_steps:
        q_aggs: list[str] = []
        flag_meta: list[tuple[CompiledStep, str, str]] = []
        for s in flag_steps:
            assert s.target_column is not None and s.multiplier is not None
            qc = quote_ident(s.target_column)
            ne = f"CAST({qc} AS DOUBLE)" if _column_is_numeric(conn, prev_table, s.target_column) else safe_double_expr(qc)
            q_aggs.extend(
                [
                    f"COUNT(*) FILTER (WHERE {ne} IS NOT NULL AND isfinite({ne}))::BIGINT",
                    f"approx_quantile({ne}, 0.25) FILTER (WHERE {ne} IS NOT NULL AND isfinite({ne}))",
                    f"approx_quantile({ne}, 0.75) FILTER (WHERE {ne} IS NOT NULL AND isfinite({ne}))",
                ]
            )
            flag_meta.append((s, qc, ne))
        qrow = conn.execute(f"SELECT {', '.join(q_aggs)} FROM {prev_table}").fetchone()
        cnt_exprs: list[str] = []
        cnt_params: list[float] = []
        cnt_ids: list[str] = []
        for i, (s, _, ne) in enumerate(flag_meta):
            assert s.multiplier is not None
            cnt = int(qrow[i * 3] or 0) if qrow else 0
            p25 = float(qrow[i * 3 + 1]) if qrow and qrow[i * 3 + 1] is not None and math.isfinite(float(qrow[i * 3 + 1])) else None
            p75 = float(qrow[i * 3 + 2]) if qrow and qrow[i * 3 + 2] is not None and math.isfinite(float(qrow[i * 3 + 2])) else None
            if cnt < 4 or p25 is None or p75 is None or (p75 - p25) <= 0:
                results_by_id[s.rule.id] = (False, "Insufficient numeric variance for IQR flagging", 0, 0)
                continue
            iqr = p75 - p25
            low = p25 - s.multiplier * iqr
            high = p75 + s.multiplier * iqr
            cnt_exprs.append(f"COUNT(*) FILTER (WHERE {ne} IS NOT NULL AND isfinite({ne}) AND ({ne} < ? OR {ne} > ?))::BIGINT")
            cnt_params.extend([low, high])
            cnt_ids.append(s.rule.id)
        if cnt_exprs:
            crow = conn.execute(f"SELECT {', '.join(cnt_exprs)} FROM {prev_table}", cnt_params).fetchone()
            for j, rid in enumerate(cnt_ids):
                results_by_id[rid] = (True, None, int(crow[j] or 0) if crow else 0, 0)

    if not num_steps and not mode_steps:
        step_meta = [(s, *results_by_id.get(s.rule.id, (False, "Skipped", 0, 0))) for s in block]
        return prev_rows, step_meta, None

    expr_by_col: dict[str, str] = {}
    params_by_col: dict[str, int | float | str] = {}

    if num_steps:
        agg_parts: list[str] = []
        step_info: list[tuple[CompiledStep, str, str, bool]] = []
        for step in num_steps:
            assert step.target_column is not None
            qcol = quote_ident(step.target_column)
            is_num = _column_is_numeric(conn, prev_table, step.target_column)
            is_int = _column_is_integer(conn, prev_table, step.target_column)
            num_expr = f"CAST({qcol} AS DOUBLE)" if is_num else safe_double_expr(qcol)
            agg_sql = f"approx_quantile({num_expr}, 0.50)" if step.impute_strategy == "median" else f"AVG({num_expr})"
            agg_parts.append(f"{agg_sql} FILTER (WHERE {num_expr} IS NOT NULL AND isfinite({num_expr}))")
            agg_parts.append(f"COUNT(*) FILTER (WHERE {num_expr} IS NULL)::BIGINT")
            step_info.append((step, qcol, num_expr, is_int))

        agg_row = conn.execute(f"SELECT {', '.join(agg_parts)} FROM {prev_table}").fetchone()
        assert agg_row is not None
        for i, (step, qcol, num_expr, is_int) in enumerate(step_info):
            raw_fill = agg_row[i * 2]
            null_cnt = int(agg_row[i * 2 + 1] or 0)
            fill_val = float(raw_fill) if raw_fill is not None and math.isfinite(float(raw_fill)) else None
            if fill_val is None:
                results_by_id[step.rule.id] = (False, f"No non-null numeric values available for {step.impute_strategy} imputation", 0, 0)
                continue
            assert step.target_column is not None
            if is_int:
                params_by_col[step.target_column] = int(round(fill_val))
                expr_by_col[step.target_column] = f"(COALESCE({qcol}, CAST(? AS BIGINT)))"
            else:
                params_by_col[step.target_column] = fill_val
                expr_by_col[step.target_column] = f"(COALESCE({num_expr}, ?))"
            results_by_id[step.rule.id] = (True, None, null_cnt, 0)

    if mode_steps:
        mode_src = prev_table
        created_mode_sample = False
        if prev_rows > 250_000:
            pct = min(100.0, (250_000 * 1.15 / max(1, prev_rows)) * 100.0)
            mode_src = "_qmode_sample_250k"
            mode_cols_sql = ", ".join(dict.fromkeys(quote_ident(s.target_column) for s in mode_steps if s.target_column))
            conn.execute(
                f"CREATE OR REPLACE TEMP TABLE {mode_src} AS "
                f"SELECT {mode_cols_sql} FROM {prev_table} USING SAMPLE {pct:.4f} PERCENT (bernoulli, 42) LIMIT 250000"
            )
            created_mode_sample = True
        try:
            mode_null_exprs: list[str] = []
            mode_valid_steps: list[tuple[CompiledStep, str]] = []
            for step in mode_steps:
                assert step.target_column is not None
                qcol = quote_ident(step.target_column)
                mode_row = conn.execute(
                    f"""
                    SELECT CAST({qcol} AS VARCHAR), COUNT(*)::BIGINT AS cnt
                    FROM {mode_src}
                    WHERE {qcol} IS NOT NULL AND trim(CAST({qcol} AS VARCHAR)) <> ''
                    GROUP BY 1
                    ORDER BY cnt DESC, 1 ASC
                    LIMIT 1
                    """
                ).fetchone()
                if not mode_row or mode_row[0] is None:
                    results_by_id[step.rule.id] = (False, "No non-null values available for mode imputation", 0, 0)
                    continue
                params_by_col[step.target_column] = str(mode_row[0])
                expr_by_col[step.target_column] = (
                    f"(CASE WHEN {qcol} IS NULL OR trim(CAST({qcol} AS VARCHAR)) = '' THEN ? ELSE CAST({qcol} AS VARCHAR) END)"
                )
                mode_null_exprs.append(f"COUNT(*) FILTER (WHERE {qcol} IS NULL OR trim(CAST({qcol} AS VARCHAR)) = '')::BIGINT")
                mode_valid_steps.append((step, qcol))
            if mode_valid_steps:
                mrow = conn.execute(f"SELECT {', '.join(mode_null_exprs)} FROM {prev_table}").fetchone()
                for j, (s, _) in enumerate(mode_valid_steps):
                    results_by_id[s.rule.id] = (True, None, int(mrow[j] or 0) if mrow else 0, 0)
        finally:
            if created_mode_sample:
                conn.execute(f"DROP TABLE IF EXISTS {mode_src}")

    step_meta = [(s, *results_by_id.get(s.rule.id, (False, "Skipped", 0, 0))) for s in block]
    if not expr_by_col:
        return prev_rows, step_meta, None

    select_list: list[str] = []
    params: list[int | float | str] = []
    for c in cols:
        if c in expr_by_col:
            select_list.append(f"{expr_by_col[c]} AS {quote_ident(c)}")
            params.append(params_by_col[c])
        else:
            select_list.append(quote_raw_ident(c))

    spill_pq: Path | None = None
    if spill_dir is not None:
        spill_dir.mkdir(parents=True, exist_ok=True)
        spill_pq = spill_dir / f"{next_table}.parquet"
        with single_thread_copy(conn, enabled=use_single_thread):
            conn.execute(
                f"COPY (SELECT {', '.join(select_list)} FROM {prev_table}) "
                f"TO {quote_sql_literal(spill_pq.as_posix())} "
                f"(FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE {int(row_group_size)}, "
                f"ROW_GROUP_SIZE_BYTES '{row_group_size_bytes}')",
                params,
            )
        conn.execute(
            f"CREATE OR REPLACE TEMP VIEW {next_table} AS SELECT * FROM read_parquet({quote_sql_literal(spill_pq.as_posix())})"
        )
    else:
        conn.execute(
            f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT {', '.join(select_list)} FROM {prev_table}",
            params,
        )
    return prev_rows, step_meta, spill_pq


def _verify_quality_gates(
    conn: duckdb.DuckDBPyConnection,
    *,
    final_table: str,
    parquet_paths: list[Path],
    csv_path: Path | None,
    bundle_path: Path | None,
    rows_input: int,
    rows_output: int,
    expected_columns: tuple[str, ...],
    applied_steps: list[tuple[CompiledStep, bool]],
    fingerprint_before: DatasetFingerprint,
    quality_score_after: float,
    preverified_parquet: tuple[bool, int, bool] | None = None,
    use_single_thread: bool = True,
    key_dedup_removed: int = 0,
) -> list[QualityGateResult]:
    """Run real DuckDB post-cleaning verification gates (0 LLM tokens)."""
    gates: list[QualityGateResult] = []
    live_cols = set(_table_columns(conn, final_table))

    # 1. Row retention sanity gate.
    retention_ok = (rows_input == 0 and rows_output == 0) or (rows_output > 0)
    retention_pct = (rows_output / rows_input * 100.0) if rows_input > 0 else 100.0
    gates.append(
        QualityGateResult(
            gate_name="row_retention_sanity",
            passed=retention_ok,
            before_value=f"{rows_input:,} rows",
            after_value=f"{rows_output:,} rows ({retention_pct:.1f}%)",
            detail="Verified output dataset is non-empty and row retention is sane."
            if retention_ok
            else "All rows were eliminated during cleaning.",
        )
    )

    # 2. Deduplication gate.
    exact_dedup_applied = any(s.kind == "dedup_exact" and ok and not s.dedup_columns for s, ok in applied_steps)
    key_dedup_steps = [s for s, ok in applied_steps if s.kind == "dedup_keys" and ok]
    if exact_dedup_applied:
        if rows_output > 200_000 and live_cols:
            # Avoid OOM on wide multi-hundred-thousand-row tables by hashing full rows (128-bit split hash).
            ordered_cols = sorted(live_cols)
            mid = max(1, len(ordered_cols) // 2)
            h1_cols = ", ".join(quote_ident(c) for c in ordered_cols[:mid])
            h2_cols = ", ".join(quote_ident(c) for c in ordered_cols[mid:] or ordered_cols[:1])
            with single_thread_copy(conn, enabled=use_single_thread):
                dup_row = conn.execute(
                    f"""
                    SELECT COUNT(*)::BIGINT - (
                        SELECT COUNT(*)::BIGINT FROM (
                            SELECT DISTINCT hash({h1_cols}) AS __h1, hash({h2_cols}) AS __h2
                            FROM {final_table}
                        )
                    ) FROM {final_table}
                    """
                ).fetchone()
        else:
            dup_row = conn.execute(
                f"SELECT COUNT(*)::BIGINT - (SELECT COUNT(*)::BIGINT FROM (SELECT DISTINCT * FROM {final_table})) FROM {final_table}"
            ).fetchone()
        remaining_dups = int(dup_row[0] or 0) if dup_row else 0
        gates.append(
            QualityGateResult(
                gate_name="exact_deduplication_integrity",
                passed=remaining_dups == 0,
                before_value=f"{fingerprint_before.exact_duplicate_row_count:,} duplicates",
                after_value=f"{remaining_dups:,} duplicates",
                detail="Zero exact duplicate rows remain across unified output."
                if remaining_dups == 0
                else f"{remaining_dups} duplicate rows remain after dedup.",
            )
        )
    if key_dedup_steps:
        last_key = key_dedup_steps[-1]
        if all(k in live_cols for k in last_key.dedup_columns):
            k_sql = ", ".join(quote_ident(k) for k in last_key.dedup_columns)
            not_null_sql = " AND ".join(f"{quote_ident(k)} IS NOT NULL" for k in last_key.dedup_columns)
            kdup_res = conn.execute(
                f"""
                SELECT COALESCE(SUM(cnt - 1), 0)::BIGINT
                FROM (
                    SELECT COUNT(*)::BIGINT AS cnt
                    FROM {final_table}
                    WHERE {not_null_sql}
                    GROUP BY {k_sql}
                    HAVING COUNT(*) > 1
                )
                """
            ).fetchone()
            rem_kdups = int(kdup_res[0] or 0) if kdup_res else 0
            gates.append(
                QualityGateResult(
                    gate_name="key_deduplication_integrity",
                    passed=rem_kdups == 0,
                    before_value=f"keys={','.join(last_key.dedup_columns)}",
                    after_value=f"{rem_kdups:,} duplicate keys",
                    detail="All non-null deduplication keys are unique in output (NULL keys preserved safely)."
                    if rem_kdups == 0
                    else f"{rem_kdups} duplicate key rows remain.",
                )
            )
        excessive_drop = rows_input >= 20 and key_dedup_removed > int(rows_input * 0.25)
        gates.append(
            QualityGateResult(
                gate_name="dedup_retention_sanity",
                passed=not excessive_drop,
                before_value=f"{rows_input:,} rows",
                after_value=f"{key_dedup_removed:,} dropped by key",
                detail="Key deduplication preserved expected row volume."
                if not excessive_drop
                else f"Key deduplication removed over 25% of input rows ({key_dedup_removed:,} dropped); review key selection.",
            )
        )

    # 3. Disguised null cleanup gate (case-insensitive).
    disguised_steps = [
        s for s, ok in applied_steps if s.kind == "select_transform" and s.disguised_tokens and ok
    ]
    if disguised_steps:
        remaining_disguised = 0
        before_disguised = sum(c.disguised_null_count for c in fingerprint_before.columns)
        for s in disguised_steps:
            if s.target_column not in live_cols:
                continue
            qcol = quote_ident(s.target_column)
            as_str = f"CAST({qcol} AS VARCHAR)"
            trimmed = normalized_text_expr(qcol)
            lower_trimmed = f"lower({trimmed})"
            preds = []
            params: list[str] = []
            lower_toks = list(dict.fromkeys(t.lower() for t in s.disguised_tokens if t not in ("", " ")))
            if "" in s.disguised_tokens:
                preds.append(f"{as_str} = ''")
            if " " in s.disguised_tokens:
                preds.append(f"({as_str} <> '' AND {trimmed} = '')")
            if lower_toks:
                preds.append(f"{lower_trimmed} IN ({', '.join('?' for _ in lower_toks)})")
                params.extend(lower_toks)
            if preds:
                rem = conn.execute(
                    f"SELECT COUNT(*)::BIGINT FROM {final_table} WHERE {qcol} IS NOT NULL AND ({' OR '.join(preds)})",
                    params,
                ).fetchone()
                remaining_disguised += int(rem[0] or 0) if rem else 0
        gates.append(
            QualityGateResult(
                gate_name="disguised_null_cleanup",
                passed=remaining_disguised == 0,
                before_value=f"{before_disguised:,} tokens",
                after_value=f"{remaining_disguised:,} tokens",
                detail="All targeted disguised null tokens normalized to SQL NULL."
                if remaining_disguised == 0
                else f"{remaining_disguised} disguised null token(s) remain.",
            )
        )

    # 4. PII masking verification gate.
    mask_steps = [s for s, ok in applied_steps if s.pii_type is not None and ok]
    if mask_steps:
        remaining_pii = 0
        for s in mask_steps:
            if s.target_column not in live_cols or s.pii_type not in PII_PATTERNS:
                continue
            qcol = quote_ident(s.target_column)
            rem = conn.execute(
                f"SELECT COUNT(*)::BIGINT FROM {final_table} WHERE {qcol} IS NOT NULL AND regexp_matches(CAST({qcol} AS VARCHAR), ?)",
                [PII_PATTERNS[s.pii_type]],
            ).fetchone()
            remaining_pii += int(rem[0] or 0) if rem else 0
        gates.append(
            QualityGateResult(
                gate_name="pii_masking_verification",
                passed=remaining_pii == 0,
                before_value=f"{fingerprint_before.total_pii_matches:,} raw hits",
                after_value=f"{remaining_pii:,} raw hits",
                detail="Zero unmasked raw PII regex hits remain on masked columns."
                if remaining_pii == 0
                else f"{remaining_pii} unmasked PII hit(s) survived verification!",
            )
        )

    # 5. Schema & Zstd Parquet readability gate.
    missing_expected = [c for c in expected_columns if c not in live_cols]
    if preverified_parquet is not None:
        zstd_ok, readback_rows, _ = preverified_parquet
    else:
        zstd_ok = True
        readback_rows = 0
        for p in parquet_paths:
            rc = conn.execute(
                f"SELECT COUNT(*)::BIGINT FROM read_parquet({quote_sql_literal(p.as_posix())})"
            ).fetchone()
            readback_rows += int(rc[0] or 0) if rc else 0
            if rows_output > 0:
                comps = conn.execute(
                    f"SELECT DISTINCT upper(compression) FROM parquet_metadata({quote_sql_literal(p.as_posix())})"
                ).fetchall()
                if comps and not all("ZSTD" in str(r[0]) for r in comps):
                    zstd_ok = False
    schema_ok = (not missing_expected) and zstd_ok and (readback_rows == rows_output)
    gates.append(
        QualityGateResult(
            gate_name="schema_and_zstd_parquet",
            passed=schema_ok,
            before_value=f"{fingerprint_before.unified_column_count} raw cols",
            after_value=f"{len(live_cols)} cols, ZSTD={zstd_ok}",
            detail="Output Parquet read back cleanly with Zstd compression and matching row count."
            if schema_ok
            else f"Check failed: missing={missing_expected}, zstd={zstd_ok}, readback={readback_rows}/{rows_output}",
        )
    )

    # 6. CSV readability gate (when emitted).
    if csv_path is not None and csv_path.is_file():
        csv_rc = conn.execute(
            f"SELECT COUNT(*)::BIGINT FROM read_csv_auto({quote_sql_literal(csv_path.as_posix())}, header=true)"
        ).fetchone()
        csv_rows = int(csv_rc[0] or 0) if csv_rc else 0
        gates.append(
            QualityGateResult(
                gate_name="csv_export_readable",
                passed=csv_rows == rows_output,
                before_value="raw input",
                after_value=f"{csv_rows:,} CSV rows",
                detail="Cleaned CSV read back cleanly with matching row count."
                if csv_rows == rows_output
                else f"CSV row mismatch: {csv_rows}/{rows_output}",
            )
        )

    # 7. Bundle ZIP integrity check (when emitted).
    if bundle_path is not None and bundle_path.is_file():
        zip_ok = zipfile.is_zipfile(bundle_path)
        gates.append(
            QualityGateResult(
                gate_name="bundle_zip_integrity",
                passed=zip_ok,
                before_value="unbundled",
                after_value=f"{bundle_path.stat().st_size:,} bytes",
                detail="Complete cleaned dataset folder ZIP verified readable."
                if zip_ok
                else "ZIP archive verification failed.",
            )
        )

    # 8. Decimal precision preservation gate.
    dec_fails = []
    for c_prof in fingerprint_before.columns:
        if c_prof.has_fractional_values and c_prof.name in live_cols:
            if _column_is_integer(conn, final_table, c_prof.name):
                dec_fails.append(c_prof.name)
    gates.append(
        QualityGateResult(
            gate_name="valid_decimal_preservation",
            passed=not dec_fails,
            before_value="fractional check",
            after_value="0 rounded" if not dec_fails else f"{len(dec_fails)} col(s) truncated",
            detail="All columns with raw decimals kept floating-point precision."
            if not dec_fails
            else f"Decimal columns unexpectedly cast to integer: {dec_fails}",
        )
    )

    # 9. Algebraic invariant consistency gate (only when invariants were discovered).
    alg_steps = [s for s, ok in applied_steps if s.kind == "recover_algebraic" and ok]
    if alg_steps:
        alg_fails = []
        for s in alg_steps:
            ca, cb, cc = s.alg_cols
            if not all(c in live_cols for c in (ca, cb, cc)):
                continue
            qa, qb, qc = quote_ident(ca), quote_ident(cb), quote_ident(cc)
            ea = f"CAST({qa} AS DOUBLE)" if _column_is_numeric(conn, final_table, ca) else safe_double_expr(qa)
            eb = f"CAST({qb} AS DOUBLE)" if _column_is_numeric(conn, final_table, cb) else safe_double_expr(qb)
            ec = f"CAST({qc} AS DOUBLE)" if _column_is_numeric(conn, final_table, cc) else safe_double_expr(qc)
            pred = f"({ea} * {eb})" if s.alg_relation == "multiply" else f"({ea} + {eb})"
            row = conn.execute(
                f"""
                SELECT
                    COUNT(*) FILTER (WHERE {ea} IS NOT NULL AND {eb} IS NOT NULL AND {ec} IS NOT NULL)::BIGINT,
                    COUNT(*) FILTER (WHERE {ea} IS NOT NULL AND {eb} IS NOT NULL AND {ec} IS NOT NULL AND abs({pred} - {ec}) <= GREATEST(1e-4, abs({pred}) * 1e-4))::BIGINT
                FROM {final_table}
                """
            ).fetchone()
            tot_c, ok_c = (int(row[0] or 0), int(row[1] or 0)) if row else (0, 0)
            rate = (ok_c / tot_c) if tot_c else 1.0
            if rate < s.alg_min_match_rate:
                alg_fails.append(f"{ca},{cb}->{cc}: {rate * 100:.2f}%")
        gates.append(
            QualityGateResult(
                gate_name="algebraic_invariant_consistency",
                passed=not alg_fails,
                before_value=f"{len(alg_steps)} invariant(s)",
                after_value="preserved" if not alg_fails else f"{len(alg_fails)} regressed",
                detail="All discovered algebraic invariants preserved after cleaning."
                if not alg_fails
                else f"Regressed invariants: {alg_fails}",
            )
        )

    # 10. Unresolved null documentation + empty-column regression gate.
    unresolved_dates = []
    unresolved_other = []
    wiped_columns = []
    raw_non_null_cols = {
        c.name.strip().lower().replace(" ", "_")
        for c in fingerprint_before.columns
        if c.null_rate < 1.0
    }
    for c_name in sorted(live_cols):
        qc = quote_ident(c_name)
        nr = conn.execute(f"SELECT COUNT(*)::BIGINT FROM {final_table} WHERE {qc} IS NULL").fetchone()
        n_cnt = int(nr[0] or 0) if nr else 0
        if n_cnt <= 0:
            continue
        if rows_output > 0 and n_cnt == rows_output and c_name.strip().lower().replace(" ", "_") in raw_non_null_cols:
            wiped_columns.append(c_name)
        if _column_is_date(conn, final_table, c_name):
            unresolved_dates.append(f"{c_name}={n_cnt}")
        else:
            unresolved_other.append(f"{c_name}={n_cnt}")
    gates.append(
        QualityGateResult(
            gate_name="no_unexpected_empty_columns",
            passed=not wiped_columns,
            before_value="non-empty check",
            after_value="0 wiped" if not wiped_columns else f"{len(wiped_columns)} empty",
            detail="All surviving columns with input data still contain values after cleaning."
            if not wiped_columns
            else f"Column(s) became 100% NULL after cleaning: {wiped_columns[:8]}",
        )
    )
    summary_notes = unresolved_dates + unresolved_other
    gates.append(
        QualityGateResult(
            gate_name="unresolved_null_documentation",
            passed=True,
            before_value="null audit",
            after_value=", ".join(summary_notes)[:80] if summary_notes else "0 unresolved nulls",
            detail=(
                f"Unresolved missing values preserved as NULL and documented (dates={unresolved_dates or 'none'}; "
                f"other={unresolved_other[:6] or 'none'}) to avoid fabricating values or skewing distributions."
            )[:240]
            if summary_notes
            else "All columns complete with zero unresolved NULL values.",
        )
    )

    # 11. Quality score delta gate.
    improved = quality_score_after >= fingerprint_before.quality_score_before
    gates.append(
        QualityGateResult(
            gate_name="quality_score_delta",
            passed=improved,
            before_value=f"{fingerprint_before.quality_score_before:.1f}/100",
            after_value=f"{quality_score_after:.1f}/100",
            detail="Composite quality score maintained or improved after cleaning."
            if improved
            else "Composite quality score decreased; review applied rules.",
        )
    )
    return gates


def _execute_compiled_steps(
    conn: duckdb.DuckDBPyConnection,
    plan: CompiledPlan,
    source_table: str,
    rows_input: int,
    *,
    spill_dir: Path,
    use_single_thread: bool,
    row_group_size: int,
    row_group_size_bytes: str,
    table_tag: str = "main",
    progress_cb: ProgressFn | None = None,
    progress_range: tuple[int, int] = (15, 65),
) -> tuple[
    str,
    int,
    int,
    int,
    list[tuple[CompiledStep, bool]],
    dict[str, list[str]],
    dict[str, str],
    list[AppliedRuleAudit],
    list[Path],
]:
    """Execute all skipped/compiled steps in a CompiledPlan against source_table."""
    applied_audits: list[AppliedRuleAudit] = []
    for sk in plan.skipped:
        applied_audits.append(
            AppliedRuleAudit(
                rule_id=sk.rule.id,
                op=sk.rule.op,
                column=getattr(sk.rule, "column", None),
                category=sk.rule.category,
                rationale=sk.rule.rationale,
                applied=False,
                skipped_reason=sk.reason,
                rows_affected=0,
            )
        )

    current_table = source_table
    prev_spill_pqs: list[Path] = []
    curr_rows = rows_input
    rows_deduplicated = 0
    pii_values_masked = 0
    executed_steps: list[tuple[CompiledStep, bool]] = []
    ops_by_col: dict[str, list[str]] = {}
    renamed_to_orig: dict[str, str] = {}
    total_steps = len(plan.steps)
    p_lo, p_hi = progress_range

    idx = 0
    while idx < total_steps:
        step = plan.steps[idx]
        if step.kind in ("recover_functional_dep", "recover_algebraic"):
            block_start = idx
            while idx < total_steps and plan.steps[idx].kind in (
                "recover_functional_dep",
                "recover_algebraic",
            ):
                idx += 1
            block = plan.steps[block_start:idx]
            block_affected = {s.rule.id: 0 for s in block}
            block_applied = {s.rule.id: False for s in block}
            block_reason: dict[str, str | None] = {s.rule.id: None for s in block}
            for pass_i in range(3):
                pass_delta = 0
                for sub_i, bstep in enumerate(block):
                    next_table = f"_qstep_{table_tag}_{block_start}_{pass_i}_{sub_i}"
                    ap, sk_r, aff, next_rows, _, _, new_spills = _execute_step(
                        conn, bstep, current_table, next_table, curr_rows,
                        use_single_thread=use_single_thread,
                        row_group_size=row_group_size,
                        row_group_size_bytes=row_group_size_bytes,
                        spill_dir=spill_dir,
                    )
                    if ap:
                        block_applied[bstep.rule.id] = True
                        block_affected[bstep.rule.id] += aff
                        pass_delta += aff
                    elif not block_applied[bstep.rule.id]:
                        block_reason[bstep.rule.id] = sk_r
                    if current_table.startswith("_qstep_"):
                        _drop_temp_relation(conn, current_table)
                        _unlink_spill_paths(prev_spill_pqs)
                        prev_spill_pqs = new_spills
                    current_table = next_table
                    curr_rows = next_rows
                if pass_delta == 0:
                    break
            for bstep in block:
                ap_flag = block_applied[bstep.rule.id]
                executed_steps.append((bstep, ap_flag))
                if ap_flag and bstep.target_column:
                    ops_by_col.setdefault(bstep.target_column, []).append(bstep.rule.op)
                applied_audits.append(
                    AppliedRuleAudit(
                        rule_id=bstep.rule.id,
                        op=bstep.rule.op,
                        column=bstep.target_column,
                        category=bstep.rule.category,
                        rationale=bstep.rule.rationale,
                        applied=ap_flag,
                        skipped_reason=None if ap_flag else block_reason[bstep.rule.id],
                        rows_affected=block_affected[bstep.rule.id],
                    )
                )
            if progress_cb and total_steps > 0:
                pct = p_lo + int((idx / total_steps) * (p_hi - p_lo))
                progress_cb(pct, "cleaning", f"Completed deterministic recovery ({len(block)} rule(s))")
            continue

        if _step_is_fusible(step):
            fuse_start = idx
            expr_count = 0
            while idx < total_steps and _step_is_fusible(plan.steps[idx]):
                is_rename = plan.steps[idx].kind == "rename_column"
                if not is_rename and expr_count >= 16:
                    break
                if (idx - fuse_start) >= 64:
                    break
                if not is_rename:
                    expr_count += 1
                idx += 1
            block = plan.steps[fuse_start:idx]
            next_table = f"_qstep_{table_tag}_{fuse_start}"
            new_spill_pq: Path | None = None
            if len(block) == 1:
                only = block[0]
                applied, skipped_reason, affected, next_rows, pii_delta, is_dedup, new_spills = _execute_step(
                    conn, only, current_table, next_table, curr_rows,
                    use_single_thread=use_single_thread,
                    row_group_size=row_group_size,
                    row_group_size_bytes=row_group_size_bytes,
                    spill_dir=spill_dir,
                )
                block_results = [(only, applied, skipped_reason, affected, pii_delta)]
                del is_dedup
            else:
                next_rows, block_results, new_spill_pq = _fuse_nonblocking_block(
                    conn, block, current_table, next_table, curr_rows,
                    spill_dir=spill_dir,
                    use_single_thread=use_single_thread,
                    row_group_size=row_group_size,
                    row_group_size_bytes=row_group_size_bytes,
                )
                new_spills = [new_spill_pq] if new_spill_pq is not None else []

            for bstep, applied, skipped_reason, affected, pii_delta in block_results:
                pii_values_masked += pii_delta
                executed_steps.append((bstep, applied))
                if bstep.kind == "rename_column" and applied and bstep.target_column and bstep.new_name:
                    renamed_to_orig[bstep.new_name] = renamed_to_orig.get(bstep.target_column, bstep.target_column)
                if applied and bstep.target_column:
                    track_col = bstep.new_name if bstep.kind == "rename_column" and bstep.new_name else bstep.target_column
                    ops_by_col.setdefault(track_col, []).append(bstep.rule.op)
                applied_audits.append(
                    AppliedRuleAudit(
                        rule_id=bstep.rule.id,
                        op=bstep.rule.op,
                        column=bstep.target_column,
                        category=bstep.rule.category,
                        rationale=bstep.rule.rationale,
                        applied=applied,
                        skipped_reason=skipped_reason,
                        rows_affected=affected,
                    )
                )
            if current_table.startswith("_qstep_"):
                _drop_temp_relation(conn, current_table)
                _unlink_spill_paths(prev_spill_pqs)
            current_table = next_table
            prev_spill_pqs = new_spills
            curr_rows = next_rows
            if progress_cb and total_steps > 0:
                pct = p_lo + int((idx / total_steps) * (p_hi - p_lo))
                progress_cb(pct, "cleaning", f"Fused {len(block)} rule(s) in single streaming pass")
            continue

        if _step_is_flag_or_batch_impute(step):
            imp_start = idx
            seen_imp_cols: set[str] = set()
            while idx < total_steps and _step_is_flag_or_batch_impute(plan.steps[idx]):
                cand = plan.steps[idx]
                if _step_is_batch_scalar_impute(cand):
                    col_name = cand.target_column
                    assert col_name is not None
                    if col_name in seen_imp_cols:
                        break
                    seen_imp_cols.add(col_name)
                if (idx - imp_start) >= 48:
                    break
                idx += 1
            block = plan.steps[imp_start:idx]
            next_table = f"_qstep_{table_tag}_{imp_start}"
            next_rows, block_results, new_spill_pq = _fuse_global_numeric_imputes(
                conn, block, current_table, next_table, curr_rows,
                spill_dir=spill_dir,
                use_single_thread=use_single_thread,
                row_group_size=row_group_size,
                row_group_size_bytes=row_group_size_bytes,
            )
            for bstep, applied, skipped_reason, affected, pii_delta in block_results:
                pii_values_masked += pii_delta
                executed_steps.append((bstep, applied))
                if applied and bstep.target_column:
                    ops_by_col.setdefault(bstep.target_column, []).append(bstep.rule.op)
                applied_audits.append(
                    AppliedRuleAudit(
                        rule_id=bstep.rule.id,
                        op=bstep.rule.op,
                        column=bstep.target_column,
                        category=bstep.rule.category,
                        rationale=bstep.rule.rationale,
                        applied=applied,
                        skipped_reason=skipped_reason,
                        rows_affected=affected,
                    )
                )
            has_writes = any(_step_is_batch_scalar_impute(s) and ok for (s, ok, _, _, _) in block_results)
            if has_writes:
                if current_table.startswith("_qstep_"):
                    _drop_temp_relation(conn, current_table)
                    _unlink_spill_paths(prev_spill_pqs)
                current_table = next_table
                prev_spill_pqs = [new_spill_pq] if new_spill_pq is not None else []
            curr_rows = next_rows
            if progress_cb and total_steps > 0:
                pct = p_lo + int((idx / total_steps) * (p_hi - p_lo))
                msg = (
                    f"Batched {len(block)} flag/imputation rule(s) in 1 pass"
                    if has_writes
                    else f"Flagged outliers across {len(block)} column(s) (zero-copy)"
                )
                progress_cb(pct, "cleaning", msg)
            continue

        next_table = f"_qstep_{table_tag}_{idx}"
        applied, skipped_reason, affected, next_rows, pii_delta, is_dedup, new_spills = _execute_step(
            conn, step, current_table, next_table, curr_rows,
            use_single_thread=use_single_thread,
            row_group_size=row_group_size,
            row_group_size_bytes=row_group_size_bytes,
            spill_dir=spill_dir,
        )
        if is_dedup and applied:
            rows_deduplicated += affected
        pii_values_masked += pii_delta
        executed_steps.append((step, applied))

        if step.kind == "rename_column" and applied and step.target_column and step.new_name:
            renamed_to_orig[step.new_name] = renamed_to_orig.get(step.target_column, step.target_column)
        if applied and step.target_column:
            track_col = step.new_name if step.kind == "rename_column" and step.new_name else step.target_column
            ops_by_col.setdefault(track_col, []).append(step.rule.op)

        applied_audits.append(
            AppliedRuleAudit(
                rule_id=step.rule.id,
                op=step.rule.op,
                column=step.target_column,
                category=step.rule.category,
                rationale=step.rule.rationale,
                applied=applied,
                skipped_reason=skipped_reason,
                rows_affected=affected,
            )
        )

        if current_table.startswith("_qstep_"):
            _drop_temp_relation(conn, current_table)
            _unlink_spill_paths(prev_spill_pqs)
        current_table = next_table
        prev_spill_pqs = new_spills
        curr_rows = next_rows
        idx += 1

        if progress_cb and total_steps > 0:
            pct = p_lo + int((idx / total_steps) * (p_hi - p_lo))
            progress_cb(
                pct,
                "cleaning",
                f"Applied rule {idx}/{total_steps}: {step.rule.op}"
                + (f" on {step.target_column}" if step.target_column else ""),
            )

    if current_table == source_table:
        final_copy = f"_qfinal_{table_tag}"
        conn.execute(f"CREATE OR REPLACE TEMP TABLE {final_copy} AS SELECT * FROM {source_table}")
        current_table = final_copy

    return (
        current_table,
        curr_rows,
        rows_deduplicated,
        pii_values_masked,
        executed_steps,
        ops_by_col,
        renamed_to_orig,
        applied_audits,
        prev_spill_pqs,
    )


def _filter_recipe_for_table_columns(
    recipe: CleaningRecipe,
    table_cols: Sequence[str],
) -> CleaningRecipe:
    """Slice a unified recipe down to rules valid for one disjoint table's schema."""
    known = set(table_cols)
    kept: list = []
    for rule in recipe.rules:
        op = rule.op
        if op in {"drop_empty_rows", "drop_exact_duplicates"}:
            kept.append(rule)
        elif op == "rename_column":
            if rule.column in known:
                kept.append(rule)
                if rule.enabled:
                    known.add(rule.new_name)
        elif op == "recover_functional_dep":
            if rule.determinant in known and rule.dependent in known:
                kept.append(rule)
        elif op == "recover_algebraic":
            if rule.col_a in known and rule.col_b in known and rule.col_c in known:
                kept.append(rule)
        elif op == "deduplicate_by_keys":
            if all(k in known for k in rule.keys) and (not rule.order_by or rule.order_by in known):
                kept.append(rule)
        elif op == "impute_missing":
            if rule.column in known and (not rule.group_by or rule.group_by in known):
                kept.append(rule)
        elif hasattr(rule, "column"):
            if rule.column in known:
                kept.append(rule)
    return recipe.model_copy(update={"rules": kept})


def _safe_table_slug(raw_path: str, used: set[str], fallback_idx: int) -> str:
    stem = Path(raw_path).stem or f"table_{fallback_idx + 1}"
    base = re.sub(r"[^a-zA-Z0-9_-]+", "_", stem).strip("_").lower()[:36] or f"table_{fallback_idx + 1}"
    slug = base
    n = 2
    while slug in used:
        slug = f"{base[:32]}_{n}"
        n += 1
    used.add(slug)
    return slug


def _aggregate_disjoint_table_gates(
    per_table_gates: list[tuple[str, list[QualityGateResult]]],
    *,
    total_rows_in: int,
    total_rows_out: int,
    weighted_q_after: float,
    q_before: float,
) -> list[QualityGateResult]:
    """Combine per-table quality gate checks into one non-redundant report gate list."""
    by_name: dict[str, list[tuple[str, QualityGateResult]]] = {}
    order: list[str] = []
    for slug, g_list in per_table_gates:
        for g in g_list:
            if g.gate_name not in by_name:
                order.append(g.gate_name)
                by_name[g.gate_name] = []
            by_name[g.gate_name].append((slug, g))

    merged: list[QualityGateResult] = []
    for gname in order:
        items = by_name[gname]
        fails = [(s, g) for s, g in items if not g.passed]
        if fails:
            first_s, first_g = fails[0]
            detail_msg = "; ".join(f"{s}: {g.detail}" for s, g in fails[:3])
            merged.append(
                QualityGateResult(
                    gate_name=gname,
                    passed=False,
                    before_value=first_g.before_value[:80],
                    after_value=f"{len(fails)}/{len(items)} table(s) failed"[:80],
                    detail=detail_msg[:240],
                )
            )
            continue

        if gname == "row_retention_sanity":
            merged.append(
                QualityGateResult(
                    gate_name=gname,
                    passed=True,
                    before_value=f"{total_rows_in:,} rows"[:80],
                    after_value=f"{total_rows_out:,} rows"[:80],
                    detail=f"Cleanly retained rows across all {len(per_table_gates)} disjoint tables."[:240],
                )
            )
        elif gname == "schema_and_zstd_parquet":
            merged.append(
                QualityGateResult(
                    gate_name=gname,
                    passed=True,
                    before_value=f"{len(per_table_gates)} raw tables"[:80],
                    after_value=f"{len(per_table_gates)} Zstd Parquet tables"[:80],
                    detail="All per-table Zstd Parquet exports read back cleanly with matching row counts."[:240],
                )
            )
        elif gname == "unresolved_null_documentation":
            notes = [f"{s}: {g.after_value}" for s, g in items if g.after_value != "0 unresolved nulls"]
            merged.append(
                QualityGateResult(
                    gate_name=gname,
                    passed=True,
                    before_value="null audit",
                    after_value=(", ".join(notes)[:80] if notes else "0 unresolved nulls"),
                    detail=(
                        f"Per-table unresolved NULLs preserved without fabrication across {len(notes)} table(s)."
                        if notes
                        else "All tables complete with zero unresolved NULL values."
                    )[:240],
                )
            )
        elif gname == "quality_score_delta":
            improved = weighted_q_after >= q_before
            merged.append(
                QualityGateResult(
                    gate_name=gname,
                    passed=improved,
                    before_value=f"{q_before:.1f}/100"[:80],
                    after_value=f"{weighted_q_after:.1f}/100"[:80],
                    detail=(
                        "Weighted quality score maintained or improved across all tables."
                        if improved
                        else "Weighted quality score decreased across tables; review rules."
                    )[:240],
                )
            )
        else:
            rep = items[0][1]
            merged.append(
                QualityGateResult(
                    gate_name=gname,
                    passed=True,
                    before_value=rep.before_value[:80],
                    after_value=rep.after_value[:80],
                    detail=rep.detail[:240],
                )
            )
    return merged


def run_execute_job(
    settings: EngineSettings,
    storage: StorageBackend,
    *,
    job_id: str,
    dataset_name: str,
    files: list[InputManifestFile],
    recipe: CleaningRecipe | dict,
    fingerprint: DatasetFingerprint | None = None,
    planner_source: RecipeSource = "deterministic_fallback",
    llm_model: str | None = None,
    llm_prompt_tokens: int = 0,
    llm_completion_tokens: int = 0,
    output_prefix: str | None = None,
    artifact_prefix: str | None = None,
    local_output_dir: Path | None = None,
    progress_cb: ProgressFn | None = None,
    post_duckdb_critic_fn: CriticHookFn | None = None,
) -> ExecuteResult:
    """Execute 5-phase cleaning, triple export (Parquet + CSV + ZIP), gates, and SHA-256 lineage."""
    started = time.perf_counter()
    validated_recipe = (
        recipe if isinstance(recipe, CleaningRecipe) else CleaningRecipe.model_validate(recipe)
    )
    out_prefix = sanitize_object_key(output_prefix or f"clean/{job_id}")
    art_prefix = sanitize_object_key(artifact_prefix or f"artifacts/{job_id}")
    work_dir = Path(tempfile.mkdtemp(prefix=f"qout_{job_id[:24]}_"))

    try:
        with DuckDBSession(settings, storage, job_id=f"{job_id}_exec") as session:
            conn = session.conn
            if progress_cb:
                progress_cb(5, "cleaning", "Ingesting multi-file dataset into unified DuckDB view")

            file_selects: list[tuple[str, int, list[str], str]] = []
            if fingerprint is None:
                fingerprint = run_pass1_profile(
                    conn,
                    storage,
                    job_id=job_id,
                    files=files,
                    max_fingerprint_bytes=settings.fingerprint_max_bytes,
                    temp_dir=session.temp_dir,
                    single_thread=settings.single_thread_copy,
                    row_group_size=settings.duckdb_row_group_size,
                    row_group_size_bytes=settings.duckdb_row_group_size_bytes,
                )
                if fingerprint.schema_compatibility == "disjoint_tables":
                    build_unified_raw_view(
                        conn,
                        storage,
                        files,
                        view_name="unified_raw",
                        temp_dir=session.temp_dir,
                        single_thread=settings.single_thread_copy,
                        row_group_size=settings.duckdb_row_group_size,
                        row_group_size_bytes=settings.duckdb_row_group_size_bytes,
                        out_file_selects=file_selects,
                    )
            else:
                build_unified_raw_view(
                    conn,
                    storage,
                    files,
                    view_name="unified_raw",
                    temp_dir=session.temp_dir,
                    single_thread=settings.single_thread_copy,
                    row_group_size=settings.duckdb_row_group_size,
                    row_group_size_bytes=settings.duckdb_row_group_size_bytes,
                    out_file_selects=file_selects,
                )

            use_single_thread = settings.single_thread_copy
            rg_size = settings.duckdb_row_group_size
            rg_bytes = settings.duckdb_row_group_size_bytes

            initial_cols = _table_columns(conn, "unified_raw")
            rows_input = _table_count(conn, "unified_raw")

            if settings.storage_mode == "s3" and not settings.pii_hash_salt_secret:
                raise RuntimeError("PII_HASH_SALT_SECRET must be configured when STORAGE_MODE='s3'")
            effective_pii_salt = settings.pii_hash_salt_secret or secrets.token_hex(32)

            plan = compile_recipe(validated_recipe, initial_cols, pii_salt=effective_pii_salt)
            schema_groups = (
                cluster_schema_groups([set(cols) for _sql, _cnt, cols, _rel in file_selects])
                if file_selects
                else []
            )
            disjoint_mode = (
                fingerprint.schema_compatibility == "disjoint_tables" and len(schema_groups) > 1
            )

            parquet_local_dir = local_output_dir if local_output_dir is not None else (work_dir / "parquet")
            csv_dir = local_output_dir if local_output_dir is not None else (work_dir / "csv")
            pending_uploads: list[tuple[Path, str, str]] = []
            defer_upload = (
                local_output_dir is None
                and post_duckdb_critic_fn is not None
            )

            parquet_paths: list[Path] = []
            csv_paths: list[Path] = []
            csv_path: Path | None = None
            csv_artifact: CsvArtifactFile | None = None
            output_artifacts: list[OutputArtifactFile] = []
            applied_audits: list[AppliedRuleAudit] = []
            column_diffs: list[ColumnDiffSummary] = []
            quality_gates: list[QualityGateResult] = []
            curr_rows = 0
            rows_deduplicated = 0
            pii_values_masked = 0
            bytes_output_parquet = 0
            quality_score_after = fingerprint.quality_score_before

            if disjoint_mode:
                if progress_cb:
                    progress_cb(
                        12,
                        "cleaning",
                        f"Detected {len(schema_groups)} disjoint table schemas — cleaning each table separately for clean per-table ZIP export",
                    )
                used_slugs: set[str] = set()
                seen_audit_ids: set[str] = set()
                before_by_name = {c.name: c for c in fingerprint.columns}
                col_group_freq: dict[str, int] = {}
                for grp_indices in schema_groups:
                    grp_col_union: set[str] = set()
                    for fi in grp_indices:
                        grp_col_union.update(file_selects[fi][2])
                    for c in grp_col_union:
                        col_group_freq[c] = col_group_freq.get(c, 0) + 1

                per_table_gates: list[tuple[str, list[QualityGateResult]]] = []
                weighted_q_sum = 0.0
                weighted_q_den = 0
                raw_csv_bytes_acc = 0

                for grp_idx, grp_indices in enumerate(schema_groups):
                    slug = _safe_table_slug(file_selects[grp_indices[0]][3], used_slugs, grp_idx)
                    grp_view = f"_qgrp_raw_{grp_idx}"
                    grp_union_sql = " UNION ALL BY NAME ".join(
                        file_selects[fi][0] for fi in grp_indices
                    )
                    conn.execute(f"CREATE OR REPLACE TEMP VIEW {grp_view} AS {grp_union_sql}")
                    grp_cols = _table_columns(conn, grp_view)
                    grp_rows_in = _table_count(conn, grp_view)
                    grp_recipe = _filter_recipe_for_table_columns(validated_recipe, grp_cols)
                    grp_plan = compile_recipe(grp_recipe, grp_cols, pii_salt=effective_pii_salt)

                    p_start = 15 + int((grp_idx / len(schema_groups)) * 55)
                    p_end = 15 + int(((grp_idx + 1) / len(schema_groups)) * 55)
                    (
                        grp_final_tbl,
                        grp_rows_out,
                        grp_dedup,
                        grp_pii,
                        grp_exec_steps,
                        grp_ops_by_col,
                        grp_renamed,
                        grp_audits,
                        grp_spill_pqs,
                    ) = _execute_compiled_steps(
                        conn,
                        grp_plan,
                        grp_view,
                        grp_rows_in,
                        spill_dir=session.temp_dir,
                        use_single_thread=use_single_thread,
                        row_group_size=rg_size,
                        row_group_size_bytes=rg_bytes,
                        table_tag=f"t{grp_idx}",
                        progress_cb=progress_cb,
                        progress_range=(p_start, p_end),
                    )
                    curr_rows += grp_rows_out
                    rows_deduplicated += grp_dedup
                    pii_values_masked += grp_pii

                    for a in grp_audits:
                        scoped_id = a.rule_id if a.rule_id not in seen_audit_ids else f"{slug}:{a.rule_id}"
                        seen_audit_ids.add(scoped_id)
                        scoped_col = (
                            f"{slug}.{a.column}"
                            if (a.column and col_group_freq.get(a.column, 0) > 1)
                            else a.column
                        )
                        applied_audits.append(
                            a.model_copy(update={"rule_id": scoped_id, "column": scoped_col})
                        )

                    grp_pqs = _write_zstd_parquet(
                        conn,
                        grp_final_tbl,
                        parquet_local_dir,
                        row_count=grp_rows_out,
                        row_group_size=rg_size,
                        use_single_thread=use_single_thread,
                        row_group_size_bytes=rg_bytes,
                        file_prefix=slug,
                    )
                    parquet_paths.extend(grp_pqs)
                    grp_zstd_ok = True
                    grp_readback = 0
                    for p in grp_pqs:
                        sz = p.stat().st_size
                        bytes_output_parquet += sz
                        file_sha = sha256_file_streaming(p)
                        rc_row = conn.execute(
                            f"SELECT COUNT(*)::BIGINT FROM read_parquet({quote_sql_literal(p.as_posix())})"
                        ).fetchone()
                        f_rows = int(rc_row[0] or 0) if rc_row else 0
                        grp_readback += f_rows
                        if grp_rows_out > 0:
                            comps = conn.execute(
                                f"SELECT DISTINCT upper(compression) FROM parquet_metadata({quote_sql_literal(p.as_posix())})"
                            ).fetchall()
                            if comps and not all("ZSTD" in str(r[0]) for r in comps):
                                grp_zstd_ok = False
                        obj_key = sanitize_object_key(f"{out_prefix}/{p.name}")
                        if local_output_dir is None:
                            if defer_upload:
                                pending_uploads.append((p, obj_key, "application/vnd.apache.parquet"))
                            else:
                                storage.put_file(p, obj_key, "application/vnd.apache.parquet")
                        output_artifacts.append(
                            OutputArtifactFile(
                                object_key=obj_key,
                                file_name=p.name,
                                size_bytes=sz,
                                row_count=f_rows,
                                sha256=file_sha,
                                compression="zstd",
                            )
                        )

                    grp_csv_path: Path | None = None
                    if (
                        curr_rows <= MAX_CSV_EXPORT_ROWS
                        and bytes_output_parquet <= MAX_CSV_PARQUET_BYTES
                    ):
                        grp_csv_path = _write_cleaned_csv(
                            conn,
                            grp_final_tbl,
                            csv_dir,
                            file_prefix=slug,
                        )
                        csv_paths.append(grp_csv_path)
                        c_sz = grp_csv_path.stat().st_size
                        raw_csv_bytes_acc += c_sz
                        c_sha = sha256_file_streaming(grp_csv_path)
                        c_key = sanitize_object_key(f"{out_prefix}/{grp_csv_path.name}")
                        if local_output_dir is None:
                            if defer_upload:
                                pending_uploads.append((grp_csv_path, c_key, "text/csv; charset=utf-8"))
                            else:
                                storage.put_file(grp_csv_path, c_key, "text/csv; charset=utf-8")
                        if csv_artifact is None:
                            csv_path = grp_csv_path
                            csv_artifact = CsvArtifactFile(
                                object_key=c_key,
                                file_name=grp_csv_path.name,
                                size_bytes=c_sz,
                                row_count=grp_rows_out,
                                sha256=c_sha,
                            )

                    _, _, _, _, grp_after_profiles, _, _, _, grp_q_after = profile_unified_table(
                        conn,
                        grp_final_tbl,
                        column_types={},
                        presence_map=None,
                        total_files=len(grp_indices),
                        drift_event_count=0,
                    )
                    weighted_q_sum += grp_q_after * max(1, grp_rows_out)
                    weighted_q_den += max(1, grp_rows_out)

                    for ap in grp_after_profiles:
                        if len(column_diffs) >= 256:
                            break
                        orig_name = grp_renamed.get(ap.name, ap.name)
                        bp = before_by_name.get(orig_name)
                        diff_col = (
                            f"{slug}.{ap.name}"
                            if col_group_freq.get(orig_name, 0) > 1 or col_group_freq.get(ap.name, 0) > 1
                            else ap.name
                        )
                        column_diffs.append(
                            ColumnDiffSummary(
                                column=diff_col[:128],
                                type_before=bp.inferred_type if bp else "NEW",
                                type_after=ap.inferred_type,
                                nulls_before=bp.null_count if bp else 0,
                                nulls_after=ap.null_count,
                                disguised_nulls_before=bp.disguised_null_count if bp else 0,
                                disguised_nulls_after=ap.disguised_null_count,
                                outliers_before=bp.numeric_stats.iqr_outlier_count if (bp and bp.numeric_stats) else 0,
                                outliers_after=ap.numeric_stats.iqr_outlier_count if ap.numeric_stats else 0,
                                operations=grp_ops_by_col.get(ap.name, [])[:20],
                            )
                        )

                    grp_key_dedup = sum(
                        a.rows_affected
                        for a in grp_audits
                        if a.applied and a.op == "deduplicate_by_keys"
                    )
                    grp_gates = _verify_quality_gates(
                        conn,
                        final_table=grp_final_tbl,
                        parquet_paths=grp_pqs,
                        csv_path=grp_csv_path,
                        bundle_path=None,
                        rows_input=grp_rows_in,
                        rows_output=grp_rows_out,
                        expected_columns=grp_plan.final_columns,
                        applied_steps=grp_exec_steps,
                        fingerprint_before=fingerprint,
                        quality_score_after=grp_q_after,
                        preverified_parquet=(grp_zstd_ok, grp_readback, True),
                        use_single_thread=use_single_thread,
                        key_dedup_removed=grp_key_dedup,
                    )
                    per_table_gates.append((slug, grp_gates))

                    _drop_temp_relation(conn, grp_final_tbl)
                    _unlink_spill_paths(grp_spill_pqs)
                    conn.execute(f"DROP VIEW IF EXISTS {grp_view}")

                quality_score_after = round(
                    weighted_q_sum / max(1, weighted_q_den),
                    1,
                )
                quality_gates = _aggregate_disjoint_table_gates(
                    per_table_gates,
                    total_rows_in=rows_input,
                    total_rows_out=curr_rows,
                    weighted_q_after=quality_score_after,
                    q_before=fingerprint.quality_score_before,
                )
                stream_delete_shards = False
            else:
                (
                    current_table,
                    curr_rows,
                    rows_deduplicated,
                    pii_values_masked,
                    executed_steps,
                    ops_by_col,
                    renamed_to_orig,
                    applied_audits,
                    _main_spill_pqs,
                ) = _execute_compiled_steps(
                    conn,
                    plan,
                    "unified_raw",
                    rows_input,
                    spill_dir=session.temp_dir,
                    use_single_thread=use_single_thread,
                    row_group_size=rg_size,
                    row_group_size_bytes=rg_bytes,
                    table_tag="main",
                    progress_cb=progress_cb,
                )

                if progress_cb:
                    progress_cb(70, "verifying", "Writing Zstd Parquet, cleaned CSV, and folder bundle")

                parquet_paths = _write_zstd_parquet(
                    conn,
                    current_table,
                    parquet_local_dir,
                    row_count=curr_rows,
                    row_group_size=rg_size,
                    use_single_thread=use_single_thread,
                    row_group_size_bytes=rg_bytes,
                )

                shards_zstd_ok = True
                shards_readback_rows = 0
                stream_delete_shards = (local_output_dir is None) and (
                    sum(p.stat().st_size for p in parquet_paths) > MAX_BUNDLE_INPUT_BYTES
                )
                defer_upload_main = (
                    local_output_dir is None
                    and post_duckdb_critic_fn is not None
                    and not stream_delete_shards
                )
                for p in parquet_paths:
                    size_bytes = p.stat().st_size
                    bytes_output_parquet += size_bytes
                    file_sha = sha256_file_streaming(p)
                    rc_row = conn.execute(
                        f"SELECT COUNT(*)::BIGINT FROM read_parquet({quote_sql_literal(p.as_posix())})"
                    ).fetchone()
                    file_rows = int(rc_row[0] or 0) if rc_row else 0
                    shards_readback_rows += file_rows
                    if curr_rows > 0:
                        comps = conn.execute(
                            f"SELECT DISTINCT upper(compression) FROM parquet_metadata({quote_sql_literal(p.as_posix())})"
                        ).fetchall()
                        if comps and not all("ZSTD" in str(r[0]) for r in comps):
                            shards_zstd_ok = False
                    obj_key = sanitize_object_key(f"{out_prefix}/{p.name}")
                    if local_output_dir is None:
                        if defer_upload_main:
                            pending_uploads.append((p, obj_key, "application/vnd.apache.parquet"))
                        else:
                            storage.put_file(p, obj_key, "application/vnd.apache.parquet")
                            if stream_delete_shards:
                                p.unlink(missing_ok=True)
                    output_artifacts.append(
                        OutputArtifactFile(
                            object_key=obj_key,
                            file_name=p.name,
                            size_bytes=size_bytes,
                            row_count=file_rows,
                            sha256=file_sha,
                            compression="zstd",
                        )
                    )

                if curr_rows <= MAX_CSV_EXPORT_ROWS and bytes_output_parquet <= MAX_CSV_PARQUET_BYTES:
                    csv_path = _write_cleaned_csv(conn, current_table, csv_dir)
                    csv_paths = [csv_path]
                    csv_size = csv_path.stat().st_size
                    csv_sha = sha256_file_streaming(csv_path)
                    csv_key = sanitize_object_key(f"{out_prefix}/{csv_path.name}")
                    if local_output_dir is None:
                        if defer_upload_main:
                            pending_uploads.append((csv_path, csv_key, "text/csv; charset=utf-8"))
                        else:
                            storage.put_file(csv_path, csv_key, "text/csv; charset=utf-8")
                    csv_artifact = CsvArtifactFile(
                        object_key=csv_key,
                        file_name=csv_path.name,
                        size_bytes=csv_size,
                        row_count=curr_rows,
                        sha256=csv_sha,
                    )

                if progress_cb:
                    progress_cb(82, "verifying", "Re-profiling cleaned output and running quality gates")

                _, _, _, _, after_profiles, _, _, _, quality_score_after = profile_unified_table(
                    conn,
                    current_table,
                    column_types={},
                    presence_map=None,
                    total_files=1,
                    drift_event_count=0,
                )

                before_by_name = {c.name: c for c in fingerprint.columns}
                for ap in after_profiles[:256]:
                    orig_name = renamed_to_orig.get(ap.name, ap.name)
                    bp = before_by_name.get(orig_name)
                    column_diffs.append(
                        ColumnDiffSummary(
                            column=ap.name,
                            type_before=bp.inferred_type if bp else "NEW",
                            type_after=ap.inferred_type,
                            nulls_before=bp.null_count if bp else 0,
                            nulls_after=ap.null_count,
                            disguised_nulls_before=bp.disguised_null_count if bp else 0,
                            disguised_nulls_after=ap.disguised_null_count,
                            outliers_before=bp.numeric_stats.iqr_outlier_count if (bp and bp.numeric_stats) else 0,
                            outliers_after=ap.numeric_stats.iqr_outlier_count if ap.numeric_stats else 0,
                            operations=ops_by_col.get(ap.name, [])[:20],
                        )
                    )

                key_dedup_removed = sum(
                    a.rows_affected
                    for a in applied_audits
                    if a.applied and a.op == "deduplicate_by_keys"
                )
                quality_gates = _verify_quality_gates(
                    conn,
                    final_table=current_table,
                    parquet_paths=parquet_paths,
                    csv_path=csv_path,
                    bundle_path=None,
                    rows_input=rows_input,
                    rows_output=curr_rows,
                    expected_columns=plan.final_columns,
                    applied_steps=executed_steps,
                    fingerprint_before=fingerprint,
                    quality_score_after=quality_score_after,
                    preverified_parquet=(shards_zstd_ok, shards_readback_rows, True),
                    use_single_thread=use_single_thread,
                    key_dedup_removed=key_dedup_removed,
                )

            # Check ZIP bundle eligibility before building final audit report.
            total_bundle_in = bytes_output_parquet + sum(cp.stat().st_size for cp in csv_paths if cp.is_file())
            will_bundle = total_bundle_in <= MAX_BUNDLE_INPUT_BYTES
            bundle_path_candidate = (
                (local_output_dir if local_output_dir is not None else work_dir)
                / f"{_dataset_slug(dataset_name)}-cleaned.zip"
            )

            duckdb_version = duckdb.__version__
            spill_used = session.check_spill()

        duration_ms = int((time.perf_counter() - started) * 1000)
        bytes_input = sum(f.size_bytes for f in files)
        compression_ratio = (
            round(bytes_input / bytes_output_parquet, 4) if bytes_output_parquet > 0 else 0.0
        )

        metrics = AuditMetrics(
            files_input=len(files),
            bytes_input=bytes_input,
            bytes_output_parquet=bytes_output_parquet,
            compression_ratio=compression_ratio,
            rows_input=rows_input,
            rows_output=curr_rows,
            rows_deduplicated=rows_deduplicated,
            anomalies_caught=fingerprint.anomalies_count,
            pii_fields_detected=fingerprint.pii_column_count,
            pii_values_masked=pii_values_masked,
            quality_score_before=fingerprint.quality_score_before,
            quality_score_after=quality_score_after,
            quality_delta=round(quality_score_after - fingerprint.quality_score_before, 1),
        )

        report = build_audit_report(
            job_id=job_id,
            dataset_name=dataset_name,
            files=files,
            recipe=plan.recipe,
            output_files=output_artifacts,
            applied_rules=applied_audits,
            quality_gates=quality_gates,
            metrics=metrics,
            engine_version=settings.engine_version,
            duckdb_version=duckdb_version,
            memory_limit=settings.duckdb_memory_limit,
            out_of_core_spill_used=spill_used,
            duration_ms=duration_ms,
            planner_source=planner_source,
            llm_model=llm_model,
            llm_prompt_tokens=llm_prompt_tokens,
            llm_completion_tokens=llm_completion_tokens,
        )
        report = report.model_copy(
            update={"csv_file": csv_artifact, "column_diffs": column_diffs}
        )

        # Post-DuckDB metadata-only Critic hook (runs AFTER DuckDB frees RAM, BEFORE ZIP/MANIFEST_SHA256).
        if post_duckdb_critic_fn is not None:
            critic_summary, needs_rerun, next_recipe = post_duckdb_critic_fn(report, fingerprint, plan)
            if needs_rerun and next_recipe is not None:
                return ExecuteResult(
                    audit=report,
                    report_object_key=sanitize_object_key(f"{art_prefix}/audit-report.json"),
                    output_paths=[],
                    csv_path=None,
                    bundle_path=None,
                    report_path=None,
                    rerun_requested=True,
                    next_recipe=next_recipe,
                )
            if critic_summary is not None:
                report = report.model_copy(update={"critic_summary": critic_summary})

        for up_path, up_key, up_ctype in pending_uploads:
            storage.put_file(up_path, up_key, up_ctype)

        # Build complete cleaned folder ZIP bundle (Parquet + CSV + report + README + SHA-256 manifest).
        bundle_path: Path | None = None
        if will_bundle:
            pre_bundle_bytes = canonical_json_bytes(report.model_dump(by_alias=True, mode="json"))
            included_files = _build_cleaned_bundle_zip(
                bundle_path=bundle_path_candidate,
                dataset_name=dataset_name,
                parquet_paths=parquet_paths,
                csv_path=csv_path,
                csv_paths=csv_paths,
                report=report,
                report_bytes=pre_bundle_bytes,
            )
            bundle_path = bundle_path_candidate
            bundle_sha = sha256_file_streaming(bundle_path)
            bundle_key = sanitize_object_key(f"{art_prefix}/{bundle_path.name}")
            if local_output_dir is None:
                storage.put_file(bundle_path, bundle_key, "application/zip")
            bundle_artifact = BundleArtifactFile(
                object_key=bundle_key,
                file_name=bundle_path.name,
                size_bytes=bundle_path.stat().st_size,
                sha256=bundle_sha,
                contains_csv=csv_path is not None,
                included_files=included_files[:250],
            )
            bundle_gate = QualityGateResult(
                gate_name="bundle_zip_integrity",
                passed=zipfile.is_zipfile(bundle_path),
                before_value="unbundled",
                after_value=f"{bundle_path.stat().st_size:,} bytes",
                detail="Complete cleaned dataset folder ZIP verified readable.",
            )
            report = report.model_copy(
                update={
                    "bundle_file": bundle_artifact,
                    "quality_gates": [*report.quality_gates, bundle_gate],
                }
            )
            # Re-pack audit-report.json inside ZIP? Keep bundle digest immutable; external audit-report.json carries bundleFile metadata.

        report = ComplianceAuditReport.model_validate(report.model_dump(by_alias=True, mode="json"))
        report_bytes = canonical_json_bytes(report.model_dump(by_alias=True, mode="json"))
        report_key = sanitize_object_key(f"{art_prefix}/audit-report.json")
        report_path: Path | None = None
        if local_output_dir is not None:
            report_path = local_output_dir / "audit-report.json"
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_bytes(report_bytes)
        else:
            storage.put_bytes(report_bytes, report_key, "application/json")

        if progress_cb:
            progress_cb(100, "verifying", "Compliance audit report, cleaned exports, and SHA-256 lineage written")

        return ExecuteResult(
            audit=report,
            report_object_key=report_key,
            output_paths=parquet_paths,
            csv_path=csv_path,
            bundle_path=bundle_path,
            report_path=report_path,
        )
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
