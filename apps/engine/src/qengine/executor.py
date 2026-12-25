"""Pass 3 & 4 executor: unified ingestion, compiled SQL execution, Zstd Parquet export, and gates."""

from __future__ import annotations

import math
import secrets
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import duckdb

from qengine.compiler import CompiledStep, compile_recipe, quote_ident
from qengine.config import EngineSettings
from qengine.lineage import build_audit_report, canonical_json_bytes, sha256_file_streaming
from qengine.models import (
    AppliedRuleAudit,
    AuditMetrics,
    CleaningRecipe,
    ComplianceAuditReport,
    DatasetFingerprint,
    InputManifestFile,
    OutputArtifactFile,
    QualityGateResult,
    RecipeSource,
)
from qengine.pii import PII_PATTERNS
from qengine.profiler import (
    build_unified_raw_view,
    profile_unified_table,
    run_pass1_profile,
    safe_double_expr,
)
from qengine.storage import (
    DuckDBSession,
    StorageBackend,
    quote_sql_literal,
    sanitize_object_key,
)

SHARD_ROW_THRESHOLD = 2_000_000
ProgressFn = Callable[[int, str, str], None]


@dataclass(frozen=True)
class ExecuteResult:
    audit: ComplianceAuditReport
    report_object_key: str
    output_paths: list[Path]
    report_path: Path | None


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


