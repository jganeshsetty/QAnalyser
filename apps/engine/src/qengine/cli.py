"""Reproducible CLI for running full Pass 1-4 QAnalysis pipeline on a local folder."""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path

from qengine.config import EngineSettings
from qengine.executor import run_execute_job
from qengine.lineage import sha256_file_streaming
from qengine.models import InputManifestFile, SupportedFileFormat
from qengine.planner_client import build_deterministic_recipe
from qengine.profiler import run_pass1_profile
from qengine.storage import DuckDBSession, LocalStorageBackend


def _detect_format(path: Path) -> SupportedFileFormat | None:
    lower = path.name.lower()
    if lower.endswith(".csv"):
        return "csv"
    if lower.endswith(".tsv"):
        return "tsv"
    if lower.endswith(".parquet"):
        return "parquet"
    if lower.endswith(".jsonl") or lower.endswith(".ndjson"):
        return "jsonl"
    if lower.endswith(".json"):
        return "json"
    return None


def _discover_folder_files(input_dir: Path) -> list[InputManifestFile]:
    root = input_dir.resolve()
    files: list[InputManifestFile] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        fmt = _detect_format(p)
        if fmt is None:
            continue
        rel = p.relative_to(root).as_posix()
        digest = sha256_file_streaming(p) if p.stat().st_size <= 256 * 1024 * 1024 else None
        files.append(
            InputManifestFile(
                file_id=f"file_{len(files) + 1:04d}",
                relative_path=rel,
                file_format=fmt,
                size_bytes=p.stat().st_size,
                object_key=rel,
                client_sha256=digest,
            )
        )
    if not files:
        raise ValueError(f"No supported dataset files (csv/tsv/parquet/jsonl/json) found in {root}")
    return files


