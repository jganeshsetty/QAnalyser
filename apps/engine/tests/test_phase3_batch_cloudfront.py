"""Unit and integration tests for Phase 3 (AWS Batch Spot, callbacks, CloudFront, pack-parquet CLI)."""

from __future__ import annotations

import base64
import json
import time
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import duckdb
import pytest
from fastapi.testclient import TestClient

from qengine.aws_api import create_aws_app
from qengine.batch import (
    CALLBACK_SIGNATURE_HEADER,
    CALLBACK_TIMESTAMP_HEADER,
    estimate_effective_dataset_bytes,
    should_dispatch_to_batch,
    sign_worker_callback,
    verify_worker_callback,
    write_batch_job_spec,
)
from qengine.batch_worker import _STOP_EVENT, run_batch_task
from qengine.cli import pack_parquet_all_varchar
from qengine.cloudfront import sign_cloudfront_download_url
from qengine.config import EngineSettings
from qengine.models import CleaningRecipe, DatasetFingerprint, InputManifestFile, SafetyGuarantee
from qengine.storage import LocalStorageBackend


def _make_rsa_pem_pair() -> tuple[str, object]:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    return pem, priv.public_key()


def _signed_headers(secret: str, payload: dict) -> tuple[bytes, dict[str, str]]:
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    ts = str(int(time.time()))
    sig = sign_worker_callback(secret, ts, body)
    return body, {
        "Content-Type": "application/json",
        CALLBACK_TIMESTAMP_HEADER: ts,
        CALLBACK_SIGNATURE_HEADER: sig,
    }


def test_batch_routing_and_hmac_replay_guard() -> None:
    files_gz = [{"fileFormat": "gz", "sizeBytes": 300 * 1024 * 1024}]  # 1.35 GB eff
    files_zip = [{"fileFormat": "zip", "sizeBytes": 400 * 1024 * 1024}]  # 1.40 GB eff
    files_small = [{"fileFormat": "csv", "sizeBytes": 200 * 1024 * 1024}]
    assert estimate_effective_dataset_bytes(files_gz) == int(300 * 1024 * 1024 * 4.5)
    assert estimate_effective_dataset_bytes(files_zip) == int(400 * 1024 * 1024 * 3.5)

    cfg_off = EngineSettings(storage_mode="s3", s3_bucket_name="b")
    assert should_dispatch_to_batch(cfg_off, files_gz) is False

    cfg_local = EngineSettings(
        storage_mode="local",
        batch_job_queue="q",
        batch_job_definition="jd",
        worker_callback_secret="s" * 32,
    )
    assert should_dispatch_to_batch(cfg_local, files_gz) is False

    cfg_on = EngineSettings(
        storage_mode="s3",
        s3_bucket_name="b",
        batch_job_queue="q",
        batch_job_definition="jd",
        worker_callback_secret="s" * 32,
        batch_dispatch_threshold_bytes=1024 * 1024 * 1024,
    )
    assert should_dispatch_to_batch(cfg_on, files_gz) is True
    assert should_dispatch_to_batch(cfg_on, files_zip) is True
    assert should_dispatch_to_batch(cfg_on, files_small) is False

    # HMAC verification & replay protection
    body = b'{"event":"progress","progress":50}'
    now = 1_700_000_000.0
    ts = str(int(now))
    sig = sign_worker_callback("sec", ts, body)
    assert verify_worker_callback("sec", ts, sig, body, now_epoch=now + 10) is True
    assert verify_worker_callback("sec", ts, sig, body + b" ", now_epoch=now + 10) is False
    assert verify_worker_callback("wrong", ts, sig, body, now_epoch=now + 10) is False
    assert verify_worker_callback("sec", ts, sig, body, now_epoch=now + 301) is False
    assert verify_worker_callback("sec", "not-a-ts", sig, body, now_epoch=now) is False


