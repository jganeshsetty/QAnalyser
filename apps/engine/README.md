# qengine — Out-of-Core DuckDB Analytical Engine (Oracle Cloud ARM64)

Lean, single-purpose analytical worker built with **Python 3.12**, **DuckDB**, **Zstd Apache Parquet**, **Pydantic v2**, **FastAPI**, and **Uvicorn**. Intentionally excludes Pandas, Polars, and Pandera so 10–30 GB multi-file folders process out-of-core within the memory budget of an **Oracle Cloud Always Free Ampere A1 VM** (2 OCPUs, 12 GB RAM, 120 GB SSD spill volume at `/mnt/spill`).

## Key Runtime Features
- **Oracle-Safe DuckDB Defaults:** `DUCKDB_MEMORY_LIMIT=8GB`, `DUCKDB_THREADS=2`, `DUCKDB_TEMP_DIR=/tmp/spill`, `DUCKDB_MAX_TEMP_DIR_SIZE=110GB`, `preserve_insertion_order=false`.
- **Concurrency-1 Queue:** Asyncio FIFO queue (`MAX_CONCURRENT_JOBS=1`) keeps concurrent 20–30 GB jobs safely in `QUEUED` state instead of OOM-crashing the VM, while `GET /health` remains responsive and reports active/queued job counts and available spill disk space.
- **Automatic Spill Cleanup:** Every job (success or failure) removes its temporary spill directory under `DUCKDB_TEMP_DIR` in a `finally` block.
- **R2 Prefix Alignment:** Writes outputs strictly to `clean/{job_id}/` and `artifacts/{job_id}/` so both the hourly Cloudflare Cron purge (12h) and native R2 lifecycle rule (24h fallback) apply cleanly.

## Run Modes
- **Oracle Cloud ARM64 Docker + Caddy:** see [deploy/oracle/docker-compose.yml](../../deploy/oracle/docker-compose.yml) and [docs/DEPLOY_RUNBOOK.md](../../docs/DEPLOY_RUNBOOK.md).
- **Local CLI:** `python -m qengine.cli run-local --input-dir <dir> --output-dir <dir> --dataset-name <name>`.

## Local Development & Tests
```powershell
uv venv apps/engine/.venv
uv pip install --python apps/engine/.venv/Scripts/python.exe -e "apps/engine[dev]"
apps/engine/.venv/Scripts/pytest.exe apps/engine/tests -v
```
