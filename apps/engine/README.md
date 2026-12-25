# qengine — Unified AWS FastAPI API & Out-of-Core DuckDB Engine

Lean, single-purpose backend built with **Python 3.12**, **DuckDB**, **Zstd Apache Parquet**, **Pydantic v2**, **SQLite (WAL)**, **boto3 (Amazon S3)**, **FastAPI**, and **Uvicorn**. Intentionally excludes Pandas, Polars, and Pandera so it fits comfortably on an **AWS EC2 `t4g.micro` ARM64** instance (2 vCPU, 1 GiB RAM + 2 GB swap, 20 GB `gp3` EBS).

## Key Runtime Features
- **Unified AWS API (`qengine.aws_api:app`):** Serves all `/api/*` job, presigned S3 upload/download, and health endpoints plus a Concurrency-1 FIFO asyncio queue (`MAX_CONCURRENT_JOBS=1`).
- **IAM-Role S3 Storage (`STORAGE_MODE=s3`):** Zero static AWS access keys on EC2 — DuckDB `httpfs` reads temporary IMDSv2 IAM role credentials directly from `boto3`.
- **SQLite Metadata DB (`aws_db.py`):** Stores metadata, sanitized fingerprints, recipes, SHA-256 lineage digests, and progress events in WAL mode on EBS (`$0/mo`). Never stores raw dataset rows or unmasked PII.
- **Dual-Layer Retention:** Hourly background sweep purges S3 objects older than 12 hours, backed by the mandatory 24-hour S3 lifecycle + stale multipart abort rule ([s3-lifecycle.json](../../deploy/aws/s3-lifecycle.json)).

## Local Development & Tests
```powershell
uv venv apps/engine/.venv
uv pip install --python apps/engine/.venv/Scripts/python.exe -e "apps/engine[dev]"
apps/engine/.venv/Scripts/uvicorn.exe qengine.aws_api:app --host 127.0.0.1 --port 8000 --reload
apps/engine/.venv/Scripts/pytest.exe apps/engine/tests -v
```
