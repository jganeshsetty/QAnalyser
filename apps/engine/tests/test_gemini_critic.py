"""Tests for the metadata-only Gemini Post-Cleaning Critic & bounded self-correction loop."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from qengine.compiler import compile_recipe, compute_locked_intents
from qengine.config import EngineSettings
from qengine.critic import (
    MAX_CRITIC_ITERATIONS,
    advise_pre_execution_recipe,
    build_advisor_payload,
    build_critic_payload,
    request_gemini_critic,
    request_gemini_critic_detailed,
    run_execute_with_critic,
)
from qengine.executor import run_execute_job
from qengine.lineage import compute_recipe_sha256, sha256_file_streaming
from qengine.models import (
    ComplianceAuditReport,
    DatasetFingerprint,
    DeduplicateByKeysRule,
    ImputeMissingRule,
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


def test_batched_non_nulls_and_min_per_file_stratified_sampling(tmp_path: Path) -> None:
    """Small lookup files alongside >250k-row tables must still get min 200 stratified samples & exact non-nulls."""
    settings = _make_settings(tmp_path, llm_provider="none", api_key="")
    storage = LocalStorageBackend(Path(settings.local_storage_dir))

    big_csv = tmp_path / "big_events.csv"
    with big_csv.open("w", encoding="utf-8") as fh:
        fh.write("shared_id,big_val\n")
        for i in range(255_000):
            fh.write(f"id_{i},1\n")

    small_csv = tmp_path / "tiny_lookup.csv"
    with small_csv.open("w", encoding="utf-8") as fh:
        fh.write("shared_id,small_lookup\n")
        for i in range(50):
            fh.write(f"lu_{i},cat_{i % 3}\n")

    storage.put_file(big_csv, "raw/strat/big_events.csv", "text/csv")
    storage.put_file(small_csv, "raw/strat/tiny_lookup.csv", "text/csv")
    manifest = [
        InputManifestFile(
            file_id="f_big",
            relative_path="big_events.csv",
            file_format="csv",
            size_bytes=big_csv.stat().st_size,
            object_key="raw/strat/big_events.csv",
            client_sha256=sha256_file_streaming(big_csv),
        ),
        InputManifestFile(
            file_id="f_small",
            relative_path="tiny_lookup.csv",
            file_format="csv",
            size_bytes=small_csv.stat().st_size,
            object_key="raw/strat/tiny_lookup.csv",
            client_sha256=sha256_file_streaming(small_csv),
        ),
    ]

    with DuckDBSession(settings, storage, job_id="strat_prof") as session:
        fp = run_pass1_profile(session.conn, storage, job_id="job_strat", files=manifest)

    small_prof = next(c for c in fp.columns if c.name == "small_lookup")
    # 50 non-null rows out of 255,050 -> null_rate must be < 1.0 and exact null_count == 255,000!
    assert small_prof.null_rate < 1.0
    assert small_prof.null_count == 255_000
    assert small_prof.approx_distinct >= 3


def test_disjoint_tables_per_table_zip_export_avoids_null_padding(tmp_path: Path) -> None:
    """Disjoint schemas in a single archive must export separate clean Parquet + CSV tables inside -cleaned.zip."""
    settings = _make_settings(tmp_path, llm_provider="none", api_key="")
    storage = LocalStorageBackend(Path(settings.local_storage_dir))

    orders_csv = tmp_path / "orders.csv"
    orders_csv.write_text(
        "order_id,amount,category\nORD-1,19.5,Books\nORD-2,42.0,Tech\n",
        encoding="utf-8",
    )
    inv_csv = tmp_path / "inventory.csv"
    inv_csv.write_text(
        "sku_code,stock,warehouse\nSKU-1,100,West\nSKU-2,250,East\n",
        encoding="utf-8",
    )
    zip_path = tmp_path / "disjoint_bundle.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.write(orders_csv, arcname="orders.csv")
        zf.write(inv_csv, arcname="inventory.csv")

    storage.put_file(zip_path, "raw/dj/disjoint_bundle.zip", "application/zip")
    manifest = [
        InputManifestFile(
            file_id="f_zip",
            relative_path="disjoint_bundle.zip",
            file_format="zip",
            size_bytes=zip_path.stat().st_size,
            object_key="raw/dj/disjoint_bundle.zip",
            client_sha256=sha256_file_streaming(zip_path),
        )
    ]

    with DuckDBSession(settings, storage, job_id="dj_prof") as session:
        fp = run_pass1_profile(session.conn, storage, job_id="job_dj", files=manifest)

    assert fp.schema_compatibility == "disjoint_tables"
    recipe = build_deterministic_recipe(fp)
    res = run_execute_job(
        settings,
        storage,
        job_id="job_dj",
        dataset_name="disjoint_bundle",
        files=manifest,
        recipe=recipe,
        fingerprint=fp,
    )
    assert res.audit.metrics.rows_input == 4
    assert res.audit.metrics.rows_output == 4
    pq_names = {f.file_name for f in res.audit.output_files}
    assert {"orders_cleaned.parquet", "inventory_cleaned.parquet"} <= pq_names
    assert res.audit.bundle_file is not None
    included = set(res.audit.bundle_file.included_files)
    assert "disjoint-bundle-cleaned/parquet/orders_cleaned.parquet" in included
    assert "disjoint-bundle-cleaned/parquet/inventory_cleaned.parquet" in included
    assert "disjoint-bundle-cleaned/csv/orders_cleaned.csv" in included
    assert "disjoint-bundle-cleaned/csv/inventory_cleaned.csv" in included


def test_intent_lock_blocks_critic_new_rule_id_bypass() -> None:
    """User disabling impute_missing on 'age' must block Critic adding a new impute_missing on 'age' under a fresh ID."""
    from qengine.models import CleaningRecipe

    baseline = CleaningRecipe(
        job_id="j_lock",
        summary="baseline",
        rules=[
            ImputeMissingRule(
                id="imp_age",
                category="hygiene",
                severity="medium",
                rationale="Baseline median fill",
                column="age",
                strategy="median",
                enabled=True,
            )
        ],
    )
    submitted = baseline.model_copy(
        update={"rules": [baseline.rules[0].model_copy(update={"enabled": False})]}
    )
    locked = compute_locked_intents(baseline, submitted)
    assert ("imp_age", "age", "impute_missing") in locked

    plan = compile_recipe(
        submitted,
        ["age", "city"],
        pii_salt="salt",
        enable_rule_ids=["imp_age"],
        add_rules=[
            {
                "id": "critic_bypass_imp_age",
                "op": "impute_missing",
                "column": "age",
                "strategy": "median",
                "enabled": True,
            }
        ],
        locked_intents=locked,
    )
    assert any("User lock blocked enabling impute_missing" in r for r in plan.rejected_patches)
    assert any("User lock blocked adding 'impute_missing' on age" in r for r in plan.rejected_patches)
    assert all(not r.enabled for r in plan.recipe.rules)


def test_pre_execution_advisor_privacy_and_fail_open(tmp_path: Path) -> None:
    """Advisor strips raw rows, fails open cleanly on timeout, and returns stage suggestions when healthy."""
    settings = _make_settings(tmp_path, llm_provider="gemini", api_key="test-adv-key")
    storage = LocalStorageBackend(Path(settings.local_storage_dir))
    csv_path = tmp_path / "events.csv"
    _write_event_log_csv(csv_path)
    storage.put_file(csv_path, "raw/adv/events.csv", "text/csv")
    manifest = [
        InputManifestFile(
            file_id="f1",
            relative_path="events.csv",
            file_format="csv",
            size_bytes=csv_path.stat().st_size,
            object_key="raw/adv/events.csv",
            client_sha256=sha256_file_streaming(csv_path),
        )
    ]
    with DuckDBSession(settings, storage, job_id="adv_prof") as session:
        fp = run_pass1_profile(session.conn, storage, job_id="job_adv", files=manifest)

    fp_dirty = fp.model_dump(by_alias=True, mode="json")
    fp_dirty["rawRows"] = [["alice", "192.168.1.10"]]
    recipe = build_deterministic_recipe(fp)
    adv_payload = build_advisor_payload(fp_dirty, recipe)
    assert "rawRows" not in adv_payload
    assert adv_payload["rawRowsIncluded"] == 0

    def _timeout_post(_self, url: str, *, json: dict, headers: dict):
        del url, json, headers
        raise httpx.ReadTimeout("timed out")

    with patch.object(httpx.Client, "post", _timeout_post):
        res_to = advise_pre_execution_recipe(settings, fp, recipe)
    assert res_to.status == "skipped_timeout_fallback"
    assert res_to.recipe == recipe
    assert "deterministic rules" in (res_to.note or "")

    target_rule = next((r for r in recipe.rules if r.op == "trim_whitespace" and not r.enabled), None)
    if target_rule is None:
        target_rule = recipe.rules[0]
    add_or_toggle = (
        {"disable_rule_ids": [], "enable_rule_ids": [target_rule.id], "add_rules": [], "notes": "Enabled hygiene helper."}
        if not target_rule.enabled
        else {
            "disable_rule_ids": [],
            "enable_rule_ids": [],
            "add_rules": [
                {
                    "id": "adv_imp_sig",
                    "op": "impute_missing",
                    "column": "ids_ips_alerts",
                    "strategy": "constant",
                    "constantValue": "none",
                }
            ],
            "notes": "Filled sparse signal column with constant 'none'.",
        }
    )

    def _ok_post(_self, url: str, *, json: dict, headers: dict):
        del url, json, headers
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": json_module.dumps(add_or_toggle)}]}}]},
        )

    import json as json_module

    with patch.object(httpx.Client, "post", _ok_post):
        res_ok = advise_pre_execution_recipe(settings, fp, recipe)
    assert res_ok.status == "applied"
    assert len(res_ok.suggestions) >= 1


def test_critic_stage_targeted_rewind_emits_loop_event_and_history(tmp_path: Path) -> None:
    """Critic stage_fixes rewinds cleanly from raw input, logs 'loop' event, and records StageRewindEvent."""
    settings = _make_settings(tmp_path, llm_provider="gemini", api_key="test-key-rewind")
    storage = LocalStorageBackend(Path(settings.local_storage_dir))
    csv_path = tmp_path / "events.csv"
    _write_event_log_csv(csv_path)
    storage.put_file(csv_path, "raw/rw/events.csv", "text/csv")
    manifest = [
        InputManifestFile(
            file_id="f1",
            relative_path="events.csv",
            file_format="csv",
            size_bytes=csv_path.stat().st_size,
            object_key="raw/rw/events.csv",
            client_sha256=sha256_file_streaming(csv_path),
        )
    ]

    with DuckDBSession(settings, storage, job_id="rw_prof") as session:
        fp = run_pass1_profile(session.conn, storage, job_id="job_rw", files=manifest)

    recipe = build_deterministic_recipe(fp)
    recipe = recipe.model_copy(
        update={
            "rules": [
                DeduplicateByKeysRule(
                    id="bad_key_dedup",
                    category="deduplication",
                    severity="medium",
                    rationale="Synthetic over-eager dedup rule",
                    keys=["user_information"],
                    keep="last",
                    enabled=True,
                ),
                *recipe.rules,
            ]
        }
    )

    progress_events: list[tuple[int, str, str]] = []

    def _on_prog(pct: int, stage: str, msg: str) -> None:
        progress_events.append((pct, stage, msg))

    call_idx = [0]

    def _mock_post(_self, url: str, *, json: dict, headers: dict):
        del url, json, headers
        call_idx[0] += 1
        if call_idx[0] == 1:
            body = {
                "approved": False,
                "issues_found": ["Key dedup collapsed repeat user events"],
                "stage_fixes": [
                    {
                        "target_stage": "dedup_privacy",
                        "mistake": "Collapsed non-unique user_information rows",
                        "columns": ["user_information"],
                        "disable_rule_ids": ["bad_key_dedup"],
                    }
                ],
                "notes": "Rewinding to dedup_privacy to restore all event rows.",
            }
        else:
            body = {
                "approved": True,
                "issues_found": [],
                "disable_rule_ids": [],
                "add_rules": [],
                "stage_fixes": [],
                "notes": "All 8 event rows restored cleanly.",
            }
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": json_lib.dumps(body)}]}}]},
        )

    import json as json_lib

    with patch.object(httpx.Client, "post", _mock_post):
        res = run_execute_with_critic(
            settings,
            storage,
            job_id="job_rw",
            dataset_name="events",
            files=manifest,
            recipe=recipe,
            fingerprint=fp,
            advisor_status="applied",
            advisor_note="Checked baseline rules.",
            progress_cb=_on_prog,
        )

    assert res.audit.metrics.rows_output == 8
    assert res.audit.critic_summary is not None
    assert res.audit.critic_summary.status == "revised"
    assert res.audit.critic_summary.iterations == MAX_CRITIC_ITERATIONS
    assert res.audit.critic_summary.advisor_status == "applied"
    assert len(res.audit.critic_summary.stage_rewinds) == 1
    rw = res.audit.critic_summary.stage_rewinds[0]
    assert rw.target_stage == "dedup_privacy"
    assert rw.outcome == "applied_and_rerun"
    assert "user_information" in rw.columns
    assert any(st == "loop" and "Dedup & Privacy" in msg for _, st, msg in progress_events)
