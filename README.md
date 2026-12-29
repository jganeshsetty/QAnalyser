# QAnalysis — Privacy-First, Out-of-Core Data Profiling & Cleaning Platform

QAnalysis processes messy single files, nested multi-file folders, and `.zip` archives into clean, analysis-ready datasets (Zstd Parquet + CSV + JSON/PDF Audit Report) with **zero raw rows sent to any LLM** (deterministic cleaning with an optional metadata-only Gemini Critic) and a verifiable **SHA-256 cryptographic lineage chain**.

## Key Capabilities & Privacy Guarantees
- **Browser Pre-Upload Inspection:** Reads only the first `256 KB` locally to preview rows/columns, rename or exclude columns, and set analysis goals (`BI & Dashboards`, `ML Modeling`, `Strict Privacy`, `Quick Hygiene`) before upload.
- **Deterministic Out-of-Core DuckDB Engine:** Streams cleaning in 4 passes (Profile → Whitelisted Plan → Execute → Verify & Export) with disk-spilling storage.
- **Optional Metadata-Only Gemini Critic:** When `LLM_PROVIDER=gemini` is configured, inspects **only** aggregated metadata & audit stats (never raw dataset rows) after cleaning to catch semantic errors and re-run safely from raw input (`max 2` iterations). When unset (`none`), runs 100% deterministically with `0` AI calls.
- **Salted SHA-256 PII Protection:** Automatically detects sensitive fields (`email`, `phone`, `ssn`, `credit_card`, `ip_address`, `date_of_birth`, `api_key`) and applies salted SHA-256 hashing by default.
- **Plain-Language & Print/PDF Reports:** Generates a complete, non-duplicated cleaning summary with optional **Analyst Notes**, quality gates, column health, and SHA-256 manifests.
- **12-Hour Active Purge / 24-Hour S3 Fallback:** Uploaded raw files and cleaned artifacts auto-expire from Amazon S3.

---

## Scaling Tiers & Current Cloud Status

| Dataset Size | Compute Tier | Current Status |
|---|---|---|
| **< 1 GB** *(CSV, Parquet, `.zip`)* | **AWS EC2 `t4g.micro` (ARM64)** | **Live** (`450 MB` DuckDB limit, `10 GB` EBS spill). |
| **1 GB – 100 GB** | **AWS Batch Spot (`r7gd.2xlarge`, 64 GiB RAM, 474 GB NVMe)** | **Configured, awaiting AWS quota:** All AWS Batch resources (`qanalyser-spot-ce`, `qanalyser-spot-queue`, `qanalyser-engine-large`) are provisioned, but **AWS is not currently accepting the Spot vCPU quota increase request** (`L-34B43A08`). |
| **> 100 GB** | **Local Workstation Setup (GitHub)** | **Supported locally** — clone this repo and run the DuckDB out-of-core engine directly on your laptop/workstation (instructions below). |

---

## AWS Architecture
- **Frontend (`apps/web`) — AWS Amplify Hosting:** React 19 + Vite + Tailwind CSS v4 with Light & Dark mode, guided auto-scroll during analysis, and direct S3 multipart uploads (`file.slice()`).
- **Unified API & Engine (`apps/engine`, `deploy/aws/`) — AWS EC2 `t4g.micro` ARM64:** Python 3.12 + FastAPI + Uvicorn + Caddy HTTPS (`:443` → `:8000`), WAL SQLite metadata store (never stores raw rows), and DuckDB Pass 1–4 engine.
- **Object Storage — Amazon S3:** Short-lived SigV4 presigned URLs via EC2 IAM Role, Block Public Access, strict CORS ([s3-cors.json](./deploy/aws/s3-cors.json)), and 24-hour auto-delete lifecycle ([s3-lifecycle.json](./deploy/aws/s3-lifecycle.json)).
- **CI/CD (`.github/workflows/cd.yml`):** Keyless AWS OIDC + SSM deployment to EC2 and ARM64 image push to Amazon ECR.

---

## Running `> 100 GB` Datasets Locally (Laptop / Workstation)

For datasets larger than `100 GB` (or when you prefer 100% local processing with no upload time), run QAnalysis directly on your machine:

### 1. Prerequisites
- **Python 3.12+**, **Node.js 20+**, and **`uv`** (or `pip`)
- Free disk space: **`~2.5×`–`3×` your dataset size** for DuckDB out-of-core spill & Zstd Parquet output

### 2. Clone & Install
```powershell
git clone https://github.com/jganeshsetty/QAnalyser.git
cd QAnalyser
npm install
uv venv apps/engine/.venv
uv pip install --python apps/engine/.venv/Scripts/python.exe -e "apps/engine[dev]"
```

### 3. Configure Out-of-Core Limits for Large Datasets
Set environment variables before starting the API so DuckDB uses your available RAM and a fast local SSD spill directory:
```powershell
$env:STORAGE_MODE="local"
$env:DUCKDB_MEMORY_LIMIT="8GB"          # Adjust to ~60% of your system RAM
$env:DUCKDB_THREADS="4"
$env:DUCKDB_MAX_TEMP_DIR_SIZE="250GB"   # Ensure enough free disk space
$env:DUCKDB_TEMP_DIR="D:\qanalysis_spill"
```

### 4. Start Local Engine & Web UI
```powershell
# Terminal 1 — Start Python Analytical Engine (http://127.0.0.1:8000)
npm run dev:api

# Terminal 2 — Start Web UI (http://localhost:5173)
npm run dev:web
```
Open `http://localhost:5173/workspace`, upload your `> 100 GB` file or folder, and run the full 4-pass cleaning pipeline locally.

---

## Workspace Layout
- `packages/contracts/` — Shared Zod v4 schemas & TypeScript contracts.
- `apps/web/` — React 19 + Vite + Tailwind CSS v4 frontend.
- `apps/engine/` — Unified FastAPI API (`qengine.aws_api:app`), SQLite WAL store (`aws_db.py`), S3/local storage (`storage.py`), and DuckDB Pass 1–4 engine.
- `deploy/aws/` — `docker-compose.yml`, `Caddyfile`, `.env.aws.example`, `s3-lifecycle.json`, `s3-cors.json`.
- `docs/` — [ARCHITECTURE.md](./docs/ARCHITECTURE.md) and [DEPLOY_RUNBOOK.md](./docs/DEPLOY_RUNBOOK.md).
