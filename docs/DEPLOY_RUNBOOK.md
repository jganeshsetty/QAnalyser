# QAnalysis Deployment Runbook — Vercel + Cloudflare Free + Oracle Cloud ARM64

> **Caution Gate:** Do **NOT** create, modify, or deploy any live Vercel, Cloudflare, or Oracle Cloud resource until you review the configuration below and explicitly approve each step.

This runbook targets a permanent **$0/month 3-platform deployment**:
- **Frontend (`apps/web`):** Vercel (`*.vercel.app`)
- **Edge API, Storage & Audit DB (`apps/edge`, `cloudflare/`):** Cloudflare Free (API-only Worker + hourly Cron Trigger, R2 Standard, D1 Free)
- **Heavy Analytical Engine (`apps/engine`, `deploy/oracle/`):** Oracle Cloud Always Free Ampere A1 VM (Linux ARM64, 2 OCPUs, 12 GB RAM, 120 GB dedicated SSD spill volume mounted at `/mnt/spill`)

---

## 1. Environment Variables Reference

### A. Cloudflare Edge Worker (`apps/edge`)
Non-secret `vars` live in `apps/edge/wrangler.jsonc`. Secrets **must** be uploaded via `npx wrangler secret put <NAME> --name qanalysis-edge`:

| Variable | Type | Value / Notes |
|---|---|---|
| `ENVIRONMENT` | var | `"production"` (blocks `local_dev` endpoints and wildcard CORS) |
| `STORAGE_MODE` | var | `"r2"` in prod, `"local_dev"` locally |
| `ALLOWED_ORIGINS` | var | `"https://<app>.vercel.app,http://localhost:5173"` (remove localhost in strict prod if desired) |
| `R2_BUCKET_NAME` | var | `"qanalysis-temp-datasets"` |
| `ENGINE_BASE_URL` | var | `"https://<oracle-public-ip>.sslip.io"` (Caddy HTTPS endpoint) |
| `ENGINE_DISPATCH_TIMEOUT_MS` | var | `"15000"` |
| `LLM_PROVIDER` | var | `"groq"` \| `"gemini"` \| `"openai_compatible"` \| `"none"` |
| `LLM_MODEL` | var | `"llama-3.3-70b-versatile"` or `"gemini-2.5-flash"` |
| `LLM_MAX_FINGERPRINT_BYTES` | var | `"24000"` |
| `LLM_MAX_OUTPUT_TOKENS` | var | `"2048"` |
| `R2_ACCOUNT_ID` | **secret** | Cloudflare Account ID |
| `R2_ENDPOINT_URL` | **secret** | `https://<ACCOUNT_ID>.r2.cloudflarestorage.com` |
| `R2_ACCESS_KEY_ID` | **secret** | Scoped R2 API token (single bucket Object Read & Write only) |
| `R2_SECRET_ACCESS_KEY` | **secret** | Matching R2 S3 secret key |
| `WORKER_SHARED_SECRET` | **secret** | `openssl rand -hex 32` (must match Oracle VM `.env.oracle`) |
| `LLM_API_KEY` | **secret** | Optional Groq / Gemini API key (empty -> 0-token deterministic planner) |

### B. Oracle Cloud ARM64 Engine (`deploy/oracle/.env.oracle`)
Copy `deploy/oracle/.env.oracle.example` to `deploy/oracle/.env.oracle`:

| Variable | Default | Notes |
|---|---|---|
| `ENGINE_DOMAIN` | — | `<oracle-public-ip>.sslip.io` (or your own DNS A record) |
| `STORAGE_MODE` | `r2` | Uses direct DuckDB `httpfs` + `boto3` S3 access to R2 |
| `DUCKDB_MEMORY_LIMIT` | `8GB` | Leaves 4 GB headroom for Linux + Docker + FastAPI on 12 GB RAM |
| `DUCKDB_THREADS` | `2` | Matches 2 Ampere A1 OCPUs |
| `DUCKDB_TEMP_DIR` | `/tmp/spill` | Bound to host `/mnt/spill` (120 GB SSD) |
| `DUCKDB_MAX_TEMP_DIR_SIZE` | `110GB` | Leaves 10 GB filesystem safety margin on `/mnt/spill` |
| `MAX_CONCURRENT_JOBS` | `1` | Strict Concurrency-1 queue prevents parallel 20–30 GB OOMs |
| `MAX_OBJECT_EXPIRY_HOURS` | `12` | Matches hourly Worker cron purge (24h R2 lifecycle fallback) |
| `WORKER_SHARED_SECRET` | — | Must match Cloudflare Worker secret (fails closed when unset) |
| `PII_HASH_SALT_SECRET` | — | Independent 64-hex CSPRNG salt (`openssl rand -hex 32`) |
| `EDGE_CALLBACK_BASE_URL` | — | `https://qanalysis-edge.<your-subdomain>.workers.dev/api` |

### C. Vercel Frontend (`apps/web`)
| Variable | Value / Notes |
|---|---|
| `VITE_API_BASE_URL` | `https://qanalysis-edge.<your-subdomain>.workers.dev` (empty locally to use Vite `/api` proxy) |

---

## 2. Local Verification

```powershell
# Build, typecheck, and run all automated tests (TS + Python + stress test + queue tests)
npm run build
npm run typecheck
npm run test:ts
apps\engine\.venv\Scripts\pytest.exe apps/engine/tests -v

# Local dev stack (two terminals + optional local engine)
npm run dev:edge    # http://127.0.0.1:8787 (API-only + Cron)
npm run dev:web     # http://localhost:5173 (proxies /api -> 8787)
```

---