def test_cloudfront_signed_url_cryptographically_valid() -> None:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding

    pem, pub = _make_rsa_pem_pair()
    now = 1_700_000_000.0
    url = sign_cloudfront_download_url(
        domain="https://d12345.cloudfront.net/",
        key_pair_id="KEXAMPLE123",
        private_key_pem=pem,
        object_key="clean/job-1/part-0000.parquet",
        file_name="part 0000.parquet",
        content_type="application/vnd.apache.parquet",
        expires_in=3600,
        now_epoch=now,
    )
    parsed = urlparse(url)
    assert parsed.scheme == "https"
    assert parsed.netloc == "d12345.cloudfront.net"
    assert parsed.path == "/clean/job-1/part-0000.parquet"
    q = parse_qs(parsed.query)
    assert q["Key-Pair-Id"] == ["KEXAMPLE123"]
    assert q["Expires"] == [str(int(now) + 3600)]
    sig_cf = q["Signature"][0]
    assert "+" not in sig_cf and "=" not in sig_cf and "/" not in sig_cf
    sig_raw = base64.b64decode(sig_cf.replace("-", "+").replace("_", "=").replace("~", "/"))

    resource_part = url.split("&Expires=")[0]
    policy = json.dumps(
        {
            "Statement": [
                {
                    "Resource": resource_part,
                    "Condition": {"DateLessThan": {"AWS:EpochTime": int(now) + 3600}},
                }
            ]
        },
        separators=(",", ":"),
    ).encode("utf-8")
    # Raises InvalidSignature if anything does not match CloudFront canned policy spec.
    pub.verify(sig_raw, policy, padding.PKCS1v15(), hashes.SHA1())


