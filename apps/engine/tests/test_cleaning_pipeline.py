"""Permanent generalized regression tests for QAnalysis data-cleaning invariants (Datasets 01-12)."""

from __future__ import annotations

from pathlib import Path

import duckdb
import openpyxl
import pytest

from qengine.config import EngineSettings
from qengine.executor import run_execute_job
from qengine.models import InputManifestFile
from qengine.planner_client import build_deterministic_recipe
from qengine.profiler import run_pass1_profile, safe_bigint_expr, safe_double_expr
from qengine.storage import DuckDBSession, LocalStorageBackend


def _run_pipeline(tmp_path: Path, filename: str, file_format: str, write_fn) -> tuple[Path, Path, object, object]:
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    spill_dir = tmp_path / "spill"
    in_dir.mkdir(parents=True, exist_ok=True)
    src = in_dir / filename
    write_fn(src)

    settings = EngineSettings(
        storage_mode="local",
        local_storage_dir=str(in_dir),
        duckdb_temp_dir=str(spill_dir),
        duckdb_memory_limit="512MB",
        duckdb_threads=2,
        pii_hash_salt_secret="regression_salt_0123456789abcdef",
    )
    storage = LocalStorageBackend(in_dir)
    files = [
        InputManifestFile(
            file_id="f1",
            relative_path=filename,
            file_format=file_format,  # type: ignore[arg-type]
            size_bytes=src.stat().st_size,
            object_key=filename,
        )
    ]
    with DuckDBSession(settings, storage, job_id="reg_prof") as sess:
        fp = run_pass1_profile(
            sess.conn,
            storage,
            job_id="job_reg",
            files=files,
            temp_dir=sess.temp_dir,
        )
    recipe = build_deterministic_recipe(fp)
    res = run_execute_job(
        settings,
        storage,
        job_id="job_reg",
        dataset_name="regression_dataset",
        files=files,
        recipe=recipe,
        fingerprint=fp,
        planner_source="deterministic_fallback",
        local_output_dir=out_dir,
    )
    assert res.output_paths and res.csv_path is not None and res.report_path is not None
    return res.output_paths[0], res.csv_path, fp, res.audit


def test_safe_casts_never_round_decimals_or_parse_inf() -> None:
    con = duckdb.connect(":memory:")
    try:
        bigint_sql = safe_bigint_expr("v")
        double_sql = safe_double_expr("v")
        rows = con.execute(
            f"""
            SELECT v, ({bigint_sql}) AS bi, ({double_sql}) AS dbl
            FROM (VALUES ('1.5'), ('4.5'), ('7.5'), ('12'), ('12.0'), ('Inf'), ('infinity'), ('NaN'), ('-inf')) t(v)
            """
        ).fetchall()
        by_v = {r[0]: (r[1], r[2]) for r in rows}
        assert by_v["1.5"] == (None, 1.5)
        assert by_v["4.5"] == (None, 4.5)
        assert by_v["7.5"] == (None, 7.5)
        assert by_v["12"] == (12, 12.0)
        assert by_v["12.0"] == (12, 12.0)
        assert by_v["Inf"] == (None, None)
        assert by_v["infinity"] == (None, None)
        assert by_v["NaN"] == (None, None)
        assert by_v["-inf"] == (None, None)
    finally:
        con.close()