## 3. Step 1 — Cloudflare Free (API-Only Worker, D1, R2 Standard, Hourly Cron)

Before running any live command, confirm:
- **Cost Impact:** Workers Free (100k req/day, hourly cron = 24 invocations/day), D1 Free, R2 Standard (10 GB/mo free, **$0 egress**, **no Infrequent Access**, **no Cloudflare Containers**).
- **Retention Hygiene:** Hourly cron (`"0 * * * *"`) actively deletes objects under `raw/{id}/`, `clean/{id}/`, and `artifacts/{id}/` for jobs older than **12 hours** and marks them `expired`. `cloudflare/r2-lifecycle.json` keeps the native **24-hour (`86400s`) object expiry + incomplete multipart abort** rule as a fallback safety net.
- **CORS Origins:** Replace `https://<app>.vercel.app` in both `cloudflare/r2-cors.json` and `apps/edge/wrangler.jsonc` (`ALLOWED_ORIGINS`) with your real Vercel URL.

```powershell
# 1. Authenticate
npx wrangler login   # or cf auth login

# 2. Create D1 database & copy database_id into apps/edge/wrangler.jsonc
npx wrangler d1 create qanalysis-db
npx wrangler d1 migrations apply qanalysis-db --remote --config apps/edge/wrangler.jsonc

# 3. Create R2 Standard bucket (do NOT enable Infrequent Access)
npx wrangler r2 bucket create qanalysis-temp-datasets

# 4. Apply 24-hour fallback lifecycle & Vercel CORS policies
npx wrangler r2 bucket lifecycle set qanalysis-temp-datasets --file cloudflare/r2-lifecycle.json
npx wrangler r2 bucket cors set qanalysis-temp-datasets --file cloudflare/r2-cors.json

# 5. Upload Worker secrets (never commit values)
npx wrangler secret put R2_ACCOUNT_ID --name qanalysis-edge
npx wrangler secret put R2_ENDPOINT_URL --name qanalysis-edge
npx wrangler secret put R2_ACCESS_KEY_ID --name qanalysis-edge
npx wrangler secret put R2_SECRET_ACCESS_KEY --name qanalysis-edge
npx wrangler secret put WORKER_SHARED_SECRET --name qanalysis-edge
npx wrangler secret put LLM_API_KEY --name qanalysis-edge

# 6. Dry-run and deploy API-only + Cron Worker (after setting ENVIRONMENT=production, STORAGE_MODE=r2)
npx wrangler deploy --config apps/edge/wrangler.jsonc --dry-run
npx wrangler deploy --config apps/edge/wrangler.jsonc
```

---

## 4. Step 2 — Oracle Cloud Always Free Ampere A1 VM (ARM64)

1. **Provision VM (Always Free tier):**
   - Shape: `VM.Standard.A1.Flex` (`2 OCPUs`, `12 GB RAM`, Ubuntu 24.04 ARM64).
   - Attach a **120 GB Block Volume** (within Always Free 200 GB total storage allowance) for DuckDB disk spilling.
   - Open ingress ONLY for TCP `22` (SSH, restricted to your IP), TCP `80`, TCP `443`, and UDP `443` (HTTP/3) in the Oracle VCN Security List + `ufw`/`iptables`. **Do NOT open port `8000` publicly.**
2. **Format & Mount 120 GB Spill Volume at `/mnt/spill`:**
   ```bash
   sudo mkfs.ext4 /dev/sdb
   sudo mkdir -p /mnt/spill
   echo "/dev/sdb /mnt/spill ext4 defaults,nofail 0 2" | sudo tee -a /etc/fstab
   sudo mount -a
   sudo chown -R 10001:10001 /mnt/spill
   ```
3. **Install Docker Engine + Compose plugin on Ubuntu ARM64**, clone/copy this repo, create `deploy/oracle/.env.oracle` from `.env.oracle.example`, and start:
   ```bash
   cd deploy/oracle
   docker compose build --pull
   docker compose up -d
   docker compose ps
   curl -fsS https://<oracle-public-ip>.sslip.io/health
   ```
4. **Verify Health JSON** reports `activeJobs: 0`, `queuedJobs: 0`, `maxConcurrentJobs: 1`, `memoryLimit: "8GB"`, `maxTempDirSize: "110GB"`, and `spillDisk.freeGb` reflecting `/mnt/spill`.

---

## 5. Step 3 — Vercel Frontend (`apps/web`)

1. Import the repository in Vercel and set **Root Directory** to `apps/web` (Framework Preset: **Vite**). `apps/web/vercel.json` handles SPA rewrites (`/jobs/:id` -> `/index.html`) and security headers automatically.
2. Add Environment Variable:
   - `VITE_API_BASE_URL=https://qanalysis-edge.<your-subdomain>.workers.dev`
3. Deploy and copy your exact `https://<app>.vercel.app` URL back into:
   - `apps/edge/wrangler.jsonc` (`ALLOWED_ORIGINS`) -> redeploy Worker.
   - `cloudflare/r2-cors.json` -> re-run `npx wrangler r2 bucket cors set`.

---

## 6. Ongoing Operational Checklist
- Rotate `WORKER_SHARED_SECRET` and `PII_HASH_SALT_SECRET` independently.
- Keep `MAX_CONCURRENT_JOBS=1` on the 12 GB VM; monitor `curl https://<engine-domain>/health` for `activeJobs`, `queuedJobs`, and `spillDisk.freeGb`.
- Periodically verify `npx wrangler r2 bucket lifecycle list qanalysis-temp-datasets` and Worker Cron execution logs in Cloudflare Observability (`cron_expiry_cleanup`).
