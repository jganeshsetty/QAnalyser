# QAnalysis — Privacy-First, All-AWS Data Profiling & Cleaning Platform

QAnalysis processes single files and nested multi-file folders in the cloud so client laptops perform zero heavy compute. Every transformation is explainable, schema-validated, and bound by a verifiable **SHA-256 cryptographic lineage chain**.

## AWS Architecture (Under $80 / 6 Months on `t4g.micro` 24/7)
- **Frontend (`apps/web`) — AWS Amplify Hosting (`$0/mo`):** React 19 + Vite + Tailwind CSS v4 interface with automatic Git-based deploys via [amplify.yml](./amplify.yml) and memory-flat multipart uploads directly to Amazon S3 (`file.slice()`, `2 files × 3 parts` bounded concurrency).
- **Unified API & Engine (`apps/engine`, `deploy/aws/`) — AWS EC2 `t4g.micro` ARM64:** Python 3.12 + FastAPI + Uvicorn + Caddy automatic Let's Encrypt HTTPS (`:443` → internal `:8000`), WAL SQLite metadata store on EBS (`$0/mo`, never stores raw rows), Concurrency-1 FIFO asyncio queue, hourly 12-hour artifact expiry sweep, and out-of-core **DuckDB + Zstd Parquet** Pass 1–4 pipeline.
- **Object Storage — Amazon S3:** Short-lived SigV4 presigned URLs via the EC2 **IAM Role** (zero static AWS keys on disk), Block Public Access enabled, strict Amplify CORS ([s3-cors.json](./deploy/aws/s3-cors.json)), and mandatory **24-hour auto-delete + stale multipart abort** lifecycle ([s3-lifecycle.json](./deploy/aws/s3-lifecycle.json)).
- **CI/CD (`.github/workflows/cd.yml`):** Every push to `main` runs TS & Python tests, then deploys EC2 via **keyless AWS OIDC + SSM** (no SSH port 22 or static AWS keys in GitHub).

## Workspace Layout
- `packages/contracts/` — Shared Zod v4 schemas & TypeScript contracts.
- `apps/web/` — React 19 + Vite + Tailwind CSS v4 frontend (deployed on AWS Amplify).
- `apps/engine/` — Unified FastAPI API (`qengine.aws_api:app`), SQLite WAL store (`aws_db.py`), S3 backend (`storage.py`), and DuckDB Pass 1–4 engine.
- `deploy/aws/` — `docker-compose.yml`, `Caddyfile`, `.env.aws.example`, `s3-lifecycle.json`, and `s3-cors.json`.
- `amplify.yml` — AWS Amplify monorepo build spec.
- `.github/workflows/cd.yml` — GitHub Actions CI/CD workflow.
- `docs/` — [ARCHITECTURE.md](./docs/ARCHITECTURE.md) and [DEPLOY_RUNBOOK.md](./docs/DEPLOY_RUNBOOK.md).

## Quick Local Commands
```powershell
# 1. Install dependencies
npm install
uv venv apps/engine/.venv
uv pip install --python apps/engine/.venv/Scripts/python.exe -e "apps/engine[dev]"

# 2. Build, typecheck & test everything
npm run build
npm run typecheck
npm run test:ts
apps\engine\.venv\Scripts\pytest.exe apps/engine/tests -v

# 3. Run local dev stack (two terminals)
npm run dev:api   # http://127.0.0.1:8000
npm run dev:web   # http://localhost:5173 (proxies /api -> 8000)
```

For the exact AWS Console & GitHub Settings setup checklist, see [docs/DEPLOY_RUNBOOK.md](./docs/DEPLOY_RUNBOOK.md).
