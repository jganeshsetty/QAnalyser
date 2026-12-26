"""Unified local/S3 storage backend and out-of-core DuckDB connection bootstrap."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from urllib.parse import urlparse

import duckdb

from qengine.config import EngineSettings
from qengine.models import SupportedFileFormat


class StorageSecurityError(ValueError):
    """Raised when an object key attempts path traversal or uses unsafe characters."""


def sanitize_object_key(raw_key: str) -> str:
    """Validate and normalize a logical storage key against traversal attacks."""
    if not raw_key or "\x00" in raw_key:
        raise StorageSecurityError("Empty or null-byte storage key")
    normalized = raw_key.replace("\\", "/").strip()
    if normalized.startswith("/"):
        raise StorageSecurityError(f"Absolute storage keys are forbidden: {raw_key!r}")
    parts = [p for p in normalized.split("/") if p]
    if not parts:
        raise StorageSecurityError(f"Empty storage key: {raw_key!r}")
    for part in parts:
        if part in (".", "..") or ":" in part:
            raise StorageSecurityError(f"Path traversal forbidden in key: {raw_key!r}")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in part):
            raise StorageSecurityError(f"Control characters forbidden in key: {raw_key!r}")
    return "/".join(parts)


def quote_sql_literal(value: str) -> str:
    """Escape a trusted internal string literal for DuckDB DDL/COPY/table-function syntax."""
    return "'" + value.replace("'", "''") + "'"


def quote_ident_readonly(name: str) -> str:
    """Quote a column identifier for read-only Pass 1 observation of arbitrary dirty files."""
    if "\x00" in name:
        raise ValueError("Null byte in column name")
    return '"' + name.replace('"', '""') + '"'


@contextmanager
def single_thread_copy(conn: duckdb.DuckDBPyConnection) -> Iterator[None]:
    """Serialize DuckDB Parquet COPY writes to prevent multi-thread row-group buffer OOM."""
    prev_row = conn.execute("SELECT current_setting('threads')").fetchone()
    prev_threads = max(1, int(prev_row[0])) if prev_row and prev_row[0] is not None else 1
    if prev_threads > 1:
        conn.execute("SET threads = 1")
    try:
        yield
    finally:
        if prev_threads > 1:
            conn.execute(f"SET threads = {prev_threads}")


class StorageBackend(Protocol):
    mode: str

    def duckdb_uri_for_key(self, object_key: str) -> str: ...
    def put_file(self, local_path: Path, object_key: str, content_type: str) -> None: ...
    def put_bytes(self, data: bytes, object_key: str, content_type: str) -> None: ...
    def configure_duckdb(self, conn: duckdb.DuckDBPyConnection) -> None: ...


@dataclass
class LocalStorageBackend:
    """Local filesystem storage backend with strict root containment."""

    root_dir: Path
    mode: str = "local"

    def __post_init__(self) -> None:
        self.root_dir = self.root_dir.resolve()
        self.root_dir.mkdir(parents=True, exist_ok=True)

    def resolve_path(self, object_key: str) -> Path:
        clean_key = sanitize_object_key(object_key)
        candidate = (self.root_dir / clean_key).resolve()
        if not candidate.is_relative_to(self.root_dir):
            raise StorageSecurityError(f"Resolved path escapes storage root: {object_key!r}")
        return candidate

    def duckdb_uri_for_key(self, object_key: str) -> str:
        return self.resolve_path(object_key).as_posix()

    def put_file(self, local_path: Path, object_key: str, content_type: str) -> None:
        del content_type
        dest = self.resolve_path(object_key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if local_path.resolve() != dest:
            shutil.copy2(local_path, dest)

    def put_bytes(self, data: bytes, object_key: str, content_type: str) -> None:
        del content_type
        dest = self.resolve_path(object_key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)

    def configure_duckdb(self, conn: duckdb.DuckDBPyConnection) -> None:
        del conn


class S3StorageBackend:
    """Amazon S3 storage backend using IAM Role credential chain (no static keys on EC2)."""

    def __init__(self, settings: EngineSettings) -> None:
        import boto3
        from botocore.config import Config

        settings.require_s3_config()
        self.mode = "s3"
        self.bucket = settings.s3_bucket_name
        self.region = settings.aws_region
        self.endpoint_url = settings.s3_endpoint_url or None
        self._session = boto3.Session(region_name=self.region)
        s3_cfg = Config(
            signature_version="s3v4",
            s3={"addressing_style": "path" if self.endpoint_url else "virtual"},
        )
        self._client = self._session.client(
            "s3",
            region_name=self.region,
            endpoint_url=self.endpoint_url,
            config=s3_cfg,
        )

    def duckdb_uri_for_key(self, object_key: str) -> str:
        clean_key = sanitize_object_key(object_key)
        return f"s3://{self.bucket}/{clean_key}"

    def put_file(self, local_path: Path, object_key: str, content_type: str) -> None:
        from boto3.s3.transfer import TransferConfig

        clean_key = sanitize_object_key(object_key)
        tx_cfg = TransferConfig(
            multipart_threshold=64 * 1024 * 1024,
            multipart_chunksize=64 * 1024 * 1024,
            max_concurrency=4,
            use_threads=True,
        )
        self._client.upload_file(
            Filename=str(local_path),
            Bucket=self.bucket,
            Key=clean_key,
            ExtraArgs={"ContentType": content_type},
            Config=tx_cfg,
        )

    def put_bytes(self, data: bytes, object_key: str, content_type: str) -> None:
        clean_key = sanitize_object_key(object_key)
        self._client.put_object(
            Bucket=self.bucket,
            Key=clean_key,
            Body=data,
            ContentType=content_type,
        )

    def head_object(self, object_key: str) -> dict[str, int | str] | None:
        from botocore.exceptions import ClientError

        clean_key = sanitize_object_key(object_key)
        try:
            resp = self._client.head_object(Bucket=self.bucket, Key=clean_key)
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in ("404", "NoSuchKey", "NotFound"):
                return None
            raise
        return {
            "size": int(resp.get("ContentLength", 0)),
            "etag": str(resp.get("ETag", "")).strip('"'),
        }

    def presign_single_put(self, object_key: str, content_type: str, expires_in: int = 3600) -> str:
        clean_key = sanitize_object_key(object_key)
        return self._client.generate_presigned_url(
            "put_object",
            Params={
                "Bucket": self.bucket,
                "Key": clean_key,
                "ContentType": content_type,
            },
            ExpiresIn=expires_in,
        )

    def create_multipart_upload(self, object_key: str, content_type: str) -> str:
        clean_key = sanitize_object_key(object_key)
        resp = self._client.create_multipart_upload(
            Bucket=self.bucket,
            Key=clean_key,
            ContentType=content_type,
        )
        return str(resp["UploadId"])

    def presign_part_put(
        self, object_key: str, upload_id: str, part_number: int, expires_in: int = 3600
    ) -> str:
        clean_key = sanitize_object_key(object_key)
        return self._client.generate_presigned_url(
            "upload_part",
            Params={
                "Bucket": self.bucket,
                "Key": clean_key,
                "UploadId": upload_id,
                "PartNumber": int(part_number),
            },
            ExpiresIn=expires_in,
        )

    def complete_multipart_upload(
        self, object_key: str, upload_id: str, parts: list[tuple[int, str]]
    ) -> dict[str, int | str]:
        clean_key = sanitize_object_key(object_key)
        payload = [
            {"PartNumber": int(pnum), "ETag": f'"{etag.strip().strip(chr(34))}"'}
            for pnum, etag in sorted(parts, key=lambda item: item[0])
        ]
        resp = self._client.complete_multipart_upload(
            Bucket=self.bucket,
            Key=clean_key,
            UploadId=upload_id,
            MultipartUpload={"Parts": payload},
        )
        head = self.head_object(clean_key)
        etag = str(resp.get("ETag", "")).strip('"') or (str(head["etag"]) if head else "")
        size = int(head["size"]) if head else 0
        return {"size": size, "etag": etag}

    def abort_multipart_upload(self, object_key: str, upload_id: str) -> None:
        clean_key = sanitize_object_key(object_key)
        self._client.abort_multipart_upload(
            Bucket=self.bucket,
            Key=clean_key,
            UploadId=upload_id,
        )

    def list_uploaded_parts(self, object_key: str, upload_id: str) -> list[dict[str, int | str]]:
        clean_key = sanitize_object_key(object_key)
        parts: list[dict[str, int | str]] = []
        paginator = self._client.get_paginator("list_parts")
        for page in paginator.paginate(Bucket=self.bucket, Key=clean_key, UploadId=upload_id):
            for p in page.get("Parts", []):
                parts.append(
                    {
                        "partNumber": int(p["PartNumber"]),
                        "etag": str(p.get("ETag", "")).strip('"'),
                        "sizeBytes": int(p.get("Size", 0)),
                    }
                )
        return parts

    def presign_get_download(
        self, object_key: str, file_name: str, content_type: str, expires_in: int = 900
    ) -> str:
        clean_key = sanitize_object_key(object_key)
        safe_name = re.sub(r"[^A-Za-z0-9._\- ]", "_", file_name)[:180] or "download"
        return self._client.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self.bucket,
                "Key": clean_key,
                "ResponseContentType": content_type,
                "ResponseContentDisposition": f'attachment; filename="{safe_name}"',
            },
            ExpiresIn=expires_in,
        )

    def delete_prefix(self, prefix: str) -> int:
        clean_prefix = sanitize_object_key(prefix.rstrip("/")) + "/"
        deleted = 0
        paginator = self._client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=clean_prefix):
            objs = [{"Key": obj["Key"]} for obj in page.get("Contents", [])]
            if not objs:
                continue
            for idx in range(0, len(objs), 1000):
                batch = objs[idx : idx + 1000]
                self._client.delete_objects(Bucket=self.bucket, Delete={"Objects": batch})
                deleted += len(batch)
        return deleted

    def abort_incomplete_multiparts_for_prefix(self, prefix: str) -> int:
        clean_prefix = sanitize_object_key(prefix.rstrip("/")) + "/"
        aborted = 0
        paginator = self._client.get_paginator("list_multipart_uploads")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=clean_prefix):
            for upload in page.get("Uploads", []):
                self._client.abort_multipart_upload(
                    Bucket=self.bucket,
                    Key=upload["Key"],
                    UploadId=upload["UploadId"],
                )
                aborted += 1
        return aborted

    def configure_duckdb(self, conn: duckdb.DuckDBPyConnection) -> None:
        try:
            conn.execute("LOAD httpfs")
        except duckdb.Error:
            conn.execute("INSTALL httpfs")
            conn.execute("LOAD httpfs")

        # Use credential_chain so EC2 IMDSv2 IAM role tokens refresh automatically on multi-hour jobs.
        parts = [
            "TYPE S3",
            "PROVIDER credential_chain",
            f"REGION {quote_sql_literal(self.region)}",
        ]
        if self.endpoint_url:
            parsed = urlparse(self.endpoint_url)
            endpoint_host = parsed.netloc or parsed.path.strip("/")
            ssl_sql = "true" if parsed.scheme.lower() != "http" else "false"
            parts.append(f"ENDPOINT {quote_sql_literal(endpoint_host)}")
            parts.append("URL_STYLE 'path'")
            parts.append(f"USE_SSL {ssl_sql}")
        else:
            parts.append("URL_STYLE 'vhost'")

        conn.execute(f"CREATE OR REPLACE SECRET s3_secret ({', '.join(parts)})")


def build_storage_backend(settings: EngineSettings) -> StorageBackend:
    """Instantiate the configured storage backend."""
    if settings.storage_mode == "s3":
        return S3StorageBackend(settings)
    return LocalStorageBackend(Path(settings.local_storage_dir))


def _detect_header_row_index(rows: list[list[str]]) -> int:
    """Skip title banners and blank spacer rows to find the true table header row."""
    if not rows:
        return 0
    probe = rows[:30]
    counts = [sum(1 for c in r if c.strip() != "") for r in probe]
    if not counts:
        return 0
    max_non_empty = max(counts)
    if max_non_empty < 2:
        return 0
    for idx, cnt in enumerate(counts):
        if cnt >= max(2, int(max_non_empty * 0.6)):
            return idx
    return 0


MAX_XLSX_BYTES = 100 * 1024 * 1024  # 100 MiB safety ceiling for in-memory openpyxl parsing
SNIFF_HEAD_BYTES = 65_536  # Read only first 64 KB to detect encoding, delimiter, and banners


def materialize_robust_tabular_csv(
    src_path: Path,
    file_format: SupportedFileFormat,
    dest_dir: Path,
) -> Path | None:
    """Convert .xlsx or non-UTF8 / custom-delim / multi-header CSV into a clean UTF-8 CSV in dest_dir.

    Uses a bounded 64 KB head sniff and chunked streaming transcode (never calls read_bytes() on large files).
    Returns None when the source CSV/TSV is already clean UTF-8 with a standard top header row.
    """
    import codecs
    import csv
    import io

    if file_format == "xlsx":
        if src_path.stat().st_size > MAX_XLSX_BYTES:
            raise ValueError(
                f"Excel file '{src_path.name}' exceeds {MAX_XLSX_BYTES // (1024 * 1024)} MiB limit; "
                "export as CSV or Parquet for multi-GB processing."
            )
        try:
            import openpyxl  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError("Excel (.xlsx) support requires openpyxl to be installed.") from exc

        wb = openpyxl.load_workbook(src_path, read_only=True, data_only=True)
        try:
            ws = wb.active
            if ws is None:
                raise ValueError(f"Workbook '{src_path.name}' has no active worksheet.")
            all_rows: list[list[str]] = [
                ["" if v is None else str(v) for v in row]
                for row in ws.iter_rows(values_only=True)
            ]
        finally:
            wb.close()

        if not all_rows:
            raise ValueError(f"Workbook '{src_path.name}' is empty.")
        hidx = _detect_header_row_index(all_rows)
        header = [
            c.replace("\ufeff", "").replace("\u00a0", " ").strip() or f"col_{i + 1}"
            for i, c in enumerate(all_rows[hidx])
        ]
        width = len(header)
        dest_dir.mkdir(parents=True, exist_ok=True)
        out_path = dest_dir / f"{src_path.stem}_norm.csv"
        with out_path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(header)
            for row in all_rows[hidx + 1 :]:
                if all(c.strip() == "" for c in row):
                    continue
                padded = (row + [""] * width)[:width]
                writer.writerow(padded)
        return out_path

    if file_format not in ("csv", "tsv"):
        return None

    # Sniff ONLY the first 64 KB (zero whole-file RAM allocation).
    with src_path.open("rb") as fh:
        head_bytes = fh.read(SNIFF_HEAD_BYTES)
    if not head_bytes:
        return None

    utf8_ok = True
    src_encoding = "utf-8-sig"
    # Validate UTF-8 on head, trimming any incomplete trailing multibyte sequence at the 64 KB boundary.
    utf8_probe = head_bytes
    dec_test = codecs.getincrementaldecoder("utf-8-sig")(errors="strict")
    try:
        sample_text = dec_test.decode(utf8_probe, final=(src_path.stat().st_size <= SNIFF_HEAD_BYTES))
    except UnicodeDecodeError:
        utf8_ok = False
        src_encoding = "cp1252"
        sample_text = head_bytes.decode("cp1252", errors="replace")

    sample_lines = sample_text.splitlines()[:25]
    if not sample_lines:
        return None
    sample_block = "\n".join(sample_lines)
    delim = "\t" if file_format == "tsv" else ","
    alt_delim_detected = False
    if file_format == "csv":
        counts = {d: sample_block.count(d) for d in (",", ";", "\t", "|")}
        try:
            sniffed = csv.Sniffer().sniff(sample_block, delimiters=",;\t|").delimiter
        except csv.Error:
            sniffed = max(counts, key=counts.get)  # type: ignore[arg-type]
        if sniffed != ",":
            probe_line = max(
                sample_lines,
                key=lambda ln: len(next(csv.reader([ln], delimiter=sniffed))),
            )
            comma_cols = len(next(csv.reader([probe_line], delimiter=",")))
            alt_cols = len(next(csv.reader([probe_line], delimiter=sniffed)))
            if alt_cols > comma_cols and counts[sniffed] >= max(2, len(sample_lines) // 2):
                delim = sniffed
                alt_delim_detected = True

    first_rows = list(csv.reader(io.StringIO(sample_block), delimiter=delim))
    hidx = _detect_header_row_index(first_rows)

    # Also verify full file is valid UTF-8 lazily ONLY when streaming transcode isn't already needed.
    if utf8_ok and not alt_delim_detected and hidx == 0:
        return None

    dest_dir.mkdir(parents=True, exist_ok=True)
    out_path = dest_dir / f"{src_path.stem}_norm.csv"
    with (
        src_path.open("r", encoding=src_encoding, errors="replace", newline="") as in_fh,
        out_path.open("w", encoding="utf-8", newline="") as out_fh,
    ):
        reader = csv.reader(in_fh, delimiter=delim)
        writer = csv.writer(out_fh)
        header: list[str] | None = None
        width = 0
        for row_idx, row in enumerate(reader):
            if row_idx < hidx:
                continue
            if header is None:
                header = [
                    c.replace("\ufeff", "").replace("\u00a0", " ").strip() or f"col_{i + 1}"
                    for i, c in enumerate(row)
                ]
                width = len(header)
                writer.writerow(header)
                continue
            if not row or all(c.strip() == "" for c in row):
                continue
            padded = (row + [""] * width)[:width]
            writer.writerow(padded)
    return out_path if header is not None else None


def build_reader_sql(uri: str, file_format: SupportedFileFormat, *, all_varchar: bool = True) -> str:
    """Return a DuckDB table function SQL expression for reading one source file."""
    lit = quote_sql_literal(uri)
    if file_format == "csv":
        if all_varchar:
            return (
                f"read_csv({lit}, header=true, all_varchar=true, "
                "null_padding=true, ignore_errors=false, auto_detect=true)"
            )
        return (
            f"read_csv_auto({lit}, header=true, null_padding=true, ignore_errors=false)"
        )
    if file_format == "tsv":
        if all_varchar:
            return (
                f"read_csv({lit}, delim='\\t', header=true, all_varchar=true, "
                "null_padding=true, ignore_errors=false, auto_detect=true)"
            )
        return (
            f"read_csv_auto({lit}, delim='\\t', header=true, null_padding=true, ignore_errors=false)"
        )
    if file_format == "parquet":
        return f"read_parquet({lit})"
    if file_format == "jsonl":
        return f"read_json_auto({lit}, format='newline_delimited', union_by_name=true)"
    if file_format == "json":
        return f"read_json_auto({lit}, union_by_name=true)"
    if file_format == "xlsx":
        raise ValueError("Excel (.xlsx) files must be normalized via materialize_robust_tabular_csv before DuckDB read.")
    raise ValueError(f"Unsupported file format: {file_format!r}")


def get_spill_disk_status(temp_dir: str | Path) -> dict[str, str | int | float]:
    """Return available and total disk space for DuckDB's spill directory."""
    target = Path(temp_dir)
    probe = target
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        usage = shutil.disk_usage(probe)
        return {
            "path": str(target),
            "totalBytes": int(usage.total),
            "usedBytes": int(usage.used),
            "freeBytes": int(usage.free),
            "freeGb": round(usage.free / (1024**3), 2),
        }
    except OSError:
        return {
            "path": str(target),
            "totalBytes": 0,
            "usedBytes": 0,
            "freeBytes": 0,
            "freeGb": 0.0,
        }


