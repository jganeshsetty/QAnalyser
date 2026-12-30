"""Tests for the metadata-only Gemini Post-Cleaning Critic & bounded self-correction loop."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from qengine.compiler import compile_recipe
from qengine.config import EngineSettings
from qengine.critic import (
    MAX_CRITIC_ITERATIONS,
    build_critic_payload,
    request_gemini_critic,
    request_gemini_critic_detailed,
    run_execute_with_critic,
)
from qengine.lineage import compute_recipe_sha256, sha256_file_streaming
from qengine.models import (
    ComplianceAuditReport,
    DatasetFingerprint,
    DeduplicateByKeysRule,
    InputManifestFile,
)
from qengine.planner_client import build_deterministic_recipe
from qengine.profiler import run_pass1_profile
from qengine.storage import DuckDBSession, LocalStorageBackend


def _make_settings(tmp_path: Path, *, llm_provider: str = "gemini", api_key: str = "test-key") -> EngineSettings:
    spill = tmp_path / "spill"
    spill.mkdir(parents=True, exist_ok=True)
    return EngineSettings(
        environment="test",
        storage_mode="local",
        local_storage_dir=str(tmp_path / "storage"),
        duckdb_memory_limit="256MB",
        duckdb_temp_dir=str(spill),
        duckdb_max_temp_dir_size="1GB",
        duckdb_threads=1,
        llm_provider=llm_provider,
        gemini_api_key=api_key,
        gemini_model="gemini-3.8-flash",
    )


def _write_event_log_csv(path: Path) -> None:
    lines = [
        "event_id,user_information,source_ip_address,ids_ips_alerts,proxy_information,severity",
        "1,alice,192.168.1.10,Alert,,high",
        "2,alice,192.168.1.11,,,low",
        "3,alice,192.168.1.12,Alert,,medium",
        "4,bob,10.0.0.5,,,low",
        "5,bob,10.0.0.6,,,high",
        "6,carol,172.16.0.2,Alert,,medium",
        "7,carol,172.16.0.3,,,low",
        "8,carol,172.16.0.4,,,high",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_build_critic_payload_strips_raw_sample_keys_recursively() -> None:
    untrusted_fp = {
        "datasetName": "events",
        "rawRows": [["secret@email.com", "10.0.0.1"]],
        "columns": [
            {
                "name": "email",
                "inferredType": "VARCHAR",
                "nullRate": 0.0,
                "disguisedNullCount": 0,
                "distinctEstimate": 10,
                "sampleValues": ["alice@example.com"],
                "examples": ["bob@example.com"],
                "piiSignals": [{"piiType": "email", "matchedValues": ["alice@example.com"]}],
            }
        ],
    }
    untrusted_report = {
        "datasetName": "events",
        "metrics": {"rowsInput": 10, "rowsOutput": 10},
        "sampleRows": [{"email": "alice@example.com"}],
        "approvedRules": [],
        "appliedRules": [],
        "columnDiffs": [],
        "qualityGates": [],
        "complianceSummary": "Cleaned 10 rows.",
    }
    payload = build_critic_payload(untrusted_fp, untrusted_report)
    serialized = json.dumps(payload)
    assert "alice@example.com" not in serialized
    assert "secret@email.com" not in serialized
    assert "rawRows" not in payload
    assert "sampleRows" not in payload
    assert "sampleValues" not in payload["columns"][0]
    assert payload["rawRowsIncluded"] == 0


def test_compile_recipe_returns_applied_and_rejected_critic_patches() -> None:
    base_recipe = {
        "jobId": "job_test_compile",
        "summary": "Test recipe for critic patch validation.",
        "rules": [
            {
                "id": "mask_ip",
                "enabled": True,
                "op": "mask_pii",
                "column": "source_ip",
                "piiType": "ip_address",
                "strategy": "hash_sha256_salted",
                "category": "privacy",
                "rationale": "Protect IP addresses.",
            },
            {
                "id": "dedup_user",
                "enabled": True,
                "op": "deduplicate_by_keys",
                "keys": ["user_id"],
                "orderBy": None,
                "keep": "first",
                "category": "deduplication",
                "rationale": "Key dedup.",
            },
        ],
    }
    plan = compile_recipe(
        base_recipe,
        ["user_id", "source_ip", "ids_alerts", "proxy_info", "empty_col"],
        pii_salt="test-salt-1234",
        disable_rule_ids=["dedup_user", "mask_ip", "missing_rule_id"],
        add_rules=[
            {
                "op": "impute_missing",
                "column": "ids_alerts",
                "strategy": "constant",
                "constantValue": "none",
            },
            {
                "op": "impute_missing",
                "column": "proxy_info",
                "strategy": "constant",
                "constantValue": "unknown",
            },
            {
                "op": "impute_missing",
                "column": "empty_col",
                "strategy": "constant",
                "constantValue": "none",
            },
            {
                "op": "deduplicate_by_keys",
                "keys": ["user_id"],
            },
        ],
        column_null_rates={
            "ids_alerts": 0.70,
            "proxy_info": 0.65,
            "empty_col": 1.0,
        },
    )
    assert any("Disabled deduplicate_by_keys (dedup_user)" in p for p in plan.applied_patches)
    assert any("Added impute_missing on ids_alerts" in p for p in plan.applied_patches)
    assert any("Policy blocked disabling PII rule 'mask_ip'" in r for r in plan.rejected_patches)
    assert any("Unknown rule ID 'missing_rule_id'" in r for r in plan.rejected_patches)
    assert any("No-fabrication policy blocked imputation on high-null column 'proxy_info'" in r for r in plan.rejected_patches)
    assert any("100%-empty column 'empty_col'" in r for r in plan.rejected_patches)
    assert any("Policy blocked destructive critic op: 'deduplicate_by_keys'" in r for r in plan.rejected_patches)

    # Canonical duplicate-patch check: reordered rule keys produce the exact same recipe SHA-256.
    plan_reordered = compile_recipe(
        base_recipe,
        ["user_id", "source_ip", "ids_alerts", "proxy_info", "empty_col"],
        pii_salt="test-salt-1234",
        disable_rule_ids=["mask_ip", "dedup_user"],
        add_rules=[
            {
                "constantValue": "none",
                "strategy": "constant",
                "column": "ids_alerts",
                "op": "impute_missing",
            }
        ],
        column_null_rates={"ids_alerts": 0.70},
    )
    assert compute_recipe_sha256(plan.recipe) == compute_recipe_sha256(plan_reordered.recipe)


def test_request_gemini_critic_skips_cleanly_on_missing_key_and_429() -> None:
    payload = {"datasetName": "test", "rawRowsIncluded": 0}
    verdict, status = request_gemini_critic(payload, llm_provider="none", api_key="", model="gemini-3.8-flash")
    assert verdict is None
    assert status == "skipped_no_key"

    def _mock_429(*_args, **_kwargs):
        return httpx.Response(429, json={"error": "rate_limit"})

    with patch.object(httpx.Client, "post", _mock_429):
        verdict429, status429 = request_gemini_critic(
            payload, llm_provider="gemini", api_key="abc", model="gemini-3.8-flash"
        )
    assert verdict429 is None
    assert status429 == "skipped_rate_limited"


def test_run_execute_with_critic_reruns_from_raw_and_writes_manifest_after_summary(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, llm_provider="gemini", api_key="fake-gemini-key")
    storage = LocalStorageBackend(Path(settings.local_storage_dir))

    csv_path = tmp_path / "events.csv"
    _write_event_log_csv(csv_path)
    obj_key = "raw/job_critic_1/events.csv"
    storage.put_file(csv_path, obj_key, "text/csv")
    manifest = [
        InputManifestFile(
            file_id="f1",
            relative_path="events.csv",
            file_format="csv",
            size_bytes=csv_path.stat().st_size,
            object_key=obj_key,
            client_sha256=sha256_file_streaming(csv_path),
        )
    ]

    with DuckDBSession(settings, storage, job_id="critic_prof") as session:
        fp = run_pass1_profile(
            session.conn,
            storage,
            job_id="job_critic_1",
            files=manifest,
            max_fingerprint_bytes=24_000,
        )
    base_recipe = build_deterministic_recipe(fp)
    # Inject a destructive deduplicate_by_keys rule on user_information so Iteration 1 drops 5 of 8 event rows.
    extra_rule = DeduplicateByKeysRule.model_validate(
        {
            "id": "bad_user_dedup",
            "enabled": True,
            "op": "deduplicate_by_keys",
            "keys": ["user_information"],
            "orderBy": None,
            "keep": "first",
            "category": "deduplication",
            "rationale": "Collapsed event rows by user_information.",
        }
    )
    bad_recipe = base_recipe.model_copy(update={"rules": [*base_recipe.rules, extra_rule]})

    calls: list[dict] = []

    def _mock_gemini_post(_self, url: str, *, json: dict, headers: dict):
        calls.append({"url": url, "json": json, "headers": headers})
        # Ensure we use gemini-3.8-flash, send zero legacy sampling params, and never leak raw emails/IPs
        assert "gemini-3.8-flash:generateContent" in url
        gen_cfg = json.get("generationConfig", {})
        for legacy_key in (
            "temperature",
            "topP",
            "top_p",
            "topK",
            "top_k",
            "frequencyPenalty",
            "frequency_penalty",
            "presencePenalty",
            "presence_penalty",
            "candidateCount",
            "candidate_count",
        ):
            assert legacy_key not in gen_cfg
        prompt_text = json["contents"][0]["parts"][0]["text"]
        assert "192.168.1.10" not in prompt_text
        if len(calls) == 1:
            reply = {
                "approved": False,
                "issues_found": ["deduplicate_by_keys collapsed 5 legitimate event rows on user_information."],
                "disable_rule_ids": ["bad_user_dedup"],
                "add_rules": [],
                "document_only": ["proxy_information left untouched (sparse optional field)."],
                "notes": "Disabled destructive user_information dedup and re-ran from raw input.",
            }
        else:
            # Iteration 2 audit-only check: even if Gemini suggests extra patches, Iteration 2 must ignore them and never run a 3rd time.
            reply = {
                "approved": True,
                "issues_found": [],
                "disable_rule_ids": ["should_be_ignored_in_audit_only"],
                "add_rules": [],
                "document_only": [],
                "notes": "All 8 event rows restored cleanly on second pass.",
            }
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": __import__("json").dumps(reply)}]}}]},
        )

    with patch.object(httpx.Client, "post", _mock_gemini_post):
        res = run_execute_with_critic(
            settings,
            storage,
            job_id="job_critic_1",
            dataset_name="events",
            files=manifest,
            recipe=bad_recipe,
            fingerprint=fp,
        )

    assert len(calls) == MAX_CRITIC_ITERATIONS
    # All 8 rows must be recovered because Iteration 2 re-ran from the original staged input!
    assert res.audit.metrics.rows_input == 8
    assert res.audit.metrics.rows_output == 8
    assert res.audit.critic_summary is not None
    assert res.audit.critic_summary.status == "revised"
    assert res.audit.critic_summary.iterations == 2
    assert res.audit.critic_summary.raw_rows_sent_to_llm == 0
    assert any("bad_user_dedup" in p for p in res.audit.critic_summary.applied_patches)

    # Verify audit-report.json INSIDE the persisted ZIP already has criticSummary AND matches MANIFEST_SHA256.txt
    assert res.audit.bundle_file is not None
    stored_zip_path = Path(settings.local_storage_dir) / res.audit.bundle_file.object_key
    assert stored_zip_path.is_file()
    with zipfile.ZipFile(stored_zip_path, mode="r") as zf:
        inner_report = ComplianceAuditReport.model_validate_json(
            zf.read("events-cleaned/audit-report.json").decode("utf-8")
        )
        assert inner_report.critic_summary is not None
        assert inner_report.critic_summary.status == "revised"
        manifest_txt = zf.read("events-cleaned/MANIFEST_SHA256.txt").decode("utf-8")
        expected_report_hash = hashlib.sha256(zf.read("events-cleaned/audit-report.json")).hexdigest()
        assert f"{expected_report_hash}  audit-report.json" in manifest_txt


def test_run_execute_with_critic_stops_early_on_noop_or_rejected_patch(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, llm_provider="gemini", api_key="fake-gemini-key")
    storage = LocalStorageBackend(Path(settings.local_storage_dir))

    csv_path = tmp_path / "events2.csv"
    _write_event_log_csv(csv_path)
    obj_key = "raw/job_critic_2/events2.csv"
    storage.put_file(csv_path, obj_key, "text/csv")
    manifest = [
        InputManifestFile(
            file_id="f2",
            relative_path="events2.csv",
            file_format="csv",
            size_bytes=csv_path.stat().st_size,
            object_key=obj_key,
            client_sha256=sha256_file_streaming(csv_path),
        )
    ]

    with DuckDBSession(settings, storage, job_id="critic_prof2") as session:
        fp = run_pass1_profile(session.conn, storage, job_id="job_critic_2", files=manifest)
    recipe = build_deterministic_recipe(fp)

    calls = 0

    def _mock_noop_post(_self, url: str, *, json: dict, headers: dict):
        nonlocal calls
        calls += 1
        del url, json, headers
        # Propose ONLY blocked/non-existent patches -> applied_patches=[], so no Iteration 2 wasted!
        reply = {
            "approved": False,
            "issues_found": ["Tried blocked patch."],
            "disable_rule_ids": ["nonexistent_rule_123"],
            "add_rules": [{"op": "deduplicate_by_keys", "keys": ["user_information"]}],
            "document_only": [],
            "notes": "Proposed blocked patches.",
        }
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": __import__("json").dumps(reply)}]}}]},
        )

    with patch.object(httpx.Client, "post", _mock_noop_post):
        res = run_execute_with_critic(
            settings,
            storage,
            job_id="job_critic_2",
            dataset_name="events2",
            files=manifest,
            recipe=recipe,
            fingerprint=fp,
        )

    assert calls == 1
    assert res.audit.critic_summary is not None
    assert res.audit.critic_summary.status == "max_iterations_reached"
    assert res.audit.critic_summary.iterations == 1
    assert len(res.audit.critic_summary.rejected_patches) >= 2


def test_gemini_critic_404_model_fallback_and_key_redaction() -> None:
    payload = {"datasetName": "events", "rawRowsIncluded": 0}
    seen_urls: list[str] = []

    def _mock_404_then_ok(_self, url: str, *, json: dict, headers: dict):
        seen_urls.append(url)
        del json, headers
        if "gemini-3.5-flash-lite:generateContent" in url:
            return httpx.Response(
                404,
                json={"error": {"message": "models/gemini-3.5-flash-lite is not found"}},
            )
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": '```json\n{"approved": true, "issues_found": [], "disable_rule_ids": [], "add_rules": [], "document_only": [], "notes": "Verified cleanly."}\n```'
                                }
                            ]
                        }
                    }
                ]
            },
        )

    with patch.object(httpx.Client, "post", _mock_404_then_ok):
        verdict, status, used_model, note = request_gemini_critic_detailed(
            payload,
            llm_provider="gemini",
            api_key="super-secret-api-key-999",
            model="gemini-3.5-flash-lite",
        )
    assert status == "ok"
    assert verdict is not None and verdict.approved is True
    assert used_model == "gemini-3.1-flash-lite"
    assert note and "Fallback model gemini-3.1-flash-lite succeeded" in note
    assert len(seen_urls) == 2

    def _mock_403_with_key(_self, url: str, *, json: dict, headers: dict):
        del url, json, headers
        return httpx.Response(
            403,
            json={"error": {"message": "API key super-secret-api-key-999 not valid"}},
        )

    with patch.object(httpx.Client, "post", _mock_403_with_key):
        verdict_err, err_status, _m, err_note = request_gemini_critic_detailed(
            payload,
            llm_provider="gemini",
            api_key="super-secret-api-key-999",
            model="gemini-3.1-flash-lite",
        )
    assert verdict_err is None
    assert err_status == "skipped_error"
    assert err_note is not None
    assert "HTTP 403" in err_note
    assert "super-secret-api-key-999" not in err_note


def test_deterministic_planner_protects_multitable_zip_signal_cols_and_event_user_keys(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, llm_provider="none", api_key="")
    storage = LocalStorageBackend(Path(settings.local_storage_dir))

    orders_csv = tmp_path / "orders.csv"
    orders_rows = ["order_status,order_note"] + [
        f"{'delivered' if i % 2 == 0 else 'shipped'},ok" for i in range(4)
    ]
    orders_csv.write_text("\n".join(orders_rows) + "\n", encoding="utf-8")

    events_csv = tmp_path / "events.csv"
    # 100 event rows so `order_status` (4% non-null across union) and `IDS/IPS Alerts` (4% non-null) are >95% missing.
    # Also include `user_information` at ~75% distinct (is_key_candidate=True in profiler) and 100% empty `Unnamed: 0`.
    event_rows = ["user_information,IDS/IPS Alerts,Unnamed: 0"]
    for i in range(100):
        alert = "Alert" if i < 4 else ""
        user_val = f"user_{i % 75}"
        event_rows.append(f"{user_val},{alert},")
    events_csv.write_text("\n".join(event_rows) + "\n", encoding="utf-8")

    storage.put_file(orders_csv, "raw/drift/orders.csv", "text/csv")
    storage.put_file(events_csv, "raw/drift/events.csv", "text/csv")
    manifest = [
        InputManifestFile(
            file_id="f_ord",
            relative_path="orders.csv",
            file_format="csv",
            size_bytes=orders_csv.stat().st_size,
            object_key="raw/drift/orders.csv",
            client_sha256=sha256_file_streaming(orders_csv),
        ),
        InputManifestFile(
            file_id="f_evt",
            relative_path="events.csv",
            file_format="csv",
            size_bytes=events_csv.stat().st_size,
            object_key="raw/drift/events.csv",
            client_sha256=sha256_file_streaming(events_csv),
        ),
    ]

    with DuckDBSession(settings, storage, job_id="drift_prof") as session:
        fp = run_pass1_profile(session.conn, storage, job_id="job_drift_1", files=manifest)

    recipe = build_deterministic_recipe(fp)
    dropped = {r.column for r in recipe.rules if r.op == "drop_column" and r.enabled}
    assert "Unnamed: 0" in dropped
    assert "order_status" not in dropped
    assert "IDS/IPS Alerts" not in dropped
    assert not any(r.op == "deduplicate_by_keys" and r.enabled for r in recipe.rules)
