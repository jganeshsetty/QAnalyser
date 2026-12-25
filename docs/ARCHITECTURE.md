# QAnalysis System Architecture (100% AWS)

```mermaid
flowchart LR
  subgraph Client["Client Browser"]
    UI["AWS Amplify React 19 SPA (apps/web)"]
    UP["Adaptive Multipart Uploader (file.slice, 2x3 concurrency)"]
  end

  subgraph EC2["AWS EC2 t4g.micro ARM64 (us-east-1, 2 vCPU, 1 GiB RAM + 2 GB swap, 20 GB gp3)"]
    C["Caddy HTTPS Proxy (80/443 -> internal 8000)"]
    API["Unified FastAPI + Concurrency-1 Queue (qengine.aws_api)"]
    SQL["SQLite WAL Metadata DB (/var/lib/qanalysis-data)"]
    DB["DuckDB Out-of-Core Engine (512MB RAM, 2 threads, 12GB spill)"]
  end

  S3["Amazon S3 Temp Bucket (12h purge + 24h lifecycle, strict CORS)"]
  GH["GitHub Actions (OIDC + SSM)"]

  UI -->|"HTTPS REST (/api/*)"| C
  UP -->|"Presigned S3 PUT parts"| S3
  C -->|"Internal :8000"| API
  API --> SQL
  API --> DB
  DB -->|"IMDSv2 IAM Role + httpfs"| S3
  S3 -->|"Presigned GET (Parquet + audit JSON)"| Client
  GH -->|"Test -> SSM deploy"| C
```

## Security & Privacy Invariants

1. **Zero Raw Rows to LLMs:** `DatasetFingerprint` forbids `rawRows`, `sampleRows`, `sampleValues`, `examples`, `records`, `cells`, `matchedValues`, `piiValues`, and `topValues`. Default planner is 0-token deterministic (`deterministic_fallback`).
2. **Zero Raw LLM SQL:** Only 13 whitelisted operations are compiled by `compiler.py` against the live profiled schema using `?` bound parameters — never exposing `PII_HASH_SALT_SECRET` in displayed SQL.
3. **Zero Static AWS Keys:** EC2 accesses S3 through its attached IAM Role (IMDSv2 temporary credentials passed to DuckDB `httpfs`). GitHub Actions deploys via OIDC + SSM without static access keys or SSH port `22`.
4. **Capability Token Auth:** Job tokens are 256-bit random values (`secrets.token_urlsafe(32)`), stored only as SHA-256 `token_hash` in SQLite, verified with `hmac.compare_digest`.
5. **Dual-Layer Retention:** Hourly background sweep inside `aws_api.py` deletes `raw/{id}/`, `clean/{id}/`, and `artifacts/{id}/` for jobs older than **12 hours** and marks them `expired`; native S3 **24-hour (`Days: 1`) expiration + incomplete multipart abort** acts as the fallback safety net.
6. **Memory Safety (`t4g.micro`):** Docker `mem_limit: 768m` / `memswap_limit: 2560m` (+ 2 GB swapfile), DuckDB `memory_limit=512MB`, `threads=2`, `max_temp_directory_size=12GB`, `preserve_insertion_order=false`, strict **Concurrency-1 queue**, and per-job spill directory cleanup in `finally`.
7. **Strict CORS & Production Guards:** `ALLOWED_ORIGINS` rejects wildcard `*` when `ENVIRONMENT=production`; local upload/download proxy endpoints are disabled in production; `PII_HASH_SALT_SECRET` is mandatory when `STORAGE_MODE=s3`.
