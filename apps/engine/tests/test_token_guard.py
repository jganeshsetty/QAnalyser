"""Zero-raw-row token guard test: verifies Pass 1 fingerprint leaks zero raw cells or PII."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import ValidationError

from qengine.config import EngineSettings
from qengine.models import (
    FORBIDDEN_LLM_PAYLOAD_KEYS,
    DatasetFingerprint,
    InputManifestFile,
)
from qengine.profiler import run_pass1_profile
from qengine.storage import DuckDBSession, LocalStorageBackend


def _collect_keys(obj: object) -> set[str]:
    found: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            found.add(str(k))
            found |= _collect_keys(v)
    elif isinstance(obj, list):
        for item in obj:
            found |= _collect_keys(item)
    return found


def test_fingerprint_strictly_rejects_raw_row_keys() -> None:
    for forbidden in ("rawRows", "sampleValues", "piiValues"):
        bad = {
            "schemaVersion": "1.0",
            "jobId": "job_bad",
            "generatedAt": "2026-12-24T12:00:00.000Z",
            "unifiedRowCount": 1,
            "unifiedColumnCount": 1,
            "totalFiles": 1,
            "totalBytes": 10,
            "exactDuplicateRowCount": 0,
            "exactDuplicateRate": 0.0,
            "qualityScoreBefore": 100.0,
            "anomaliesCount": 0,
            "piiColumnCount": 0,
            "totalPiiMatches": 0,
            "schemaDrift": [],
            "fileSummaries": [],
            "columns": [],
            "privacyGuarantee": {
                "containsRawRows": False,
                "containsSampleValues": False,
                "containsPiiLiterals": False,
            },
            forbidden: ["LEAKED_SECRET"],
        }
        with pytest.raises(ValidationError):
            DatasetFingerprint.model_validate(bad)


def test_pass1_fingerprint_contains_zero_raw_rows_or_pii_literals(tmp_path: Path) -> None:
    secret_email = "topsecret.customer.9912@hidden-domain.test"
    secret_ssn = "987-65-4321"
    secret_card = "4111-2222-3333-4444"
    secret_apikey = "sk-LIVE9999SecretTokenValue123456"
    secret_note = "CONFIDENTIAL_FREE_TEXT_MARKER_XYZ_42"

    csv_path = tmp_path / "dirty_pii.csv"
    csv_path.write_text(
        "email,ssn,credit_card,api_key,note,amount\n"
        f"{secret_email},{secret_ssn},{secret_card},{secret_apikey},{secret_note},120.50\n"
        "other@domain.test,123-45-6789,4532-0151-1283-0366,AKIAIOSFODNN7EXAMPLE,normal row,85.00\n",
        encoding="utf-8",
    )

    settings = EngineSettings(
        storage_mode="local",
        local_storage_dir=str(tmp_path),
        duckdb_temp_dir=str(tmp_path / "duck_tmp"),
    )
    storage = LocalStorageBackend(tmp_path)
    manifest = [
        InputManifestFile(
            file_id="f1",
            relative_path="dirty_pii.csv",
            file_format="csv",
            size_bytes=csv_path.stat().st_size,
            object_key="dirty_pii.csv",
        )
    ]

    with DuckDBSession(settings, storage, job_id="token_guard") as session:
        fp = run_pass1_profile(
            session.conn,
            storage,
            job_id="token_guard",
            files=manifest,
            max_fingerprint_bytes=24_000,
        )

    payload = fp.model_dump(by_alias=True, mode="json")
    serialized = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)

    assert len(serialized.encode("utf-8")) <= 24_000
    assert payload["privacyGuarantee"] == {
        "containsRawRows": False,
        "containsSampleValues": False,
        "containsPiiLiterals": False,
    }
    assert not (_collect_keys(payload) & FORBIDDEN_LLM_PAYLOAD_KEYS)

    for forbidden_literal in (secret_email, secret_ssn, secret_card, secret_apikey, secret_note):
        assert forbidden_literal not in serialized

    assert fp.pii_column_count >= 4
    # 2 emails + 2 SSNs + 1 Luhn-valid card (4111-2222-3333-4444 fails Luhn) + 2 API keys = 7.
    assert fp.total_pii_matches == 7


import pytest  # noqa: E402
