"""Dataset-agnostic differential auditor comparing raw input vs QAnalysis cleaned output.

Never dumps raw dataset rows into stdout; emits aggregate metrics and PASS/FAIL gates only.
Exits non-zero when any required quality gate fails.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import re
import statistics
import sys
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Any

import duckdb

REPO_ROOT = Path(__file__).resolve().parent.parent
ENGINE_SRC = REPO_ROOT / "apps" / "engine" / "src"
if str(ENGINE_SRC) not in sys.path:
    sys.path.insert(0, str(ENGINE_SRC))

from qengine.models import LOWER_DISGUISED_NULL_TOKENS  # noqa: E402
from qengine.pii import is_sensitive_identifier_column  # noqa: E402
from qengine.profiler import (  # noqa: E402
    DATE_PATTERNS,
    TIMESTAMP_PATTERNS,
    detect_domain_constraint,
    sanitize_header_to_snake,
)

ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SNAKE_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
NUMERIC_CLEAN_RE = re.compile(
    r"^\(?-?[\$€£₹]?\s*-?[0-9][0-9,]*(\.[0-9]+)?([eE][+-]?[0-9]+)?\s*%?\)?$"
)
INT_LIKE_RE = re.compile(r"^\(?-?[0-9][0-9,]*(\.0+)?\)?$")
CURRENCY_OR_PCT_RE = re.compile(r"[\$€£₹%]")
DISGUISED_SET = set(LOWER_DISGUISED_NULL_TOKENS) | {
    "error", "unknown", "n/a", "na", "null", "none", "nan", "?", "-", "--", "#n/a"
}
DATE_FMTS = DATE_PATTERNS + TIMESTAMP_PATTERNS


def _parse_raw_numeric(val: str) -> float | None:
    s = val.replace("\ufeff", "").replace("\u00a0", " ").strip()
    if not s or s.lower() in DISGUISED_SET:
        return None
    if not NUMERIC_CLEAN_RE.fullmatch(s):
        return None
    neg = s.startswith("(") and s.endswith(")")
    inner = s[1:-1] if neg else s
    inner = re.sub(r"[\$€£₹,%\s]", "", inner)
    try:
        x = float(inner)
        if neg and x > 0:
            x = -x
        return x if math.isfinite(x) else None
    except ValueError:
        return None


def _is_raw_int_like(val: str) -> bool:
    s = val.replace("\ufeff", "").replace("\u00a0", " ").strip()
    return bool(s and INT_LIKE_RE.fullmatch(s))


def _parse_any_date(val: str) -> str | None:
    s = val.replace("\ufeff", "").replace("\u00a0", " ").strip()
    if not s or s.lower() in DISGUISED_SET:
        return None
    for fmt in DATE_FMTS:
        try:
            dt = datetime.strptime(s, fmt)
            return dt.strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def _is_valid_iso(val: str) -> bool:
    if not ISO_DATE_RE.fullmatch(val):
        return False
    try:
        y, m, d = map(int, val.split("-"))
        date(y, m, d)
        return True
    except ValueError:
        return False


def _detect_header_index(rows: list[list[str]]) -> int:
    """Dynamically pick the true table header row, skipping title banners & blank spacer rows."""
    if not rows:
        return 0
    non_empty_counts = [sum(1 for c in r if c.strip() != "") for r in rows[:30]]
    if not non_empty_counts:
        return 0
    max_non_empty = max(non_empty_counts)
    for idx, cnt in enumerate(non_empty_counts):
        if cnt >= max(2, int(max_non_empty * 0.6)):
            return idx
    return 0


def _read_raw_table(path: Path) -> tuple[list[str], list[list[str]], str]:
    ext = path.suffix.lower()
    if ext in (".xlsx", ".xls"):
        import openpyxl

        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        ws = wb.active
        all_rows: list[list[str]] = []
        for row in ws.iter_rows(values_only=True):
            vals = ["" if v is None else str(v) for v in row]
            all_rows.append(vals)
        wb.close()
        hidx = _detect_header_index(all_rows)
        header = [c.replace("\ufeff", "").strip() or f"col_{i + 1}" for i, c in enumerate(all_rows[hidx])]
        width = len(header)
        data = []
        for r in all_rows[hidx + 1:]:
            if all(c.strip() == "" for c in r):
                continue
            padded = (r + [""] * width)[:width]
            data.append(padded)
        return header, data, "xlsx"

    raw_bytes = path.read_bytes()
    encoding = "utf-8-sig"
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        encoding = "cp1252"
        text = raw_bytes.decode("cp1252", errors="replace")

    sample = "\n".join(text.splitlines()[:25])
    delim = ","
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        delim = dialect.delimiter
    except csv.Error:
        counts = {d: sample.count(d) for d in (",", ";", "\t", "|")}
        delim = max(counts, key=counts.get)  # type: ignore[arg-type]

    all_rows = list(csv.reader(io.StringIO(text), delimiter=delim))
    if not all_rows:
        return [], [], f"{encoding}:{repr(delim)}"
    hidx = _detect_header_index(all_rows)
    header = [c.replace("\ufeff", "").strip() or f"col_{i + 1}" for i, c in enumerate(all_rows[hidx])]
    width = len(header)
    data = []
    for r in all_rows[hidx + 1:]:
        if not r or all(c.strip() == "" for c in r):
            continue
        if len(r) < width:
            r = r + [""] * (width - len(r))
        elif len(r) > width:
            r = r[:width]
        data.append(r)
    return header, data, f"{encoding}:{delim!r}"


def _read_cleaned_csv(path: Path) -> tuple[list[str], list[list[str]], dict[str, Any]]:
    raw_bytes = path.read_bytes()
    bad_utf8 = False
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        bad_utf8 = True
        text = raw_bytes.decode("utf-8", errors="replace")
    rows = list(csv.reader(io.StringIO(text)))
    header = rows[0] if rows else []
    data = rows[1:] if len(rows) > 1 else []
    wrong_len = sum(1 for r in data if len(r) != len(header))
    meta = {
        "badUtf8": bad_utf8,
        "hasBom": raw_bytes.startswith(b"\xef\xbb\xbf"),
        "wrongLenRows": wrong_len,
        "blankRows": sum(1 for r in data if all(c.strip() == "" for c in r)),
    }
    return header, data, meta


def _map_raw_headers_to_clean(raw_header: list[str], clean_header: list[str]) -> dict[str, str]:
    used: set[str] = set()
    mapping: dict[str, str] = {}
    clean_set = set(clean_header)
    for idx, rh in enumerate(raw_header):
        sn = sanitize_header_to_snake(rh, idx, used)
        if sn in clean_set:
            mapping[rh] = sn
        elif rh in clean_set:
            mapping[rh] = rh
    return mapping


def _is_domain_impossible(col_name: str, val_num: float | None, val_date_iso: str | None) -> bool:
    eff = "DATE" if val_date_iso is not None else "DOUBLE"
    constraint = detect_domain_constraint(col_name, eff)
    if constraint == "non_negative" and val_num is not None:
        return val_num < 0
    if constraint == "age_0_120" and val_num is not None:
        return val_num < 0 or val_num > 120
    if constraint == "percent_0_100" and val_num is not None:
        return val_num < 0 or val_num > 100
    if constraint == "not_future_date" and val_date_iso is not None:
        try:
            return date.fromisoformat(val_date_iso) > date.today()
        except ValueError:
            return False
    return False


def _discover_math_invariants_raw(
    raw_rows: list[list[str]],
    col_indices: dict[str, int],
    num_cols: list[str],
    parsed_nums: dict[str, list[float | None]],
) -> list[dict[str, Any]]:
    del col_indices
    invariants: list[dict[str, Any]] = []
    n = len(raw_rows)
    if n < 10 or len(num_cols) < 3:
        return invariants

    # Bound to first 12 numeric columns
    cols = num_cols[:12]
    for c_idx, col_c in enumerate(cols):
        vc = parsed_nums[col_c]
        for i, col_a in enumerate(cols):
            if i == c_idx:
                continue
            va = parsed_nums[col_a]
            for j in range(i + 1, len(cols)):
                if j == c_idx:
                    continue
                col_b = cols[j]
                vb = parsed_nums[col_b]
                for op in ("multiply", "add"):
                    complete = 0
                    matches = 0
                    trivial_one = 0
                    for r in range(n):
                        a, b, c = va[r], vb[r], vc[r]
                        if a is None or b is None or c is None:
                            continue
                        if op == "multiply" and (abs(a - 1.0) <= 1e-6 or abs(b - 1.0) <= 1e-6):
                            trivial_one += 1
                        if op == "add" and (abs(a) <= 1e-6 or abs(b) <= 1e-6):
                            trivial_one += 1
                        complete += 1
                        pred = (a * b) if op == "multiply" else (a + b)
                        tol = max(1e-4, abs(pred) * 1e-4)
                        if abs(pred - c) <= tol:
                            matches += 1
                    if complete < 10:
                        continue
                    if trivial_one / complete > 0.90:
                        continue
                    rate = matches / complete
                    if rate >= 0.98:
                        invariants.append(
                            {
                                "op": op,
                                "col_a": col_a,
                                "col_b": col_b,
                                "col_c": col_c,
                                "raw_complete": complete,
                                "raw_match_rate": rate,
                            }
                        )
    return invariants


def _discover_fds_raw(
    raw_rows: list[list[str]],
    header: list[str],
    h_idx: dict[str, int],
    num_cols: set[str],
    parsed_nums: dict[str, list[float | None]],
) -> list[dict[str, Any]]:
    """Discover 100%-pure non-trivial N:1 / 1:1 functional dependencies X -> Y."""
    n = len(raw_rows)
    if n < 20:
        return []
    fds: list[dict[str, Any]] = []
    # Candidate determinants: categorical/low-to-medium cardinality string columns
    det_candidates = []
    for col in header:
        if col in num_cols:
            continue
        vals = [
            raw_rows[r][h_idx[col]].replace("\ufeff", "").strip().lower()
            for r in range(n)
        ]
        valid = [v for v in vals if v and v not in DISGUISED_SET]
        distinct = len(set(valid))
        if 2 <= distinct <= 500 and len(valid) >= 20 and (len(valid) / distinct) >= 2.0:
            det_candidates.append((col, vals, distinct))

    for det_col, det_vals, _ in det_candidates[:12]:
        for dep_col in header:
            if dep_col == det_col:
                continue
            mapping: dict[str, set[str]] = defaultdict(set)
            rev_mapping: dict[str, set[str]] = defaultdict(set)
            complete = 0
            dep_is_num = dep_col in num_cols
            dep_nums = parsed_nums.get(dep_col)
            for r in range(n):
                x = det_vals[r]
                if not x or x in DISGUISED_SET:
                    continue
                if dep_is_num and dep_nums is not None:
                    yv = dep_nums[r]
                    if yv is None:
                        continue
                    y = f"{yv:.6g}"
                else:
                    raw_y = raw_rows[r][h_idx[dep_col]].replace("\ufeff", "").strip().lower()
                    if not raw_y or raw_y in DISGUISED_SET:
                        continue
                    y = raw_y
                complete += 1
                mapping[x].add(y)
                rev_mapping[y].add(x)

            if complete < 20 or len(mapping) < 2 or len(rev_mapping) < 2:
                continue
            if all(len(vs) == 1 for vs in mapping.values()):
                fwd_map = {k: next(iter(vs)) for k, vs in mapping.items()}
                rev_unique = {k: next(iter(vs)) for k, vs in rev_mapping.items() if len(vs) == 1}
                # Skip trivial constant dependent
                if len(set(fwd_map.values())) < 2:
                    continue
                # Skip if average rows per determinant < 2
                if complete / len(fwd_map) < 2.0:
                    continue
                fds.append(
                    {
                        "determinant": det_col,
                        "dependent": dep_col,
                        "dep_is_num": dep_is_num,
                        "complete_rows": complete,
                        "fwd_map": fwd_map,
                        "rev_unique_map": rev_unique,
                    }
                )
    return fds


def _find_key_column(raw_h: list[str], raw_d: list[list[str]], clean_h: list[str], clean_d: list[list[str]], col_map: dict[str, str]) -> tuple[str | None, str | None]:
    rh_idx = {h: i for i, h in enumerate(raw_h)}
    ch_idx = {h: i for i, h in enumerate(clean_h)}
    best: tuple[float, str, str] | None = None
    for rh, ch in col_map.items():
        rvals = [r[rh_idx[rh]].strip() for r in raw_d if r[rh_idx[rh]].strip() and r[rh_idx[rh]].strip().lower() not in DISGUISED_SET]
        cvals = [r[ch_idx[ch]].strip() for r in clean_d if r[ch_idx[ch]].strip() and r[ch_idx[ch]].strip().lower() not in DISGUISED_SET]
        if not rvals or not cvals:
            continue
        r_uniq = len(set(rvals)) / len(rvals)
        c_uniq = len(set(cvals)) / len(cvals)
        tokens = set(ch.split("_"))
        id_bonus = 0.2 if (tokens & {"id", "uuid", "guid", "sku", "code"}) else 0.0
        if c_uniq >= 0.99 and r_uniq >= 0.90:
            score = c_uniq + id_bonus + (0.05 if r_uniq >= 0.99 else 0.0)
            if best is None or score > best[0]:
                best = (score, rh, ch)
    if best:
        return best[1], best[2]
    return None, None


def audit_dataset(raw_path: Path, out_dir: Path) -> dict[str, Any]:
    csv_path = out_dir / "cleaned.csv"
    audit_path = out_dir / "audit-report.json"
    pq_files = sorted(out_dir.glob("*.parquet"))

    checks: list[dict[str, Any]] = []
    def record(name: str, passed: bool, detail: str, value: Any = None) -> None:
        checks.append({"check": name, "status": "PASS" if passed else "FAIL", "detail": detail, "value": value})

    if not csv_path.is_file():
        return {"dataset": raw_path.name, "status": "FAIL", "checks": [{"check": "cleaned_csv_exists", "status": "FAIL", "detail": "Missing cleaned.csv"}]}

    raw_h, raw_d, raw_fmt = _read_raw_table(raw_path)
    clean_h, clean_d, clean_meta = _read_cleaned_csv(csv_path)
    audit_obj = json.loads(audit_path.read_text(encoding="utf-8")) if audit_path.is_file() else {}
    record("audit_report_emitted", audit_path.is_file() and bool(audit_obj), f"audit-report.json present={audit_path.is_file()}")
    record("parquet_emitted", len(pq_files) >= 1, f"{len(pq_files)} parquet file(s)")

    # Structural checks
    bad_headers = [h for h in clean_h if not SNAKE_RE.fullmatch(h)]
    record("headers_snake_case", not bad_headers, f"bad_headers={bad_headers}")
    record("valid_utf8_no_bom", not clean_meta["badUtf8"] and not clean_meta["hasBom"], str(clean_meta))
    record("zero_blank_or_malformed_rows", clean_meta["blankRows"] == 0 and clean_meta["wrongLenRows"] == 0, f"blank={clean_meta['blankRows']}, wrong_len={clean_meta['wrongLenRows']}")

    # Blank columns check
    blank_cols = []
    for ci, ch in enumerate(clean_h):
        if clean_d and all(r[ci].strip() == "" for r in clean_d):
            blank_cols.append(ch)
    record("zero_blank_columns", not blank_cols, f"blank_cols={blank_cols}")

    # Disguised nulls & whitespace check across cleaned.csv
    disguised_left = 0
    whitespace_left = 0
    disguised_detail: dict[str, int] = {}
    for ci, ch in enumerate(clean_h):
        for r in clean_d:
            v = r[ci]
            if v != v.strip() or ("  " in v.strip()):
                whitespace_left += 1
            if v.strip().lower() in DISGUISED_SET:
                disguised_left += 1
                disguised_detail[ch] = disguised_detail.get(ch, 0) + 1
    record("zero_disguised_nulls", disguised_left == 0, f"left={disguised_left} {disguised_detail}", disguised_left)
    record("zero_whitespace_issues", whitespace_left == 0, f"issues={whitespace_left}", whitespace_left)

    # Column mapping raw -> cleaned
    col_map = _map_raw_headers_to_clean(raw_h, clean_h)
    rh_idx = {h: i for i, h in enumerate(raw_h)}
    ch_idx = {h: i for i, h in enumerate(clean_h)}

    # Masked PII columns (do NOT flag intentional PII masking as cell mutation)
    masked_cols = {
        str(r.get("column"))
        for r in (audit_obj.get("appliedRules") or [])
        if r.get("op") == "mask_pii" and r.get("applied") and r.get("column")
    }

    # Parse raw numeric / date / int columns
    raw_nums: dict[str, list[float | None]] = {}
    raw_num_cols: list[str] = []
    raw_int_cols: set[str] = set()
    raw_dec_cols: set[str] = set()
    raw_date_cols: set[str] = set()
    raw_dates: dict[str, list[str | None]] = {}
    for rh in raw_h:
        ri = rh_idx[rh]
        vals = [r[ri] for r in raw_d]
        non_null_non_disg = [
            v.replace("\ufeff", "").strip()
            for v in vals
            if v.replace("\ufeff", "").strip() and v.replace("\ufeff", "").strip().lower() not in DISGUISED_SET
        ]
        if not non_null_non_disg:
            continue
        parsed_n = [_parse_raw_numeric(v) for v in vals]
        num_ok = sum(1 for x in parsed_n if x is not None)
        if num_ok / len(non_null_non_disg) >= 0.80:
            raw_nums[rh] = parsed_n
            raw_num_cols.append(rh)
            non_zero_frac = sum(1 for x in parsed_n if x is not None and abs(x - round(x)) > 1e-6)
            has_currency = any(CURRENCY_OR_PCT_RE.search(v) for v in non_null_non_disg)
            if non_zero_frac == 0 and not has_currency:
                raw_int_cols.add(rh)
            else:
                raw_dec_cols.add(rh)
            continue
        parsed_d = [_parse_any_date(v) for v in vals]
        date_ok = sum(1 for x in parsed_d if x is not None)
        if date_ok / len(non_null_non_disg) >= 0.75:
            raw_date_cols.add(rh)
            raw_dates[rh] = parsed_d

    # Parquet schema check for whole-number fidelity
    pq_types: dict[str, str] = {}
    if pq_files:
        con = duckdb.connect(":memory:")
        try:
            pq_lit = pq_files[0].as_posix().replace("'", "''")
            for row in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{pq_lit}')").fetchall():
                pq_types[str(row[0])] = str(row[1]).upper()
        finally:
            con.close()

    # Type fidelity: integer stays integer/nullable-int; decimals keep decimals; dates YYYY-MM-DD
    int_type_fails = []
    for rh in raw_int_cols:
        ch = col_map.get(rh)
        if not ch or ch in masked_cols or is_sensitive_identifier_column(ch):
            continue
        ci = ch_idx[ch]
        bad_frac = 0
        for r in clean_d:
            v = r[ci].strip()
            if not v:
                continue
            try:
                f = float(v)
                if not math.isfinite(f):
                    continue
                if abs(f - round(f)) > 1e-6:
                    bad_frac += 1
            except ValueError:
                pass
        if bad_frac > 0:
            int_type_fails.append(f"{ch}: {bad_frac} fractional cell(s)")
        elif ch in pq_types and not any(t in pq_types[ch] for t in ("INT",)):
            int_type_fails.append(f"{ch}: parquet type={pq_types[ch]}")
    record("integer_type_fidelity", not int_type_fails, f"fails={int_type_fails}")

    dec_type_fails = []
    for rh in raw_dec_cols:
        ch = col_map.get(rh)
        if not ch or ch in masked_cols:
            continue
        raw_frac_cnt = sum(1 for x in raw_nums[rh] if x is not None and abs(x - round(x)) > 1e-6)
        if ch in pq_types and "INT" in pq_types[ch] and "DOUBLE" not in pq_types[ch] and "FLOAT" not in pq_types[ch]:
            dec_type_fails.append(f"{ch}: cast to {pq_types[ch]} despite {raw_frac_cnt} raw decimals")
    record("decimal_type_fidelity", not dec_type_fails, f"fails={dec_type_fails}")

    date_fails = []
    missing_dates_doc = {}
    for rh in raw_date_cols:
        ch = col_map.get(rh)
        if not ch or ch in masked_cols:
            continue
        ci = ch_idx[ch]
        bad_fmt = 0
        blanks = 0
        for r in clean_d:
            v = r[ci].strip()
            if not v:
                blanks += 1
            elif not _is_valid_iso(v):
                bad_fmt += 1
        if bad_fmt > 0:
            date_fails.append(f"{ch}: {bad_fmt} non-ISO date(s)")
        if blanks > 0:
            missing_dates_doc[ch] = blanks
    record("dates_iso_8601", not date_fails, f"fails={date_fails}; unresolved_blanks={missing_dates_doc}")

    # Zero valid-cell mutation check (key-aligned when key exists)
    raw_key, clean_key = _find_key_column(raw_h, raw_d, clean_h, clean_d, col_map)
    corrupted_cells = 0
    corruption_details: dict[str, int] = {}
    aligned_pairs: list[tuple[list[str], list[str]]] = []
    if raw_key and clean_key:
        r_by_k: dict[str, list[str]] = {}
        for r in raw_d:
            k = r[rh_idx[raw_key]].strip()
            if k and k.lower() not in DISGUISED_SET:
                r_by_k[k] = r
        for cr in clean_d:
            k = cr[ch_idx[clean_key]].strip()
            if k in r_by_k:
                aligned_pairs.append((r_by_k[k], cr))
        # Check if duplicate keys existed in raw -> allow latest/first selection differences
        raw_key_counts = Counter(r[rh_idx[raw_key]].strip() for r in raw_d if r[rh_idx[raw_key]].strip())
        dup_keys = {k for k, c in raw_key_counts.items() if c > 1}
        check_pairs = [(rr, cr) for rr, cr in aligned_pairs if cr[ch_idx[clean_key]].strip() not in dup_keys]
    else:
        check_pairs = []

    if check_pairs:
        for rh, ch in col_map.items():
            if ch in masked_cols or rh == raw_key:
                continue
            ri, ci = rh_idx[rh], ch_idx[ch]
            if rh in raw_nums:
                for rr, cr in check_pairs:
                    rv = _parse_raw_numeric(rr[ri])
                    if rv is None or _is_domain_impossible(ch, rv, None):
                        continue
                    cv_raw = cr[ci].strip()
                    cv = _parse_raw_numeric(cv_raw)
                    if cv is None or abs(cv - rv) > max(1e-4, abs(rv) * 1e-4):
                        corrupted_cells += 1
                        corruption_details[ch] = corruption_details.get(ch, 0) + 1
            elif rh in raw_date_cols:
                for rr, cr in check_pairs:
                    rv = _parse_any_date(rr[ri])
                    if rv is None or _is_domain_impossible(ch, None, rv):
                        continue
                    cv = cr[ci].strip()
                    if cv != rv:
                        corrupted_cells += 1
                        corruption_details[ch] = corruption_details.get(ch, 0) + 1
    elif len(raw_d) == len(clean_d) and raw_d:
        # Multiset fallback when no unique PK exists (DuckDB preserve_insertion_order=false may reorder rows).
        for rh, ch in col_map.items():
            if ch in masked_cols:
                continue
            ri, ci = rh_idx[rh], ch_idx[ch]
            if rh in raw_nums:
                r_cnt: Counter[float] = Counter()
                c_cnt: Counter[float] = Counter()
                for rr in raw_d:
                    rv = _parse_raw_numeric(rr[ri])
                    if rv is not None and not _is_domain_impossible(ch, rv, None):
                        r_cnt[round(rv, 4)] += 1
                for cr in clean_d:
                    cv = _parse_raw_numeric(cr[ci].strip())
                    if cv is not None:
                        c_cnt[round(cv, 4)] += 1
                missing = sum(max(0, cnt - c_cnt.get(val, 0)) for val, cnt in r_cnt.items())
                if missing > 0:
                    corrupted_cells += missing
                    corruption_details[ch] = missing
            elif rh in raw_date_cols:
                r_dc: Counter[str] = Counter()
                c_dc: Counter[str] = Counter()
                for rr in raw_d:
                    rv = _parse_any_date(rr[ri])
                    if rv is not None and not _is_domain_impossible(ch, None, rv):
                        r_dc[rv] += 1
                for cr in clean_d:
                    cv = cr[ci].strip()
                    if cv:
                        c_dc[cv] += 1
                missing = sum(max(0, cnt - c_dc.get(val, 0)) for val, cnt in r_dc.items())
                if missing > 0:
                    corrupted_cells += missing
                    corruption_details[ch] = missing

    record(
        "zero_valid_cell_corruption",
        corrupted_cells == 0,
        f"corrupted={corrupted_cells} {corruption_details} (key={clean_key})",
        corrupted_cells,
    )

    # Auto-discovered math invariants
    invariants = _discover_math_invariants_raw(raw_d, rh_idx, raw_num_cols, raw_nums)
    math_consistency_pct: float | None = None
    math_fails = []
    if invariants:
        rates = []
        for inv in invariants:
            ca = col_map.get(inv["col_a"])
            cb = col_map.get(inv["col_b"])
            cc = col_map.get(inv["col_c"])
            if not (ca and cb and cc):
                continue
            checked = 0
            matched = 0
            for cr in clean_d:
                a = _parse_raw_numeric(cr[ch_idx[ca]])
                b = _parse_raw_numeric(cr[ch_idx[cb]])
                c = _parse_raw_numeric(cr[ch_idx[cc]])
                if a is None or b is None or c is None:
                    continue
                checked += 1
                pred = (a * b) if inv["op"] == "multiply" else (a + b)
                tol = max(1e-4, abs(pred) * 1e-4)
                if abs(pred - c) <= tol:
                    matched += 1
            rate = (matched / checked * 100.0) if checked else 0.0
            rates.append(rate)
            # Check valid-row preservation + missing-operand recovery when key-aligned
            rec_ok = 0
            rec_total = 0
            valid_broken = 0
            if check_pairs:
                ia, ib, ic = rh_idx[inv["col_a"]], rh_idx[inv["col_b"]], rh_idx[inv["col_c"]]
                for rr, cr in check_pairs:
                    ra, rb, rc = _parse_raw_numeric(rr[ia]), _parse_raw_numeric(rr[ib]), _parse_raw_numeric(rr[ic])
                    ca_v, cb_v, cc_v = _parse_raw_numeric(cr[ch_idx[ca]]), _parse_raw_numeric(cr[ch_idx[cb]]), _parse_raw_numeric(cr[ch_idx[cc]])
                    if ra is not None and rb is not None and rc is not None:
                        raw_pred = (ra * rb) if inv["op"] == "multiply" else (ra + rb)
                        if abs(raw_pred - rc) <= max(1e-4, abs(raw_pred) * 1e-4):
                            if ca_v is None or cb_v is None or cc_v is None:
                                valid_broken += 1
                            else:
                                c_pred = (ca_v * cb_v) if inv["op"] == "multiply" else (ca_v + cb_v)
                                if abs(c_pred - cc_v) > max(1e-4, abs(c_pred) * 1e-4):
                                    valid_broken += 1
                    elif sum(x is not None for x in (ra, rb, rc)) == 2:
                        # Single missing operand is deterministically recoverable unless div-by-zero
                        if inv["op"] == "multiply":
                            if ra is None and abs(rb) <= 1e-9:  # type: ignore[arg-type]
                                continue
                            if rb is None and abs(ra) <= 1e-9:  # type: ignore[arg-type]
                                continue
                        rec_total += 1
                        if ca_v is not None and cb_v is not None and cc_v is not None:
                            c_pred = (ca_v * cb_v) if inv["op"] == "multiply" else (ca_v + cb_v)
                            if abs(c_pred - cc_v) <= max(1e-4, abs(c_pred) * 1e-4):
                                rec_ok += 1
            rec_pct = (rec_ok / rec_total * 100.0) if rec_total else 100.0
            if valid_broken > 0 or (rec_total > 0 and rec_pct < 95.0):
                math_fails.append(
                    f"{ca} {inv['op']} {cb} == {cc}: valid_broken={valid_broken}, rec={rec_ok}/{rec_total} ({rec_pct:.1f}%)"
                )
        if rates:
            math_consistency_pct = round(min(rates), 2)
    record(
        "algebraic_invariants",
        not math_fails,
        f"invariants={len(invariants)}, min_consistency={math_consistency_pct}%, fails={math_fails}",
        math_consistency_pct,
    )

    # Auto-discovered functional dependencies (100% pure raw X -> Y)
    fds = _discover_fds_raw(raw_d, raw_h, rh_idx, set(raw_num_cols), raw_nums)
    fd_recovery_pct: float | None = None
    fd_fails = []
    if fds:
        rec_rates = []
        for fd in fds:
            cdet = col_map.get(fd["determinant"])
            cdep = col_map.get(fd["dependent"])
            if not (cdet and cdep) or cdet in masked_cols or cdep in masked_cols:
                continue
            fwd_map: dict[str, str] = fd["fwd_map"]
            rev_unique: dict[str, str] = fd["rev_unique_map"]
            conflicts = 0
            for cr in clean_d:
                xv = cr[ch_idx[cdet]].strip().lower()
                if xv not in fwd_map:
                    continue
                if fd["dep_is_num"]:
                    yv_num = _parse_raw_numeric(cr[ch_idx[cdep]])
                    if yv_num is None:
                        continue
                    yv = f"{yv_num:.6g}"
                else:
                    yv = cr[ch_idx[cdep]].strip().lower()
                    if not yv or yv == "unknown":
                        continue
                if yv != fwd_map[xv]:
                    conflicts += 1
            rec_ok = 0
            rec_total = 0
            if check_pairs:
                idet, idep = rh_idx[fd["determinant"]], rh_idx[fd["dependent"]]
                for rr, cr in check_pairs:
                    rx = rr[idet].replace("\ufeff", "").strip().lower()
                    ry_raw = rr[idep].replace("\ufeff", "").strip().lower()
                    rx_miss = (not rx or rx in DISGUISED_SET)
                    ry_miss = (not ry_raw or ry_raw in DISGUISED_SET)
                    if not rx_miss and ry_miss and rx in fwd_map:
                        rec_total += 1
                        if fd["dep_is_num"]:
                            cy = _parse_raw_numeric(cr[ch_idx[cdep]])
                            if cy is not None and f"{cy:.6g}" == fwd_map[rx]:
                                rec_ok += 1
                        else:
                            if cr[ch_idx[cdep]].strip().lower() == fwd_map[rx]:
                                rec_ok += 1
                    elif rx_miss and not ry_miss:
                        ry_key = f"{_parse_raw_numeric(ry_raw):.6g}" if (fd["dep_is_num"] and _parse_raw_numeric(ry_raw) is not None) else ry_raw
                        if ry_key in rev_unique:
                            rec_total += 1
                            if cr[ch_idx[cdet]].strip().lower() == rev_unique[ry_key]:
                                rec_ok += 1
            rec_pct = (rec_ok / rec_total * 100.0) if rec_total else 100.0
            rec_rates.append(rec_pct)
            if conflicts > 0 or (rec_total > 0 and rec_pct < 95.0):
                fd_fails.append(f"{cdet}->{cdep}: conflicts={conflicts}, rec={rec_ok}/{rec_total} ({rec_pct:.1f}%)")
        if rec_rates:
            fd_recovery_pct = round(min(rec_rates), 2)
    record(
        "functional_dependencies",
        not fd_fails,
        f"fds={len(fds)}, min_recovery={fd_recovery_pct}%, fails={fd_fails}",
        fd_recovery_pct,
    )

    # Categorical class-share drift from imputation (compare against deduplicated raw rows,
    # excluding 'unknown' placeholder and skipping ID/key columns).
    dedup_raw_d: list[list[str]] = []
    seen_norm_rows: set[tuple[str, ...]] = set()
    for rr in raw_d:
        sig = tuple(
            re.sub(r"\s+", " ", c.replace("\ufeff", "").replace("\u00a0", " ").strip()).lower()
            for c in rr
        )
        if sig in seen_norm_rows:
            continue
        seen_norm_rows.add(sig)
        dedup_raw_d.append(rr)

    max_drift_pct = 0.0
    drift_fails = []
    for rh, ch in col_map.items():
        if rh in raw_nums or rh in raw_date_cols or ch in masked_cols or ch == clean_key or is_sensitive_identifier_column(ch):
            continue
        ri, ci = rh_idx[rh], ch_idx[ch]
        r_vals = [
            re.sub(r"\s+", " ", r[ri].replace("\ufeff", "").replace("\u00a0", " ").strip()).lower()
            for r in dedup_raw_d
        ]
        r_valid = [v for v in r_vals if v and v not in DISGUISED_SET]
        if not r_valid:
            continue
        r_distinct = len(set(r_valid))
        if r_distinct < 2 or r_distinct > 25:
            continue
        c_vals = [
            re.sub(r"\s+", " ", r[ci].strip()).lower()
            for r in clean_d
        ]
        # Exclude explicit 'unknown' placeholder from conditional known-class share comparison
        c_known = [v for v in c_vals if v and v != "unknown"]
        if not c_known:
            continue
        r_cnt = Counter(r_valid)
        c_cnt = Counter(c_known)
        keys = set(r_cnt) | set(c_cnt)
        # Skip columns that were key-collision clustered (multiple keys collapsed into canonical)
        r_keys_alnum = {re.sub(r"[^a-z0-9]+", "", k) for k in r_cnt}
        c_keys_alnum = {re.sub(r"[^a-z0-9]+", "", k) for k in c_cnt}
        if len(c_keys_alnum) < len(r_keys_alnum):
            r_alnum: Counter[str] = Counter()
            c_alnum: Counter[str] = Counter()
            for k, v in r_cnt.items():
                r_alnum[re.sub(r"[^a-z0-9]+", "", k)] += v
            for k, v in c_cnt.items():
                c_alnum[re.sub(r"[^a-z0-9]+", "", k)] += v
            keys = set(r_alnum) | set(c_alnum)
            drift = max(abs(c_alnum[k] / len(c_known) - r_alnum[k] / len(r_valid)) for k in keys) * 100.0
        else:
            drift = max(abs(c_cnt[k] / len(c_known) - r_cnt[k] / len(r_valid)) for k in keys) * 100.0
        max_drift_pct = max(max_drift_pct, drift)
        if drift >= 5.0:
            drift_fails.append(f"{ch}: max_drift={drift:.2f}%")
    max_drift_pct = round(max_drift_pct, 2)
    record("category_share_drift_lt_5pct", not drift_fails, f"max_drift={max_drift_pct}%, fails={drift_fails}", max_drift_pct)

    passed_all = all(c["status"] == "PASS" for c in checks)
    verdict = {
        "dataset": raw_path.name,
        "rawFormat": raw_fmt,
        "rawRows": len(raw_d),
        "cleanRows": len(clean_d),
        "status": "PASS" if passed_all else "FAIL",
        "corruptedValidCells": corrupted_cells,
        "mathConsistencyPct": math_consistency_pct,
        "lookupRecoveryPct": fd_recovery_pct,
        "maxCategoryDriftPct": max_drift_pct,
        "disguisedNullsLeft": disguised_left,
        "missingDatesDocumented": missing_dates_doc,
        "auditReportEmitted": audit_path.is_file() and bool(audit_obj),
        "checks": checks,
    }
    (out_dir / "audit_verdict.json").write_text(json.dumps(verdict, indent=2), encoding="utf-8")

    print(
        f"[{verdict['status']}] {raw_path.name} | rows {len(raw_d)}->{len(clean_d)} | "
        f"corrupt={corrupted_cells} | math={math_consistency_pct} | lookup={fd_recovery_pct} | "
        f"drift={max_drift_pct}% | disg_left={disguised_left} | audit={verdict['auditReportEmitted']}"
    )
    for c in checks:
        if c["status"] == "FAIL":
            print(f"   - FAIL {c['check']}: {c['detail']}")
    return verdict


def main() -> int:
    parser = argparse.ArgumentParser(description="Differential audit raw vs cleaned dataset.")
    parser.add_argument("target", help="Raw dataset path OR 'all'")
    parser.add_argument("--out-root", default="tests/outputs")
    args = parser.parse_args()

    out_root = Path(args.out_root)
    if args.target == "all":
        ds_dir = Path("tests/benchmark_datasets")
        files = sorted(
            p for p in ds_dir.iterdir()
            if p.is_file() and p.suffix.lower() in {".csv", ".tsv", ".parquet", ".xlsx", ".xls", ".json", ".jsonl"}
        )
    else:
        files = [Path(args.target)]

    any_fail = False
    for f in files:
        verdict = audit_dataset(f, out_root / f.stem)
        if verdict["status"] != "PASS":
            any_fail = True
    return 1 if any_fail else 0


if __name__ == "__main__":
    raise SystemExit(main())