def _execute_step(
    conn: duckdb.DuckDBPyConnection,
    step: CompiledStep,
    prev_table: str,
    next_table: str,
    prev_rows: int,
) -> tuple[bool, str | None, int, int, int, bool]:
    """Execute one CompiledStep into next_table.

    Returns (applied, skipped_reason, rows_affected, new_rows, pii_masked_delta, dedup_delta_flag).
    """
    rule = step.rule
    cols = _table_columns(conn, prev_table)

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
            f"({step.select_expr_sql}) AS {quote_ident(c)}" if c == step.target_column else quote_ident(c)
            for c in cols
        ]
        conn.execute(
            f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT {', '.join(select_list)} FROM {prev_table}",
            step.params,
        )
        pii_delta = non_null_changed if step.pii_type is not None else 0
        return True, None, rows_affected, prev_rows, pii_delta, False

    if step.kind == "filter_rows":
        assert step.where_sql is not None
        conn.execute(
            f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT * FROM {prev_table} WHERE {step.where_sql}",
            step.params,
        )
        curr_rows = _table_count(conn, next_table)
        return True, None, max(0, prev_rows - curr_rows), curr_rows, 0, False

    if step.kind == "drop_column":
        assert step.target_column is not None
        keep_cols = [quote_ident(c) for c in cols if c != step.target_column]
        conn.execute(
            f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT {', '.join(keep_cols)} FROM {prev_table}"
        )
        return True, None, prev_rows, prev_rows, 0, False

    if step.kind == "rename_column":
        assert step.target_column is not None and step.new_name is not None
        select_list = [
            f"{quote_ident(c)} AS {quote_ident(step.new_name)}" if c == step.target_column else quote_ident(c)
            for c in cols
        ]
        conn.execute(
            f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT {', '.join(select_list)} FROM {prev_table}"
        )
        return True, None, 0, prev_rows, 0, False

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
            return False, "Insufficient numeric variance for IQR bounds", 0, prev_rows, 0, False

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
                f"({clip_expr}) AS {quote_ident(c)}" if c == step.target_column else quote_ident(c)
                for c in cols
            ]
            conn.execute(
                f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT {', '.join(select_list)} FROM {prev_table}",
                [low, low, high, high],
            )
            return True, None, affected, prev_rows, 0, False

        # filter_outlier_iqr: preserve NULL rows, drop out-of-bounds values.
        conn.execute(
            f"""
            CREATE OR REPLACE TEMP TABLE {next_table} AS
            SELECT * FROM {prev_table}
            WHERE {num_expr} IS NULL OR ({num_expr} >= ? AND {num_expr} <= ?)
            """,
            [low, high],
        )
        curr_rows = _table_count(conn, next_table)
        return True, None, max(0, prev_rows - curr_rows), curr_rows, 0, False

    if step.kind == "impute_dynamic":
        assert step.target_column is not None and step.impute_strategy in ("median", "mean")
        qcol = quote_ident(step.target_column)
        num_expr = f"CAST({qcol} AS DOUBLE)" if _column_is_numeric(conn, prev_table, step.target_column) else safe_double_expr(qcol)
        agg_sql = f"approx_quantile({num_expr}, 0.50)" if step.impute_strategy == "median" else f"AVG({num_expr})"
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
            return False, f"No non-null numeric values available for {step.impute_strategy} imputation", 0, prev_rows, 0, False

        aff_row = conn.execute(
            f"SELECT COUNT(*)::BIGINT FROM {prev_table} WHERE {num_expr} IS NULL"
        ).fetchone()
        affected = int(aff_row[0] or 0) if aff_row else 0
        select_list = [
            f"(COALESCE({num_expr}, ?)) AS {quote_ident(c)}" if c == step.target_column else quote_ident(c)
            for c in cols
        ]
        conn.execute(
            f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT {', '.join(select_list)} FROM {prev_table}",
            [fill_val],
        )
        return True, None, affected, prev_rows, 0, False

    if step.kind == "dedup_exact":
        if not step.dedup_columns:
            conn.execute(
                f"CREATE OR REPLACE TEMP TABLE {next_table} AS SELECT DISTINCT * FROM {prev_table}"
            )
        else:
            part_sql = ", ".join(quote_ident(c) for c in step.dedup_columns)
            conn.execute(
                f"""
                CREATE OR REPLACE TEMP TABLE {next_table} AS
                SELECT * FROM {prev_table}
                QUALIFY row_number() OVER (PARTITION BY {part_sql}) = 1
                """
            )
        curr_rows = _table_count(conn, next_table)
        return True, None, max(0, prev_rows - curr_rows), curr_rows, 0, True

    if step.kind == "dedup_keys":
        part_sql = ", ".join(quote_ident(c) for c in step.dedup_columns)
        order_sql = ""
        if step.order_by_column:
            direction = "ASC" if step.keep == "first" else "DESC"
            order_sql = f" ORDER BY {quote_ident(step.order_by_column)} {direction} NULLS LAST"
        conn.execute(
            f"""
            CREATE OR REPLACE TEMP TABLE {next_table} AS
            SELECT * FROM {prev_table}
            QUALIFY row_number() OVER (PARTITION BY {part_sql}{order_sql}) = 1
            """
        )
        curr_rows = _table_count(conn, next_table)
        return True, None, max(0, prev_rows - curr_rows), curr_rows, 0, True

    raise ValueError(f"Unsupported compiled step kind for rule {rule.id}: {step.kind}")


