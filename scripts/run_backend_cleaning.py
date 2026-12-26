"""Backend-only runner: upload a raw dataset to QAnalysis FastAPI, clean it, and download artifacts."""

from __future__ import annotations

import argparse
import json
import mimetypes
import shutil
import sys
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parent.parent
ENGINE_SRC = REPO_ROOT / "apps" / "engine" / "src"
if str(ENGINE_SRC) not in sys.path:
    sys.path.insert(0, str(ENGINE_SRC))

from qengine.aws_api import create_aws_app  # noqa: E402
from qengine.config import EngineSettings  # noqa: E402


def _guess_content_type(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".csv":
        return "text/csv"
    if ext == ".tsv":
        return "text/tab-separated-values"
    if ext == ".parquet":
        return "application/vnd.apache.parquet"
    if ext in (".xlsx", ".xls"):
        return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    if ext in (".json", ".jsonl", ".ndjson"):
        return "application/json"
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or "application/octet-stream"


def run_one(dataset_path: Path, out_root: Path, *, mode: str = "auto_apply", timeout_s: int = 300) -> dict:
    if not dataset_path.is_file():
        raise FileNotFoundError(f"Dataset not found: {dataset_path}")

    stem = dataset_path.stem
    dest_dir = out_root / stem
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)

    raw_bytes = dataset_path.read_bytes()
    content_type = _guess_content_type(dataset_path)

    with tempfile.TemporaryDirectory(prefix="qbench_") as tmp:
        tmp_path = Path(tmp)
        cfg = EngineSettings(
            environment="development",
            storage_mode="local",
            local_storage_dir=str(tmp_path / "storage"),
            sqlite_db_path=str(tmp_path / "db" / "jobs.sqlite"),
            duckdb_temp_dir=str(tmp_path / "spill"),
            duckdb_memory_limit="1GB",
            duckdb_threads=2,
            pii_hash_salt_secret="benchmark_salt_secret_0123456789",
            max_concurrent_jobs=1,
            allowed_origins="http://testserver",
        )
        app = create_aws_app(cfg)

        t0 = time.perf_counter()
        with TestClient(app) as client:
            # 1. Create job
            create_resp = client.post(
                "/api/jobs",
                json={
                    "datasetName": stem,
                    "mode": mode,
                    "files": [
                        {
                            "relativePath": dataset_path.name,
                            "sizeBytes": len(raw_bytes),
                            "contentType": content_type,
                        }
                    ],
                },
            )
            if create_resp.status_code != 201:
                raise RuntimeError(f"POST /api/jobs failed ({create_resp.status_code}): {create_resp.text[:400]}")
            created = create_resp.json()
            job_id = created["job"]["id"]
            job_token = created["jobToken"]
            file_id = created["files"][0]["id"]
            headers = {"Authorization": f"Bearer {job_token}"}

            # 2. Init upload
            init_resp = client.post(
                f"/api/jobs/{job_id}/uploads/init",
                headers=headers,
                json={"fileId": file_id},
            )
            if init_resp.status_code != 200:
                raise RuntimeError(f"uploads/init failed ({init_resp.status_code}): {init_resp.text[:400]}")
            init_data = init_resp.json()
            part_size = int(init_data["partSizeBytes"])
            total_parts = int(init_data["totalParts"])

            # 3. Upload bytes in part_size chunks
            parts = []
            for pn in range(1, total_parts + 1):
                start = (pn - 1) * part_size
                end = min(len(raw_bytes), start + part_size)
                chunk = raw_bytes[start:end]
                put_resp = client.put(
                    f"/api/jobs/{job_id}/uploads/local/{file_id}/{pn}",
                    headers=headers,
                    content=chunk,
                )
                if put_resp.status_code != 200:
                    raise RuntimeError(f"upload part {pn} failed ({put_resp.status_code}): {put_resp.text[:400]}")
                parts.append({"partNumber": pn, "etag": put_resp.json()["etag"]})

            # 4. Complete upload (triggers Pass 1 + Pass 2, and Passes 3-5 in auto_apply)
            comp_resp = client.post(
                f"/api/jobs/{job_id}/uploads/complete",
                headers=headers,
                json={"fileId": file_id, "parts": parts},
            )
            if comp_resp.status_code != 200:
                raise RuntimeError(f"uploads/complete failed ({comp_resp.status_code}): {comp_resp.text[:400]}")

            # 5. Poll until completed/failed (auto-approve if review_rules mode)
            deadline = time.monotonic() + timeout_s
            detail = None
            approved_once = False
            while time.monotonic() < deadline:
                poll = client.get(f"/api/jobs/{job_id}", headers=headers)
                if poll.status_code != 200:
                    raise RuntimeError(f"GET /api/jobs/{job_id} failed ({poll.status_code}): {poll.text[:300]}")
                detail = poll.json()
                status = detail["job"]["status"]
                if status == "awaiting_review" and not approved_once:
                    recipe = detail.get("recipe") or {}
                    rules = recipe.get("rules") or []
                    app_resp = client.post(
                        f"/api/jobs/{job_id}/recipe/approve",
                        headers=headers,
                        json={"rules": rules},
                    )
                    if app_resp.status_code != 200:
                        raise RuntimeError(f"recipe/approve failed ({app_resp.status_code}): {app_resp.text[:400]}")
                    approved_once = True
                elif status == "completed":
                    break
                elif status in ("failed", "cancelled", "expired"):
                    err_code = detail["job"].get("errorCode")
                    err_msg = detail["job"].get("errorMessage")
                    raise RuntimeError(f"Job ended in {status}: {err_code} - {err_msg}")
                time.sleep(0.25)
            else:
                raise TimeoutError(f"Job {job_id} timed out after {timeout_s}s")

            # 6. Download artifacts
            dl_resp = client.get(f"/api/jobs/{job_id}/downloads", headers=headers)
            if dl_resp.status_code != 200:
                raise RuntimeError(f"downloads failed ({dl_resp.status_code}): {dl_resp.text[:400]}")
            dl_info = dl_resp.json()

            def _fetch_to(url: str | None, target: Path) -> bool:
                if not url:
                    return False
                rel = url.replace("http://testserver", "")
                r = client.get(rel, headers=headers)
                if r.status_code != 200:
                    raise RuntimeError(f"Download {rel} failed ({r.status_code})")
                target.write_bytes(r.content)
                return True

            parquet_saved = []
            for idx, pf in enumerate(dl_info.get("parquetFiles") or []):
                fname = pf.get("fileName") or f"part-{idx:04d}.parquet"
                t = dest_dir / fname
                _fetch_to(pf.get("downloadUrl"), t)
                parquet_saved.append(t.name)

            has_csv = _fetch_to(dl_info.get("csvDownloadUrl"), dest_dir / "cleaned.csv")
            has_bundle = _fetch_to(
                dl_info.get("bundleDownloadUrl"),
                dest_dir / (dl_info.get("bundleFileName") or f"{stem}-cleaned.zip"),
            )
            has_audit = _fetch_to(dl_info.get("auditReportUrl"), dest_dir / "audit-report.json")

            elapsed = round(time.perf_counter() - t0, 2)
            meta = {
                "dataset": dataset_path.name,
                "datasetPath": str(dataset_path.resolve()),
                "outputDir": str(dest_dir.resolve()),
                "jobId": job_id,
                "elapsedSeconds": elapsed,
                "parquetFiles": parquet_saved,
                "hasCsv": has_csv,
                "hasBundle": has_bundle,
                "hasAuditReport": has_audit,
                "status": "completed",
            }
            (dest_dir / "run_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
            print(
                f"[OK] {dataset_path.name} -> {dest_dir.name} ({elapsed:.2f}s) | "
                f"parquet={len(parquet_saved)} csv={has_csv} zip={has_bundle} audit={has_audit}"
            )
            return meta


def main() -> int:
    parser = argparse.ArgumentParser(description="Run QAnalysis backend cleaning on dataset(s).")
    parser.add_argument("target", help="Path to dataset file OR 'all' to run tests/benchmark_datasets/*")
    parser.add_argument("--out-dir", default="tests/outputs", help="Output directory root")
    parser.add_argument("--mode", default="auto_apply", choices=["auto_apply", "review_rules"])
    parser.add_argument("--timeout", type=int, default=300)
    args = parser.parse_args()

    out_root = Path(args.out_dir)
    if args.target == "all":
        ds_dir = Path("tests/benchmark_datasets")
        files = sorted(
            p for p in ds_dir.iterdir()
            if p.is_file() and p.suffix.lower() in {".csv", ".tsv", ".parquet", ".xlsx", ".xls", ".json", ".jsonl"}
        )
    else:
        files = [Path(args.target)]

    failures = 0
    for f in files:
        try:
            run_one(f, out_root, mode=args.mode, timeout_s=args.timeout)
        except Exception as exc:
            failures += 1
            print(f"[FAIL] {f.name}: {exc}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
