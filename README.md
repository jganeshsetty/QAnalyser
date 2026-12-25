# QAnalysis — Privacy-First, All-Cloud Data Profiling & Cleaning Platform

QAnalysis processes single large files and nested multi-file folders (scaling to **10–30 GB datasets**) on a permanent **$0/month 3-platform architecture**, so client laptops with as little as **8 GB RAM** perform zero heavy compute. Every transformation is explainable, schema-validated, and bound by a verifiable **SHA-256 cryptographic lineage chain**.

## Permanent $0/Month 3-Platform Architecture
- **Frontend (`apps/web`) — Vercel (`*.vercel.app`):** React 19 + Vite + Tailwind CSS v4 Operate-mode interface with SPA rewrites (`apps/web/vercel.json`), configurable `VITE_API_BASE_URL`, light/dark themes, and memory-flat chunked multipart uploads directly to Cloudflare R2 (`file.slice()`, `2 files × 3 parts` bounded concurrency).
- **Edge API, Storage & Audit DB (`apps/edge`, `cloudflare/`) — Cloudflare Free:** API-only Worker (Hono + `aws4fetch` SigV4 presigning), D1 SQLite (indexed metadata & SHA-256 audit lineage), R2 Standard storage (`$0` egress), strict `ALLOWED_ORIGINS` CORS, **hourly Cron Trigger (`0 * * * *`)** actively purging R2 objects for jobs older than **12 hours**, and a **24-hour (`86400s`) native R2 lifecycle + incomplete multipart abort rule** as the fallback safety net.
- **Heavy Analytical Engine (`apps/engine`, `deploy/oracle/`) — Oracle Cloud Always Free Ampere A1 VM:** Linux ARM64 (`2 OCPUs`, `12 GB RAM`, `120 GB` dedicated SSD spill volume at `/mnt/spill`) running Python 3.12, DuckDB (`8GB` memory cap, `2` threads, `110GB` max spill, `preserve_insertion_order=false`), Zstd Parquet, FastAPI, Uvicorn, a **Concurrency-1 asyncio queue** preventing parallel-job OOMs, and **Caddy** automatic Let's Encrypt HTTPS forwarding to internal port `8000`.

## Ultra-Low-Token 4-Pass Pipeline
1. **Pass 1 (0 LLM tokens):** Unified multi-file folder profiling in DuckDB (schema drift, disguised nulls, quantiles, skewness, IQR outliers, regex PII counts — **never raw rows or matched literals**).
2. **Pass 2 (Low-token AI planning):** Sends only the sanitized metadata fingerprint (`<= 24 KB`) with a cache-friendly static system prompt to Groq, Gemini, or any OpenAI-compatible provider (with a 0-token deterministic fallback planner when `LLM_PROVIDER=none`).
3. **Pass 3 (0 LLM tokens, Safe Execution):** Compiles the strictly whitelisted 13-op JSON recipe into parameterized DuckDB SQL (never executes raw LLM SQL), masks PII, exports Zstd-compressed Parquet, and runs post-cleaning quality verification gates.
4. **Pass 4 (0 LLM tokens, Cryptographic Lineage):** Computes canonical **SHA-256** digests across the input manifest, exact cleaning recipe, and streaming output Parquet files, producing a verifiable compliance report (`JSON` + printable/PDF view).

## Workspace Layout
- `packages/contracts/` — Shared Zod v4 schemas & TypeScript contracts (single source of truth).
- `cloudflare/` — R2 24h fallback lifecycle policy, Vercel + localhost CORS policy, and D1 migration (`0001_initial.sql`).
- `apps/edge/` — Cloudflare API-only + hourly Cron Worker (Hono + `aws4fetch` + D1 + R2).
- `apps/engine/` — Oracle Cloud ARM64 Python 3.12 + DuckDB worker + Concurrency-1 queue + CLI.
- `deploy/oracle/` — `docker-compose.yml`, `Caddyfile`, and `.env.oracle.example`.
- `apps/web/` — Vercel-ready React 19 + Vite + Tailwind CSS v4 frontend.
- `docs/` — [ARCHITECTURE.md](./docs/ARCHITECTURE.md) and [DEPLOY_RUNBOOK.md](./docs/DEPLOY_RUNBOOK.md).

## Quick Local Commands
```powershell
# 1. Install workspace deps & Python engine venv
npm install
uv venv apps/engine/.venv
uv pip install --python apps/engine/.venv/Scripts/python.exe -e "apps/engine[dev]"

# 2. Build, typecheck, and run all automated tests
npm run build
npm run typecheck
npm run test:ts
apps\engine\.venv\Scripts\pytest.exe apps/engine/tests -v

# 3. Local dev (copy .env.example to apps/edge/.dev.vars first)
npm run dev:edge    # http://127.0.0.1:8787 (API-only + Cron)
npm run dev:web     # http://localhost:5173 (proxies /api -> 8787)
```

For full step-by-step deployment across Vercel, Cloudflare Free, and Oracle Cloud ARM64 (with caution gates), see [docs/DEPLOY_RUNBOOK.md](./docs/DEPLOY_RUNBOOK.md).