def _write_zstd_parquet(
    conn: duckdb.DuckDBPyConnection,
    table_name: str,
    out_dir: Path,
    *,
    row_count: int,
    row_group_size: int,
) -> list[Path]:
    """Export final table to Zstd-compressed Apache Parquet (single file or sharded for huge outputs)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    if row_count > SHARD_ROW_THRESHOLD:
        shard_dir = out_dir / "parts"
        shard_dir.mkdir(parents=True, exist_ok=True)
        conn.execute(
            f"COPY {table_name} TO {quote_sql_literal(shard_dir.as_posix())} "
            f"(FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE {int(row_group_size)}, "
            "FILE_SIZE_BYTES '256MB')"
        )
        paths = sorted(shard_dir.glob("*.parquet"))
        renamed: list[Path] = []
        for idx, p in enumerate(paths):
            target = out_dir / f"part-{idx:04d}.parquet"
            shutil.move(str(p), str(target))
            renamed.append(target)
        shutil.rmtree(shard_dir, ignore_errors=True)
        return renamed

    target = out_dir / "cleaned.parquet"
    conn.execute(
        f"COPY {table_name} TO {quote_sql_literal(target.as_posix())} "
        f"(FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE {int(row_group_size)})"
    )
    return [target]


def _verify_quality_gates(
    conn: duckdb.DuckDBPyConnection,
    *,
    final_table: str,
    parquet_paths: list[Path],
    rows_input: int,
    rows_output: int,
    expected_columns: tuple[str, ...],
    applied_steps: list[tuple[CompiledStep, bool]],
    fingerprint_before: DatasetFingerprint,
    quality_score_after: float,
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

    # 2. Deduplication gate (only when dedup rule was applied).
    exact_dedup_applied = any(s.kind == "dedup_exact" and ok and not s.dedup_columns for s, ok in applied_steps)
    key_dedup_steps = [s for s, ok in applied_steps if s.kind == "dedup_keys" and ok]
    if exact_dedup_applied:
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
            kdup_res = conn.execute(
                f"""
                SELECT COALESCE(SUM(cnt - 1), 0)::BIGINT
                FROM (SELECT COUNT(*)::BIGINT AS cnt FROM {final_table} GROUP BY {k_sql} HAVING COUNT(*) > 1)
                """
            ).fetchone()
            rem_kdups = int(kdup_res[0] or 0) if kdup_res else 0
            gates.append(
                QualityGateResult(
                    gate_name="key_deduplication_integrity",
                    passed=rem_kdups == 0,
                    before_value=f"keys={','.join(last_key.dedup_columns)}",
                    after_value=f"{rem_kdups:,} duplicate keys",
                    detail="All deduplication keys are unique in output Parquet."
                    if rem_kdups == 0
                    else f"{rem_kdups} duplicate key rows remain.",
                )
            )

    # 3. Disguised null cleanup gate.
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
            trimmed = f"trim({as_str})"
            preds = []
            params: list[str] = []
            trimmed_toks = [t for t in s.disguised_tokens if t not in ("", " ")]
            if "" in s.disguised_tokens:
                preds.append(f"{as_str} = ''")
            if " " in s.disguised_tokens:
                preds.append(f"({as_str} <> '' AND {trimmed} = '')")
            if trimmed_toks:
                preds.append(f"{trimmed} IN ({', '.join('?' for _ in trimmed_toks)})")
                params.extend(trimmed_toks)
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

    # 4. PII masking verification gate (RE2 regex scan on surviving masked columns).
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

    # 5. Schema completeness & Zstd Parquet readability gate.
    missing_expected = [c for c in expected_columns if c not in live_cols]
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

    # 6. Quality score delta gate.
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
) -> ExecuteResult:
    """Execute Pass 3 cleaning + Zstd Parquet export + verification gates + Pass 4 audit lineage."""
    started = time.perf_counter()
    validated_recipe = (
        recipe
        if isinstance(recipe, CleaningRecipe)
        else CleaningRecipe.model_validate(recipe)
    )
    out_prefix = sanitize_object_key(output_prefix or f"clean/{job_id}")
    art_prefix = sanitize_object_key(artifact_prefix or f"artifacts/{job_id}")
    work_dir = Path(tempfile.mkdtemp(prefix=f"qout_{job_id[:24]}_"))

    try:
        with DuckDBSession(settings, storage, job_id=f"{job_id}_exec") as session:
            conn = session.conn
            if progress_cb:
                progress_cb(5, "cleaning", "Ingesting multi-file dataset into unified DuckDB view")

            if fingerprint is None:
                fingerprint = run_pass1_profile(
                    conn,
                    storage,
                    job_id=job_id,
                    files=files,
                    max_fingerprint_bytes=settings.fingerprint_max_bytes,
                )
            else:
                build_unified_raw_view(conn, storage, files, view_name="unified_raw")

            initial_cols = _table_columns(conn, "unified_raw")
            rows_input = _table_count(conn, "unified_raw")

            if settings.storage_mode == "s3" and not settings.pii_hash_salt_secret:
                raise RuntimeError(
                    "PII_HASH_SALT_SECRET must be configured when STORAGE_MODE='s3'"
                )
            effective_pii_salt = settings.pii_hash_salt_secret or secrets.token_hex(32)

            # Compile strictly whitelisted JSON recipe -> parameterized SQL plan.
            plan = compile_recipe(
                validated_recipe,
                initial_cols,
                pii_salt=effective_pii_salt,
            )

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

            current_table = "unified_raw"
            curr_rows = rows_input
            rows_deduplicated = 0
            pii_values_masked = 0
            executed_steps: list[tuple[CompiledStep, bool]] = []
            total_steps = len(plan.steps)

            for idx, step in enumerate(plan.steps):
                next_table = f"_qstep_{idx}"
                applied, skipped_reason, affected, next_rows, pii_delta, is_dedup = _execute_step(
                    conn, step, current_table, next_table, curr_rows
                )
                if is_dedup and applied:
                    rows_deduplicated += affected
                pii_values_masked += pii_delta
                executed_steps.append((step, applied))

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
                    conn.execute(f"DROP TABLE IF EXISTS {current_table}")
                current_table = next_table
                curr_rows = next_rows

                if progress_cb and total_steps > 0:
                    pct = 15 + int(((idx + 1) / total_steps) * 50)
                    progress_cb(
                        pct,
                        "cleaning",
                        f"Applied rule {idx + 1}/{total_steps}: {step.rule.op}"
                        + (f" on {step.target_column}" if step.target_column else ""),
                    )

            # Materialize final_table if no rules ran.
            if current_table == "unified_raw":
                conn.execute("CREATE OR REPLACE TEMP TABLE _qfinal AS SELECT * FROM unified_raw")
                current_table = "_qfinal"

            if progress_cb:
                progress_cb(70, "verifying", "Writing Zstd-compressed Apache Parquet output")

            parquet_local_dir = local_output_dir if local_output_dir is not None else (work_dir / "parquet")
            parquet_paths = _write_zstd_parquet(
                conn,
                current_table,
                parquet_local_dir,
                row_count=curr_rows,
                row_group_size=settings.duckdb_row_group_size,
            )

            # Compute output file digests & upload (if R2 or local store destination differs).
            output_artifacts: list[OutputArtifactFile] = []
            bytes_output_parquet = 0
            for p in parquet_paths:
                size_bytes = p.stat().st_size
                bytes_output_parquet += size_bytes
                file_sha = sha256_file_streaming(p)
                rc_row = conn.execute(
                    f"SELECT COUNT(*)::BIGINT FROM read_parquet({quote_sql_literal(p.as_posix())})"
                ).fetchone()
                file_rows = int(rc_row[0] or 0) if rc_row else 0
                obj_key = sanitize_object_key(f"{out_prefix}/{p.name}")
                if local_output_dir is None:
                    storage.put_file(p, obj_key, "application/vnd.apache.parquet")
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

            if progress_cb:
                progress_cb(85, "verifying", "Running post-cleaning verification gates and quality re-score")

            # Re-profile cleaned table for honest qualityScoreAfter (0 LLM tokens).
            _, _, _, _, _, _, _, quality_score_after = profile_unified_table(
                conn,
                current_table,
                column_types={},
                presence_map=None,
                total_files=1,
                drift_event_count=0,
            )

            quality_gates = _verify_quality_gates(
                conn,
                final_table=current_table,
                parquet_paths=parquet_paths,
                rows_input=rows_input,
                rows_output=curr_rows,
                expected_columns=plan.final_columns,
                applied_steps=executed_steps,
                fingerprint_before=fingerprint,
                quality_score_after=quality_score_after,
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
            progress_cb(100, "verifying", "Compliance audit report and SHA-256 lineage written")

        return ExecuteResult(
            audit=report,
            report_object_key=report_key,
            output_paths=parquet_paths,
            report_path=report_path,
        )
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