def run_local(
    *,
    input_dir: Path,
    output_dir: Path,
    dataset_name: str,
    job_id: str | None = None,
    recipe_path: Path | None = None,
) -> int:
    jid = job_id or f"local_{uuid.uuid4().hex[:12]}"
    settings = EngineSettings.from_env()
    storage = LocalStorageBackend(root_dir=input_dir.resolve())
    files = _discover_folder_files(input_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    with DuckDBSession(settings, storage, job_id=f"{jid}_prof") as session:
        fp = run_pass1_profile(
            session.conn,
            storage,
            job_id=jid,
            files=files,
            max_fingerprint_bytes=settings.fingerprint_max_bytes,
            progress_cb=lambda pct, stage, msg: print(f"[{pct:3d}%] {stage}: {msg}"),
        )

    fp_path = output_dir / "fingerprint.json"
    fp_path.write_text(
        json.dumps(fp.model_dump(by_alias=True, mode="json"), indent=2),
        encoding="utf-8",
    )

    if recipe_path is not None:
        recipe_data = json.loads(recipe_path.read_text(encoding="utf-8"))
        planner_source = "user_edited"
    else:
        recipe_data = build_deterministic_recipe(fp)
        planner_source = "deterministic_fallback"

    res = run_execute_job(
        settings,
        storage,
        job_id=jid,
        dataset_name=dataset_name,
        files=files,
        recipe=recipe_data,
        fingerprint=fp,
        planner_source=planner_source,  # type: ignore[arg-type]
        local_output_dir=output_dir.resolve(),
        progress_cb=lambda pct, stage, msg: print(f"[{pct:3d}%] {stage}: {msg}"),
    )

    m = res.audit.metrics
    print(
        f"\nCompleted job {jid}: {m.rows_input:,} -> {m.rows_output:,} rows "
        f"({m.rows_deduplicated:,} deduplicated), "
        f"quality {m.quality_score_before:.1f} -> {m.quality_score_after:.1f}, "
        f"PII masked={m.pii_values_masked:,}, "
        f"lineage={res.audit.lineage.lineage_chain_sha256[:16]}..."
    )
    print(f"Audit report: {res.report_path}")
    return 0


def pack_parquet_all_varchar(*, input_path: Path, output_path: Path, row_group_bytes: str = "128MB") -> int:
    """Convert raw CSV/TSV (file or folder) to Zstd Parquet with all_varchar=true.

    Preserves leading zeros, mixed date strings, and disguised null tokens intact before upload,
    cutting 10-100 GB upload sizes ~4x-5x with zero silent type corruption.
    """
    import duckdb
    from qengine.storage import quote_sql_literal

    src = input_path.resolve()
    targets: list[Path] = []
    if src.is_file():
        targets = [src]
    elif src.is_dir():
        targets = sorted(
            p for p in src.rglob("*")
            if p.is_file() and p.suffix.lower() in (".csv", ".tsv")
        )
    if not targets:
        raise ValueError(f"No .csv or .tsv files found at {src}")

    conn = duckdb.connect(":memory:")
    conn.execute("SET preserve_insertion_order = false")
    try:
        if src.is_file():
            out_file = output_path.resolve()
            out_file.parent.mkdir(parents=True, exist_ok=True)
            delim = ", delim='\\t'" if src.suffix.lower() == ".tsv" else ""
            conn.execute(
                f"COPY (SELECT * FROM read_csv({quote_sql_literal(src.as_posix())}, "
                f"header=true, all_varchar=true, null_padding=true, auto_detect=true{delim})) "
                f"TO {quote_sql_literal(out_file.as_posix())} "
                f"(FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE_BYTES {quote_sql_literal(row_group_bytes)})"
            )
            print(f"Packed {src.name} -> {out_file} ({out_file.stat().st_size:,} bytes)")
            return 0

        out_dir = output_path.resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        for p in targets:
            rel = p.relative_to(src).with_suffix(".parquet")
            dest = out_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            delim = ", delim='\\t'" if p.suffix.lower() == ".tsv" else ""
            conn.execute(
                f"COPY (SELECT * FROM read_csv({quote_sql_literal(p.as_posix())}, "
                f"header=true, all_varchar=true, null_padding=true, auto_detect=true{delim})) "
                f"TO {quote_sql_literal(dest.as_posix())} "
                f"(FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE_BYTES {quote_sql_literal(row_group_bytes)})"
            )
            print(f"Packed {p.relative_to(src).as_posix()} -> {dest} ({dest.stat().st_size:,} bytes)")
        return 0
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="qengine", description="QAnalysis analytical engine CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser("run-local", help="Run Pass 1-4 pipeline on a local folder")
    run_p.add_argument("--input-dir", type=Path, required=True, help="Input directory containing dataset files")
    run_p.add_argument("--output-dir", type=Path, required=True, help="Directory for Zstd Parquet and audit report")
    run_p.add_argument("--dataset-name", type=str, required=True, help="Human-readable dataset name")
    run_p.add_argument("--job-id", type=str, default=None, help="Optional explicit job ID")
    run_p.add_argument("--recipe", type=Path, default=None, help="Optional JSON CleaningRecipe path")

    pack_p = sub.add_parser("pack-parquet", help="Pack raw CSV/TSV to Zstd Parquet (all_varchar=true) for fast uploads")
    pack_p.add_argument("--input", type=Path, required=True, help="Raw CSV/TSV file or directory")
    pack_p.add_argument("--output", type=Path, required=True, help="Output .parquet file or directory")
    pack_p.add_argument("--row-group-bytes", type=str, default="128MB", help="Target Parquet row group bytes")

    args = parser.parse_args(argv)
    if args.command == "run-local":
        return run_local(
            input_dir=args.input_dir,
            output_dir=args.output_dir,
            dataset_name=args.dataset_name,
            job_id=args.job_id,
            recipe_path=args.recipe,
        )
    if args.command == "pack-parquet":
        return pack_parquet_all_varchar(
            input_path=args.input,
            output_path=args.output,
            row_group_bytes=args.row_group_bytes,
        )
    return 1


if __name__ == "__main__":
    sys.exit(main())
