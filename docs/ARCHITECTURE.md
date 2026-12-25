# QAnalysis System Architecture

## Permanent $0/Month 3-Platform Data & Control Flow

```mermaid
flowchart LR
  subgraph Client["Client Browser (8 GB RAM Safe)"]
    UI["Vercel React 19 App (apps/web)"]
    UP["Adaptive Multipart Uploader (file.slice, 2x3 concurrency)"]
  end

  subgraph Cloudflare["Cloudflare Permanent Free Tier"]
    W["Workers API-Only + Hourly Cron (apps/edge)"]
    D1["D1 SQLite (indexed metadata & audit hashes)"]
    R2["R2 Standard (12h cron purge + 24h fallback, $0 egress)"]
  end

  subgraph Oracle["Oracle Cloud Always Free Ampere A1 (ARM64, 2 OCPU / 12 GB / 120 GB SSD)"]
    C["Caddy HTTPS Proxy (80/443 -> internal 8000)"]
    Q["FastAPI Concurrency-1 Queue (apps/engine)"]
    DB["DuckDB (8GB RAM, 2 threads, 110GB /mnt/spill -> /tmp/spill)"]
  end

  LLM["Configurable Free-Tier LLM (Groq / Gemini / Fallback)"]

  UI -->|"Cross-origin REST (VITE_API_BASE_URL + ALLOWED_ORIGINS)"| W
  UP -->|"Presigned S3 PUT parts (zero Worker buffering)"| R2
  W -->|"Manifest, recipes, hashes, events"| D1
  W -->|"HMAC-signed /v1/jobs/profile & execute"| C
  C -->|"Internal bridge port 8000"| Q
  Q --> DB
  DB -->|"Direct httpfs/S3 read/write (raw/, clean/, artifacts/)"| R2
  Q -->|"HMAC-signed /api/internal/callbacks/*"| W
  W -->|"Metadata fingerprint ONLY (<= 24 KB, 0 raw rows)"| LLM
  R2 -->|"Presigned GET download (Parquet + JSON report)"| Client
```

## Security & Privacy Invariants

1. **Zero Raw Data to LLMs:** `DatasetFingerprint` strictly forbids `rawRows`, `sampleRows`, `sampleValues`, `examples`, `records`, `cells`, `matchedValues`, `piiValues`, and `topValues` on both TypeScript (`packages/contracts/src/fingerprint.ts`) and Python (`apps/engine/src/qengine/models.py`, `extra="forbid"`). Regex PII detectors emit only counts, rates, and confidence tiers.
2. **Zero Raw LLM SQL:** Only 13 whitelisted operations are accepted (`trim_whitespace`, `normalize_disguised_nulls`, `cast_type`, `standardize_case`, `normalize_date_format`, `impute_missing`, `clip_outliers_iqr`, `filter_outlier_iqr`, `drop_exact_duplicates`, `deduplicate_by_keys`, `mask_pii`, `drop_column`, `rename_column`). `compiler.py` validates every column identifier against the live profiled schema and executes DuckDB queries using `?` bound parameters — never exposing `PII_HASH_SALT_SECRET` in displayed SQL.
3. **Constant-Time Auth & Replay Defense:**
   - Job access uses 256-bit random capability tokens (`crypto.getRandomValues`) stored only as SHA-256 `token_hash` in D1 and verified with `crypto.subtle.timingSafeEqual` over SHA-256 digests.
   - Edge ↔ Engine requests use `X-QAnalysis-Timestamp` + `X-QAnalysis-Signature` (`HMAC-SHA256` of `${timestamp}.${rawBody}`) with a 300-second replay window.
4. **Canonical Cross-Service Lineage:** Both `apps/edge` and `apps/engine` hash the exact same canonical sorted manifest (`fileFormat`, `relativePath`, `sizeBytes`, optional `clientSha256`) using Unicode code-unit ordering, approved recipe JSON, streaming 4 MiB chunked output Parquet digests, and chain hash `SHA-256(inputManifestSha256|recipeSha256|outputSha256)`.
5. **Memory & Retention Hygiene:**
   - **Oracle VM OOM Protection:** Docker `mem_limit: 10g`, DuckDB `memory_limit=8GB`, `threads=2`, `max_temp_directory_size=110GB`, `preserve_insertion_order=false`, dedicated `/mnt/spill` mounted to `/tmp/spill`, and strict **Concurrency-1 asyncio queue** (`MAX_CONCURRENT_JOBS=1`) with automatic per-job spill directory cleanup after success or failure.
   - **Dual-Layer R2 Retention:** Primary **hourly Cloudflare Cron Trigger (`0 * * * *`)** deletes `raw/{id}/`, `clean/{id}/`, and `artifacts/{id}/` for jobs older than **12 hours** (free unlimited R2 deletes via native binding) and marks them `expired` in D1; native R2 **24-hour (`86400s`) lifecycle + incomplete multipart abort** acts as the fallback safety net.
   - **Cloudflare Free Tier:** API-only Worker (no Static Assets), R2 **Standard storage only** (no Infrequent Access, no Containers, no paid add-ons), D1 covering indexes + bounded `LIMIT`s.
   - **Cross-Origin Isolation:** `ALLOWED_ORIGINS` strictly allowlists `http://localhost:5173` and the Vercel frontend origin (wildcard `*` rejected in production).

## Analytical Engine Merit Evaluation

| Tool | Decision | Rationale |
|---|---|---|
| **DuckDB** | **Included (Core)** | Native out-of-core execution, `memory_limit` + `max_temp_directory_size` disk spilling on `/mnt/spill`, `httpfs` direct R2 access, `UNION ALL BY NAME` heterogeneous folder unification, `approx_quantile`, `skewness`, window dedup, regex PII, and Zstd Parquet export. |
| **Pydantic v2** | **Included (Core)** | Mirrors `packages/contracts` Zod schemas verbatim with `extra="forbid"` and camelCase aliasing. |
| **FastAPI + Uvicorn + Caddy** | **Included (Core)** | Asyncio Concurrency-1 queue keeps `GET /health` responsive during heavy jobs; Caddy terminates automatic Let's Encrypt HTTPS without exposing port `8000`. |
| **Polars / Pandera / Pandas** | Excluded | Redundant or in-memory-bound; excluding them keeps the ARM64 image lean and respects the 12 GB VM budget for 20–30 GB datasets. |
