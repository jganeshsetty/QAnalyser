<div align="center">

# QAnalysis (QAnalyser)

**Privacy-First Cloud Data Cleaning SaaS**

Turn messy CSVs, Excel workbooks, and multi-file `.zip` folders into clean, analysis-ready datasets (`> 90%` verified accuracy) with plain-English reports — **without sending raw data rows to any LLM**.

[![Stack](https://img.shields.io/badge/Stack-React%2019%20%7C%20FastAPI%20%7C%20DuckDB-111111)](#architecture)
[![Cloud](https://img.shields.io/badge/Cloud-AWS%20Amplify%20%2B%20EC2%20%2B%20S3-111111)](#scaling-tiers--cloud-status)
[![Privacy](https://img.shields.io/badge/Privacy-0%20Raw%20Rows%20to%20AI%20%C2%B7%2012h%20Auto--Delete-111111)](#privacy--security-by-design)

</div>

---

## What Is QAnalysis?

**QAnalysis** is a zero-setup **data cleaning SaaS product** built for analysts, students, researchers, and small teams who need clean data quickly without fighting spreadsheets that freeze or leaking private records to AI chatbots.

- **Best for CSV & Excel (`.xlsx`) datasets:** Upload a `.csv` directly or pack spreadsheets and folders into a **`.zip` archive under 1 GB** for fast upload and automatic per-table cleaning.
- **`> 90%` Verified Cleaning Accuracy:** Runs deterministic out-of-core DuckDB SQL passes to remove exact duplicates, convert error strings (`N/A`, `ERROR`, `#VALUE!`) to SQL `NULL`, standardize dates (`YYYY-MM-DD`), preserve decimals/leading zeros, fix casing/typos, mask PII, and recover missing values safely using exact math equations (`price × quantity = total`) when verified across the full table.
- **Zero-Raw-Row AI Review (Optional):** If enabled (`LLM_PROVIDER=gemini`), the metadata-only **Advisor & Critic** checks aggregated column stats (never raw cell values), catches semantic mistakes, and safely rewinds from raw input (bounded to max 2 iterations).
- **Clear Downloads & Plain-English Report:** Exports one ZIP bundle containing `cleaned.csv`, Zstd-compressed `cleaned.parquet`, `audit-report.json`, Print/PDF summary with **Editable Report Notes**, and `MANIFEST_SHA256.txt`.

---

## SaaS Interface Preview

| SaaS Landing & Guided Quick Start | Clean Results, Quality Checks & Downloads |
| :---: | :---: |
| ![QAnalysis SaaS Landing Page](docs/screenshots/qanalysis-saas-hero.jpg) | ![QAnalysis Clean Results and Activity Log](docs/screenshots/qanalysis-clean-results.png) |

---

## Privacy & Security by Design

1. **Instant `256 KB` Browser Preview:** Inspects column names, rough types, and formatting locally in your browser before uploading so you can rename headers or drop sensitive columns right away.
2. **Encrypted Cloud Transfers & Direct S3 Chunks:** Files stream directly over HTTPS using short-lived pre-signed URLs (`file.slice()`).
3. **Zero Raw Rows Exposed to LLMs:** All statistical checks, PII regex/Luhn scans, and SQL cleaning run strictly inside your isolated DuckDB worker (`rawRowsIncluded: 0`).
4. **Automatic 12-Hour / 24-Hour Purge:** Uploaded raw datasets and cleaned downloads auto-delete after 12 hours, backed by a 24-hour S3 lifecycle expiration rule.

---

## Scaling Tiers & Cloud Status

| Dataset Size | Compute Tier | Status |
| :--- | :--- | :--- |
| **`< 1 GB`** *(CSV, Excel, `.zip`)* | **Live Cloud SaaS** — AWS EC2 `t4g.micro` (ARM64, `450 MB` DuckDB limit, `10 GB` spill disk) | **Live & Active** — recommended for everyday datasets (`> 90%` accuracy). |
| **`1 GB – 100 GB`** | **AWS Batch Spot (`r7gd.2xlarge`, 64 GiB RAM, 474 GB NVMe)** | **Configured, awaiting AWS quota** — Spot queues & ECR image are configured, but **AWS is not currently accepting the Spot vCPU quota increase request**. |
| **`> 100 GB`** | **Local Workstation Mode (GitHub)** | **Available now** — follow the step-by-step guide below to run QAnalysis out-of-core on your own machine with zero upload limits. |

---

## Quick Start for Local Development

```bash
git clone https://github.com/jganeshsetty/QAnalyser.git
cd QAnalyser
npm install

# Python 3.12+ engine environment (using uv)
uv venv apps/engine/.venv
# Windows PowerShell:
uv pip install --python apps/engine/.venv/Scripts/python.exe -e "apps/engine[dev]"
# macOS / Linux:
# uv pip install --python apps/engine/.venv/bin/python -e "apps/engine[dev]"
```

Run both servers locally in two terminals:

```powershell
# Terminal 1 — FastAPI + DuckDB Engine (http://127.0.0.1:8000)
$env:STORAGE_MODE="local"
npm run dev:api

# Terminal 2 — React SaaS Frontend (http://localhost:5173)
npm run dev:web
```

---

## Guide: Processing Datasets Larger Than `100 GB` Locally

Because uploading `100 GB+` over standard internet is slow and AWS Spot quota requests are not currently approved, run QAnalysis directly on your laptop or workstation using DuckDB's **disk-spilling (out-of-core)** engine.

### 1. System Requirements
- **Node.js `>= 22.18`**, **Python `3.12+`**, and **`uv`** (or `pip`)
- **Free SSD space:** at least **`2.5×` to `3×` your dataset size** on a fast drive for DuckDB temporary spill files and Zstd Parquet exports
- **RAM:** `8 GB+` recommended (`16 GB+` for faster multi-million-row sorting/deduplication)

### 2. Configure Out-of-Core Limits

Set environment variables so DuckDB uses ~60% of your RAM safely and spills heavy joins/sorts directly to disk instead of crashing:

**Windows (PowerShell):**
```powershell
$env:STORAGE_MODE="local"
$env:DUCKDB_MEMORY_LIMIT="8GB"           # Set to ~60% of your system RAM
$env:DUCKDB_THREADS="4"                  # Match physical CPU cores
$env:DUCKDB_MAX_TEMP_DIR_SIZE="350GB"    # Set higher than 2.5x your dataset size
$env:DUCKDB_TEMP_DIR="D:\qanalysis_spill" # Point to your SSD drive with max free space
```

**macOS / Linux (Bash/Zsh):**
```bash
export STORAGE_MODE="local"
export DUCKDB_MEMORY_LIMIT="8GB"
export DUCKDB_THREADS="4"
export DUCKDB_MAX_TEMP_DIR_SIZE="350GB"
export DUCKDB_TEMP_DIR="/tmp/qanalysis_spill"
```

*(Optional) To enable the metadata-only Gemini Advisor/Critic locally, also set:*
```powershell
$env:LLM_PROVIDER="gemini"
$env:GEMINI_API_KEY="your-google-ai-studio-key"
```

### 3. Choose Option A (Local Web SaaS UI) or Option B (Direct CLI)

#### Option A — Use the Local Web SaaS Interface
1. Start the backend and frontend:
   ```bash
   npm run dev:api   # Terminal 1
   npm run dev:web   # Terminal 2
   ```
2. Open **`http://localhost:5173/workspace`**.
3. Drop your `> 100 GB` `.csv`, `.parquet`, `.zip`, or entire folder — everything stays on your machine with full progress tracking, rule review, and Print/PDF report generation.

#### Option B — Run Directly from the CLI (Fastest for `100 GB+` Folders)
Point `qengine run-local` straight at a folder of `.csv`, `.tsv`, `.parquet`, `.json`, or `.jsonl` files (zero browser overhead):

```powershell
apps/engine/.venv/Scripts/qengine.exe run-local `
  --input-dir "D:\datasets\massive_120gb_folder" `
  --output-dir "D:\datasets\massive_cleaned_out" `
  --dataset-name "Massive Enterprise Export"
```

When finished, `D:\datasets\massive_cleaned_out` will contain:
- `cleaned.parquet` (or sharded `part-0000.parquet` Zstd-compressed files)
- `cleaned.csv` (emitted for datasets up to the CSV export cap)
- `audit-report.json` + `fingerprint.json` + `MANIFEST_SHA256.txt` + `*-cleaned.zip` bundle

> **Pro Tip for Huge Raw CSVs (`100 GB+`):** Pre-convert giant raw CSV directories once to compressed Zstd Parquet before repeated experiments using:
> ```powershell
> apps/engine/.venv/Scripts/qengine.exe pack-parquet --input "D:\raw_csvs" --output "D:\packed_parquet"
> ```

---

## Architecture

- **Frontend SaaS UI (`apps/web`, AWS Amplify):** React 19, TypeScript, Vite, Tailwind CSS v4, Light/Dark themes, adaptive `256 KB` browser preflight, guided auto-scroll progress tracker, and printable PDF reports.
- **API & Cleaning Engine (`apps/engine`, AWS EC2 ARM64 + Docker + Caddy):** Python FastAPI + SQLite WAL metadata store + DuckDB out-of-core execution engine (`profiler.py`, `planner_client.py`, `compiler.py`, `executor.py`, `critic.py`, `pii.py`, `lineage.py`).
- **Storage & CI/CD (`deploy/aws/`, `.github/workflows/cd.yml`):** Amazon S3 strict CORS + 24h auto-purge lifecycle, Docker Compose, GitHub Actions OIDC + SSM zero-secret EC2 deployment.

---

## Project Repository Structure

```text
QAnalyser/
├── .github/workflows/          # cd.yml (CI tests + OIDC/SSM EC2 & ECR deployment)
├── packages/contracts/         # Shared Zod v4 & TypeScript schemas + contract tests
├── apps/web/                   # React 19 SaaS frontend, components/, landing/, lib/, test/
├── apps/engine/                # FastAPI server, DuckDB Pass 1–5 modules (qengine/), pytest suites
├── deploy/aws/                 # docker-compose.yml, Caddyfile, S3 CORS & 24h lifecycle rules
├── docs/                       # Architecture docs, screenshots/, runbooks, cleaning learnings
├── scripts/                    # Dataset audit & benchmark CLI helpers
└── package.json                # Monorepo workspace scripts (build, typecheck, test, dev)
```

For deep technical architecture and AWS runbooks, see [docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md) and [docs/DEPLOY_RUNBOOK.md](./docs/DEPLOY_RUNBOOK.md).