def test_decimal_preservation_no_iqr_clip_and_chained_fd_algebraic_recovery(tmp_path: Path) -> None:
    def writer(p: Path) -> None:
        lines = ["Txn ID,Item,Qty,Unit Price,Total Amount,Channel,Order Date"]
        menu = [("Alpha", 1.5), ("Beta", 2.0), ("Gamma", 3.0), ("Delta", 3.0), ("Epsilon", 5.0)]
        for i in range(1, 101):
            name, price = menu[i % len(menu)]
            qty = ((i // 5 + i * 2) % 5) + 1
            if i == 13:
                name, price = menu[0]  # Alpha, 1.5 — qty varies independently across menu
            elif i == 14:
                name, price, qty = "Alpha", 1.5, 5
            tot = round(qty * price, 2)
            chan = ["Web", "Store"][i % 2]
            dt = f"2024-01-{(i % 28) + 1:02d}"
            # Inject missingness across every recoverable pattern
            if i == 10:
                lines.append(f"T-{i:03d},{name},{qty},{price},,{chan},{dt}")  # missing total -> qty * price
            elif i == 11:
                lines.append(f"T-{i:03d},{name},,{price},{tot},{chan},{dt}")  # missing qty -> total / price
            elif i == 12:
                lines.append(f"T-{i:03d},{name},{qty},ERROR,{tot},{chan},{dt}")  # missing price -> item or total/qty
            elif i == 13:
                lines.append(f"T-{i:03d},UNKNOWN,{qty},1.5,{round(qty * 1.5, 2)},{chan},{dt}")  # unique reverse FD 1.5 -> Alpha
            elif i == 14:
                lines.append(f"T-{i:03d},Alpha,,ERROR,7.5,{chan},{dt}")  # 2-step chain: Alpha -> 1.5 -> qty=5
            elif i % 3 == 0:
                lines.append(f"T-{i:03d},{name},{qty},{price},{tot},UNKNOWN,{dt}")  # >30% missing categorical -> NULL (no skew)
            elif i == 25:
                lines.append(f"T-{i:03d},Epsilon,5,5.0,25.0,{chan},ERROR")  # legitimate max 25.0 + missing date
            else:
                lines.append(f"T-{i:03d},{name},{qty},{price},{tot},{chan},{dt}")
        # Add >10% rows at exact integer values so unit_price is ~80% int, 20% 1.5 decimals
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")

    pq_path, _, fp, audit = _run_pipeline(tmp_path, "sales.csv", "csv", writer)
    assert fp.algebraic_invariants, "Expected multiply invariant discovered"
    assert fp.functional_dependencies, "Expected item->unit_price FD discovered"
    assert all(g.passed for g in audit.quality_gates)

    con = duckdb.connect(":memory:")
    try:
        pq = pq_path.as_posix().replace("'", "''")
        types = {r[0]: str(r[1]).upper() for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{pq}')").fetchall()}
        assert "INT" in types["qty"] and "DOUBLE" not in types["qty"]
        assert "DOUBLE" in types["unit_price"]
        assert "DOUBLE" in types["total_amount"]
        assert "DATE" in types["order_date"]

        by_id = {
            r[0]: r[1:]
            for r in con.execute(
                f"SELECT txn_id, item, qty, unit_price, total_amount, channel, order_date FROM read_parquet('{pq}')"
            ).fetchall()
        }
        assert by_id["T-010"][3] == pytest.approx(by_id["T-010"][1] * by_id["T-010"][2])
        assert by_id["T-011"][1] is not None
        assert by_id["T-012"][2] == pytest.approx(by_id["T-012"][3] / by_id["T-012"][1])
        assert by_id["T-013"][0] == "Alpha"
        assert by_id["T-014"][1] == 5 and by_id["T-014"][2] == pytest.approx(1.5)
        assert by_id["T-025"][3] == pytest.approx(25.0)
        assert by_id["T-025"][5] is None  # missing date preserved NULL and documented

        # Verify zero disguised 'UNKNOWN' left in channel (preserved NULL instead of mode-skewing)
        bad_chan = con.execute(
            f"SELECT COUNT(*) FROM read_parquet('{pq}') WHERE lower(channel) = 'unknown'"
        ).fetchone()[0]
        assert bad_chan == 0
        # Verify unresolved_null_documentation recorded missing order_date
        doc_gate = next(g for g in audit.quality_gates if g.gate_name == "unresolved_null_documentation")
        assert "order_date=1" in doc_gate.after_value
    finally:
        con.close()


def test_integer_column_with_80_percent_ints_and_inf_garbage_stays_bigint(tmp_path: Path) -> None:
    def writer(p: Path) -> None:
        lines = ["ID,Runtime"]
        for i in range(1, 26):
            if i == 5:
                lines.append(f"M{i:02d},Inf")
            elif i in (10, 15, 20):
                lines.append(f"M{i:02d},")
            else:
                lines.append(f"M{i:02d},{90 + (i % 5) * 10}")
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")

    pq_path, _, _, audit = _run_pipeline(tmp_path, "runtimes.csv", "csv", writer)
    assert all(g.passed for g in audit.quality_gates)
    con = duckdb.connect(":memory:")
    try:
        pq = pq_path.as_posix().replace("'", "''")
        types = {r[0]: str(r[1]).upper() for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{pq}')").fetchall()}
        assert "INT" in types["runtime"] and "DOUBLE" not in types["runtime"]
    finally:
        con.close()


def test_cp1252_semicolon_addition_invariant_and_quoted_multiline(tmp_path: Path) -> None:
    def writer_cp(p: Path) -> None:
        lines = ["Ref;Name;Sub;Tax;Grand"]
        for i in range(1, 41):
            sub = round(10.0 + i * 2.5, 2)
            tax = round(sub * 0.1, 2)
            grand = round(sub + tax, 2)
            if i == 7:
                lines.append(f"R{i:03d};Café {i};{sub:.2f};{tax:.2f};")
            elif i == 14:
                lines.append(f"R{i:03d};Zoë {i};;{tax:.2f};{grand:.2f}")
            else:
                lines.append(f"R{i:03d};André {i};{sub:.2f};{tax:.2f};{grand:.2f}")
        p.write_bytes(("\n".join(lines) + "\n").encode("cp1252"))

    pq_path, _, fp, audit = _run_pipeline(tmp_path / "cp", "latin.csv", "csv", writer_cp)
    assert any(inv.op == "add" for inv in fp.algebraic_invariants)
    assert all(g.passed for g in audit.quality_gates)
    con = duckdb.connect(":memory:")
    try:
        pq = pq_path.as_posix().replace("'", "''")
        bad_math = con.execute(
            f"SELECT COUNT(*) FROM read_parquet('{pq}') WHERE abs((sub + tax) - grand) > 1e-3"
        ).fetchone()[0]
        assert bad_math == 0
    finally:
        con.close()

    def writer_nl(p: Path) -> None:
        p.write_text(
            'Job,Note,Salary\n"Engineer","Line 1\nLine 2",100000\n"Analyst","Single line",90000\n',
            encoding="utf-8",
        )

    pq2, _, _, audit2 = _run_pipeline(tmp_path / "nl", "multiline.csv", "csv", writer_nl)
    assert all(g.passed for g in audit2.quality_gates)
    con2 = duckdb.connect(":memory:")
    try:
        cnt = con2.execute(f"SELECT COUNT(*) FROM read_parquet('{pq2.as_posix().replace(chr(39), chr(39)*2)}')").fetchone()[0]
        assert cnt == 2
    finally:
        con2.close()


def test_multiheader_xlsx_native_ingestion_and_varchar_type_cast(tmp_path: Path) -> None:
    def writer_xlsx(p: Path) -> None:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["Quarterly Confidential Export", None, None, None])
        ws.append([None, None, None, None])
        ws.append(["ID", "Item", "Price", "Qty"])
        ws.append(["O1", "  Widget A ", "$12.50", "2"])
        ws.append(["O1", "Widget A", "$12.50", "2"])
        ws.append(["O2", "widget a", "$12.50", "?"])
        ws.append(["O3", "Widget B", "$99.99", "4"])
        wb.save(p)

    pq_path, _, _, audit = _run_pipeline(tmp_path, "multi.xlsx", "xlsx", writer_xlsx)
    assert all(g.passed for g in audit.quality_gates)
    con = duckdb.connect(":memory:")
    try:
        pq = pq_path.as_posix().replace("'", "''")
        types = {r[0]: str(r[1]).upper() for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{pq}')").fetchall()}
        assert "DOUBLE" in types["price"]
        assert "INT" in types["qty"]
        cnt = con.execute(f"SELECT COUNT(*) FROM read_parquet('{pq}')").fetchone()[0]
        assert cnt == 3
    finally:
        con.close()


def test_hard_domain_invalids_nullified_while_valid_extremes_kept(tmp_path: Path) -> None:
    def writer(p: Path) -> None:
        lines = ["Rec,Age,Annual Income,Segment"]
        for i in range(1, 51):
            age = -12 if i == 3 else (185 if i == 7 else 25 + (i % 35))
            inc = 1250000.0 if i == 11 else round(60000 + (i * 500.25), 2)
            seg = ["Retail", "SMB", "Enterprise"][i % 3]
            lines.append(f"R{i:03d},{age},{inc},{seg}")
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")

    pq_path, _, _, audit = _run_pipeline(tmp_path, "finance.csv", "csv", writer)
    assert all(g.passed for g in audit.quality_gates)
    con = duckdb.connect(":memory:")
    try:
        pq = pq_path.as_posix().replace("'", "''")
        bad_age = con.execute(f"SELECT COUNT(*) FROM read_parquet('{pq}') WHERE age < 0 OR age > 120").fetchone()[0]
        assert bad_age == 0
        kept_max = con.execute(f"SELECT COUNT(*) FROM read_parquet('{pq}') WHERE annual_income = 1250000.0").fetchone()[0]
        assert kept_max == 1
        assert any(r.op == "flag_outliers_iqr" and r.applied for r in audit.applied_rules)
    finally:
        con.close()
