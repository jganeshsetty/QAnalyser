"""End-to-end tests for unified AWS FastAPI API (SQLite + local/S3 storage + DuckDB pipeline)."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from qengine.aws_api import create_aws_app
from qengine.config import EngineSettings


def _make_settings(tmp_path: Path, **overrides: object) -> EngineSettings:
    base = dict(
        environment="development",
        allowed_origins="https://main.example.amplifyapp.com",
        storage_mode="local",
        local_storage_dir=str(tmp_path / "store"),
        sqlite_db_path=str(tmp_path / "qanalysis.db"),
        duckdb_temp_dir=str(tmp_path / "spill"),
        duckdb_memory_limit="256MB",
        duckdb_max_temp_dir_size="2GB",
        duckdb_threads=1,
        max_concurrent_jobs=1,
        pii_hash_salt_secret="a" * 64,
    )
    base.update(overrides)
    return EngineSettings(**base)  # type: ignore[arg-type]


def _wait_for_status(
    client: TestClient, job_id: str, headers: dict[str, str], target: set[str], timeout_s: float = 20.0
) -> dict:
    deadline = time.monotonic() + timeout_s
    last = {}
    while time.monotonic() < deadline:
        resp = client.get(f"/api/jobs/{job_id}", headers=headers)
        assert resp.status_code == 200, resp.text
        last = resp.json()
        if last["job"]["status"] in target:
            return last
        time.sleep(0.1)
    raise AssertionError(f"Timed out waiting for {target}; last={last.get('job', {}).get('status')}")


def test_aws_api_full_lifecycle_review_and_download(tmp_path: Path) -> None:
    app = create_aws_app(_make_settings(tmp_path))
    csv_bytes = (
        "customer_id,email,amount,status\n"
        "1,alice@example.com,100.5,Active\n"
        "2,bob@example.com,N/A,active\n"
        "2,bob@example.com,N/A,active\n"
        "3,carol@example.com,250.0,  PENDING \n"
    ).encode("utf-8")

    with TestClient(app) as client:
        # Health endpoints
        h1 = client.get("/health")
        h2 = client.get("/api/health")
        assert h1.status_code == 200 and h2.status_code == 200
        assert h2.json()["status"] == "ok"
        assert h2.json()["storageMode"] == "local_dev"
        assert h2.json()["maxConcurrentJobs"] == 1

        # Create job
        create_resp = client.post(
            "/api/jobs",
            json={
                "datasetName": "Dirty Test CSV",
                "mode": "review_rules",
                "files": [
                    {
                        "relativePath": "sales/dirty.csv",
                        "sizeBytes": len(csv_bytes),
                        "contentType": "text/csv",
                    }
                ],
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        created = create_resp.json()
        job_id = created["job"]["id"]
        job_token = created["jobToken"]
        file_id = created["files"][0]["id"]
        headers = {"Authorization": f"Bearer {job_token}"}

        # Auth fails closed without valid token
        unauth = client.get(f"/api/jobs/{job_id}")
        assert unauth.status_code == 401
        assert "error" in unauth.json()

        # Init + upload + complete
        init_resp = client.post(
            f"/api/jobs/{job_id}/uploads/init", json={"fileId": file_id}, headers=headers
        )
        assert init_resp.status_code == 200, init_resp.text
        init_data = init_resp.json()
        assert init_data["uploadMode"] == "local_dev"

        put_resp = client.put(
            f"/api/jobs/{job_id}/uploads/local/{file_id}/1",
            content=csv_bytes,
            headers=headers,
        )
        assert put_resp.status_code == 200, put_resp.text
        etag = put_resp.json()["etag"]

        comp_resp = client.post(
            f"/api/jobs/{job_id}/uploads/complete",
            json={"fileId": file_id, "parts": [{"partNumber": 1, "etag": etag}]},
            headers=headers,
        )
        assert comp_resp.status_code == 200, comp_resp.text
        assert comp_resp.json()["allFilesUploaded"] is True
        assert comp_resp.json()["triggered"] is True

        # Wait for Pass 1 profiling + deterministic recipe generation
        detail = _wait_for_status(client, job_id, headers, {"awaiting_review", "failed"})
        assert detail["job"]["status"] == "awaiting_review", detail["job"].get("errorMessage")
        assert detail["fingerprint"] is not None
        assert detail["recipe"] is not None
        rules = detail["recipe"]["recipe"]["rules"]
        assert len(rules) > 0

        # Approve recipe -> Pass 3 + Pass 4
        approve_resp = client.post(
            f"/api/jobs/{job_id}/recipe/approve",
            json={"rules": rules},
            headers=headers,
        )
        assert approve_resp.status_code == 200, approve_resp.text
        assert approve_resp.json()["approved"] is True

        completed = _wait_for_status(client, job_id, headers, {"completed", "failed"})
        assert completed["job"]["status"] == "completed", completed["job"].get("errorMessage")
        assert completed["audit"] is not None
        assert completed["audit"]["execution"]["rawRowsSentToLlm"] == 0
        assert len(completed["audit"]["lineage"]["lineageChainSha256"]) == 64

        # Download URLs + artifact retrieval (Parquet, CSV, ZIP bundle, Audit JSON)
        dl_resp = client.get(f"/api/jobs/{job_id}/downloads", headers=headers)
        assert dl_resp.status_code == 200, dl_resp.text
        dl_data = dl_resp.json()
        assert len(dl_data["parquetFiles"]) >= 1
        assert dl_data["csvDownloadUrl"] is not None
        assert dl_data["bundleDownloadUrl"] is not None
        csv_url = dl_data["csvDownloadUrl"].replace("http://testserver", "")
        csv_resp = client.get(csv_url, headers=headers)
        assert csv_resp.status_code == 200
        assert "text/csv" in csv_resp.headers.get("content-type", "")
        bundle_url = dl_data["bundleDownloadUrl"].replace("http://testserver", "")
        bundle_resp = client.get(bundle_url, headers=headers)
        assert bundle_resp.status_code == 200
        assert "application/zip" in bundle_resp.headers.get("content-type", "")
        report_url = dl_data["auditReportUrl"].replace("http://testserver", "")
        report_resp = client.get(report_url, headers=headers)
        assert report_resp.status_code == 200
        assert report_resp.json()["jobId"] == job_id

        # Lookup + cancel cleanup
        lookup_resp = client.post(
            "/api/jobs/lookup",
            json={"credentials": [{"jobId": job_id, "jobToken": job_token}]},
        )
        assert lookup_resp.status_code == 200
        assert len(lookup_resp.json()["jobs"]) == 1

        cancel_resp = client.delete(f"/api/jobs/{job_id}", headers=headers)
        assert cancel_resp.status_code == 200
        assert cancel_resp.json()["status"] == "cancelled"


def test_aws_api_blocks_local_mode_in_production(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="forbidden"):
        create_aws_app(_make_settings(tmp_path, environment="production", storage_mode="local"))


def test_aws_s3_config_requires_bucket_name() -> None:
    cfg = EngineSettings(storage_mode="s3", aws_region="us-east-1", s3_bucket_name="")
    with pytest.raises(ValueError, match="S3_BUCKET_NAME"):
        cfg.require_s3_config()