def test_worker_callback_endpoint_auth_and_state_machine(tmp_path: Path) -> None:
    secret = "cb_secret_" + "a" * 32
    store_dir = tmp_path / "store"
    # Unconfigured callback must fail closed with 503.
    app_off = create_aws_app(
        EngineSettings(
            environment="development",
            storage_mode="local",
            local_storage_dir=str(store_dir),
            sqlite_db_path=str(tmp_path / "off.db"),
            duckdb_temp_dir=str(tmp_path / "spill"),
            pii_hash_salt_secret="p" * 64,
        )
    )
    with TestClient(app_off) as c:
        assert c.get("/health").json()["batchEnabled"] is False
        assert c.get("/health").json()["cloudfrontEnabled"] is False
        assert c.post("/internal/jobs/j1/worker-callback", json={"event": "progress"}).status_code == 503

    cfg = EngineSettings(
        environment="development",
        storage_mode="local",
        local_storage_dir=str(store_dir),
        sqlite_db_path=str(tmp_path / "on.db"),
        duckdb_temp_dir=str(tmp_path / "spill"),
        pii_hash_salt_secret="p" * 64,
        batch_job_queue="q",
        batch_job_definition="jd",
        worker_callback_secret=secret,
    )
    app = create_aws_app(cfg)
    storage = LocalStorageBackend(store_dir)
    with TestClient(app) as c:
        assert c.get("/health").json()["batchEnabled"] is True
        csv_bytes = b"id,city,val\n1,austin,1.5\n2,dallas,2.5\n"
        cr = c.post(
            "/api/jobs",
            json={
                "datasetName": "cb_job",
                "mode": "review_rules",
                "files": [{"relativePath": "a.csv", "sizeBytes": len(csv_bytes), "contentType": "text/csv"}],
            },
        )
        assert cr.status_code == 201
        job_id = cr.json()["job"]["id"]
        hdr = {"Authorization": f"Bearer {cr.json()['jobToken']}"}

        # Invalid signature -> 401
        bad = c.post(
            f"/internal/jobs/{job_id}/worker-callback",
            content=b'{"event":"progress"}',
            headers={CALLBACK_TIMESTAMP_HEADER: str(int(time.time())), CALLBACK_SIGNATURE_HEADER: "deadbeef"},
        )
        assert bad.status_code == 401

        # Progress callback
        body, cbh = _signed_headers(secret, {"event": "progress", "stage": "profiling", "progress": 35, "message": "Scanning"})
        assert c.post(f"/internal/jobs/{job_id}/worker-callback", content=body, headers=cbh).status_code == 200
        assert c.get(f"/api/jobs/{job_id}", headers=hdr).json()["job"]["stageProgress"] == 35

        # Path escape rejection
        body, cbh = _signed_headers(secret, {"event": "execute_completed", "reportObjectKey": "artifacts/other/audit.json"})
        assert c.post(f"/internal/jobs/{job_id}/worker-callback", content=body, headers=cbh).status_code == 400

        # Valid profile_completed + execute_completed round-trip using real models
        fp = DatasetFingerprint(
            job_id=job_id,
            generated_at="2026-12-27T10:00:00Z",
            total_files=1,
            total_bytes=len(csv_bytes),
            unified_row_count=2,
            unified_column_count=3,
            exact_duplicate_row_count=0,
            exact_duplicate_rate=0.0,
            anomalies_count=0,
            pii_column_count=0,
            total_pii_matches=0,
            quality_score_before=90.0,
            schema_drift=[],
            file_summaries=[],
            columns=[],
        )
        rec = CleaningRecipe(
            job_id=job_id,
            summary="No-op validated test recipe.",
            rules=[],
            safety_guarantee=SafetyGuarantee(contains_raw_sql=False, whitelisted_ops_only=True),
        )
        fp_key = f"artifacts/{job_id}/fingerprint.json"
        rec_key = f"artifacts/{job_id}/recipe.json"
        storage.put_bytes(json.dumps(fp.model_dump(by_alias=True, mode="json")).encode("utf-8"), fp_key, "application/json")
        storage.put_bytes(json.dumps(rec.model_dump(by_alias=True, mode="json")).encode("utf-8"), rec_key, "application/json")
        body, cbh = _signed_headers(secret, {"event": "profile_completed", "fingerprintKey": fp_key, "recipeKey": rec_key})
        assert c.post(f"/internal/jobs/{job_id}/worker-callback", content=body, headers=cbh).status_code == 200
        assert c.get(f"/api/jobs/{job_id}", headers=hdr).json()["job"]["status"] == "awaiting_review"

        rep_key = f"artifacts/{job_id}/audit-report.json"
        audit_payload = {
            "metrics": {
                "qualityScoreBefore": 90.0,
                "qualityScoreAfter": 98.5,
                "piiFieldsDetected": 0,
                "piiValuesMasked": 0,
                "rowsInput": 2,
                "rowsOutput": 2,
                "rowsDeduplicated": 0,
                "bytesOutputParquet": 1024,
            },
            "lineage": {
                "inputManifestSha256": "1" * 64,
                "recipeSha256": "2" * 64,
                "outputSha256": "3" * 64,
            },
            "outputFiles": [{"objectKey": f"clean/{job_id}/part-0000.parquet", "fileName": "part-0000.parquet", "sizeBytes": 1024, "rowCount": 2, "sha256": "3" * 64, "compression": "zstd"}],
        }
        storage.put_bytes(json.dumps(audit_payload).encode("utf-8"), rep_key, "application/json")
        body, cbh = _signed_headers(secret, {"event": "execute_completed", "reportObjectKey": rep_key})
        assert c.post(f"/internal/jobs/{job_id}/worker-callback", content=body, headers=cbh).status_code == 200
        done = c.get(f"/api/jobs/{job_id}", headers=hdr).json()["job"]
        assert done["status"] == "completed"
        assert done["qualityScoreAfter"] == 98.5