class DuckDBSession:
    """Managed out-of-core DuckDB session with per-job spill directory tracking."""

    def __init__(self, settings: EngineSettings, storage: StorageBackend, job_id: str) -> None:
        self.settings = settings
        self.storage = storage
        base_temp = Path(settings.duckdb_temp_dir)
        base_temp.mkdir(parents=True, exist_ok=True)
        safe_job = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in job_id)[:48]
        self.temp_dir = Path(tempfile.mkdtemp(prefix=f"qjob_{safe_job}_", dir=str(base_temp)))
        self.conn = duckdb.connect(database=":memory:")
        self._spill_detected = False

        # Configure bounded out-of-core execution for AWS EC2 t4g.micro (1 GiB RAM + swap, 20 GB gp3).
        self.conn.execute(f"SET memory_limit = {quote_sql_literal(settings.duckdb_memory_limit)}")
        self.conn.execute(f"SET temp_directory = {quote_sql_literal(self.temp_dir.as_posix())}")
        self.conn.execute(
            f"SET max_temp_directory_size = {quote_sql_literal(settings.duckdb_max_temp_dir_size)}"
        )
        self.conn.execute(f"SET threads = {int(settings.duckdb_threads)}")
        self.conn.execute("SET preserve_insertion_order = false")
        storage.configure_duckdb(self.conn)

    def check_spill(self) -> bool:
        """Check whether DuckDB created temporary spill files during execution."""
        if self._spill_detected:
            return True
        try:
            if any(os.scandir(self.temp_dir)):
                self._spill_detected = True
        except OSError:
            pass
        return self._spill_detected

    def close(self) -> None:
        self.check_spill()
        try:
            self.conn.close()
        finally:
            shutil.rmtree(self.temp_dir, ignore_errors=True)

    def __enter__(self) -> DuckDBSession:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        del exc_type, exc, tb
        self.close()