def test_batch_worker_profile_execute_and_sigterm(tmp_path: Path) -> None:
    store_dir = tmp_path / "store"
    raw_dir = store_dir / "raw" / "j_bw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    csv_path = raw_dir / "data.csv"
    csv_path.write_text("zip_code,amount\n00123,10.5\n00456,N/A\n00123,10.5\n", encoding="utf-8")

    cfg = EngineSettings(
        storage_mode="local",
        local_storage_dir=str(store_dir),
        duckdb_temp_dir=str(tmp_path / "spill"),
        pii_hash_salt_secret="w" * 64,
        worker_callback_secret="cb" * 16,
    )
    storage = LocalStorageBackend(store_dir)
    mf = InputManifestFile(
        file_id="f1",
        relative_path="data.csv",
        file_name="data.csv",
        file_format="csv",
        size_bytes=csv_path.stat().st_size,
        object_key="raw/j_bw/data.csv",
    )
    prof_spec = write_batch_job_spec(
        storage,
        "j_bw",
        "profile",
        {
            "jobId": "j_bw",
            "datasetName": "bw_test",
            "mode": "review_rules",
            "artifactPrefix": "artifacts/j_bw/",
            "outputPrefix": "clean/j_bw/",
            "files": [mf.model_dump(mode="json")],
        },
    )
    callbacks: list[dict] = []
    with patch("qengine.batch_worker._send_callback", side_effect=lambda _c, _j, p: callbacks.append(p) or True):
        rc = run_batch_task(cfg, storage, job_id="j_bw", task_kind="profile", spec_key=prof_spec)
        assert rc == 0
        prof_ev = [e for e in callbacks if e.get("event") == "profile_completed"][-1]
        exec_spec = write_batch_job_spec(
            storage,
            "j_bw",
            "execute",
            {
                "jobId": "j_bw",
                "datasetName": "bw_test",
                "mode": "review_rules",
                "artifactPrefix": "artifacts/j_bw/",
                "outputPrefix": "clean/j_bw/",
                "plannerSource": "deterministic_fallback",
                "fingerprintKey": prof_ev["fingerprintKey"],
                "recipeKey": prof_ev["recipeKey"],
                "files": [mf.model_dump(mode="json")],
            },
        )
        rc2 = run_batch_task(cfg, storage, job_id="j_bw", task_kind="execute", spec_key=exec_spec)
        assert rc2 == 0
        assert any(e.get("event") == "execute_completed" for e in callbacks)

        # Simulate SIGTERM during progress -> exits 143 and reports SPOT_INTERRUPTED
        callbacks.clear()
        with patch("qengine.batch_worker.run_pass1_profile", side_effect=InterruptedError("SIGTERM")):
            rc3 = run_batch_task(cfg, storage, job_id="j_bw", task_kind="profile", spec_key=prof_spec)
        assert rc3 == 143
        assert callbacks[-1]["errorCode"] == "SPOT_INTERRUPTED"
        assert callbacks[-1]["retryable"] is True
        assert not _STOP_EVENT.is_set()


def test_pack_parquet_cli_preserves_leading_zeros_and_all_varchar(tmp_path: Path) -> None:
    raw_csv = tmp_path / "dirty.csv"
    raw_csv.write_text("zip,dt,amt\n00123,2026-01-01,10.5\n00007,01/02/2026,N/A\n", encoding="utf-8")
    out_pq = tmp_path / "packed.parquet"
    assert pack_parquet_all_varchar(input_path=raw_csv, output_path=out_pq, row_group_bytes="16MB") == 0

    conn = duckdb.connect(":memory:")
    desc = conn.execute(f"DESCRIBE SELECT * FROM read_parquet('{out_pq.as_posix()}')").fetchall()
    assert all(str(r[1]).upper() == "VARCHAR" for r in desc)
    rows = conn.execute(f"SELECT zip, dt, amt FROM read_parquet('{out_pq.as_posix()}')").fetchall()
    assert rows == [("00123", "2026-01-01", "10.5"), ("00007", "01/02/2026", "N/A")]
    conn.close()
