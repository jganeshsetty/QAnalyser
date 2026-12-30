"""Metadata-only Gemini Post-Cleaning Critic & Bounded Self-Correction Loop.

STRICT PRIVACY INVARIANT:
  Zero raw dataset rows, cell values, or sample strings are EVER serialized or
  sent to Gemini. Every patch proposed by the Critic passes pre-compile schema
  and policy validation inside `compile_recipe()` before re-execution from raw/staged input.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import time
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field

from qengine.compiler import CompiledPlan, UnsafeRecipeError, compile_recipe
from qengine.config import EngineSettings
from qengine.lineage import compute_recipe_sha256
from qengine.models import (
    FORBIDDEN_LLM_PAYLOAD_KEYS,
    CleaningRecipe,
    ComplianceAuditReport,
    CriticSummary,
    DatasetFingerprint,
    InputManifestFile,
    RecipeSource,
)
from qengine.storage import StorageBackend

logger = logging.getLogger("qengine.critic")

MAX_CRITIC_ITERATIONS = 2
_GEMINI_ENDPOINT_TMPL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
_DEFAULT_GEMINI_MODEL = "gemini-3.1-flash-lite"
_GEMINI_FALLBACK_MODELS: tuple[str, ...] = (
    "gemini-3.1-flash-lite",
    "gemini-3.8-flash",
    "gemini-3-flash-preview",
    "gemini-2.5-flash",
)

_FORBIDDEN_KEY_LOWER: frozenset[str] = frozenset(k.lower() for k in FORBIDDEN_LLM_PAYLOAD_KEYS)


class CriticVerdict(BaseModel):
    """Structured JSON verdict returned by Gemini post-cleaning review."""

    approved: bool = True
    issues_found: list[str] = Field(default_factory=list, max_length=30)
    disable_rule_ids: list[str] = Field(default_factory=list, max_length=20)
    add_rules: list[dict[str, Any]] = Field(default_factory=list, max_length=15)
    document_only: list[str] = Field(default_factory=list, max_length=30)
    notes: str = Field(default="", max_length=1000)


def _strip_forbidden_keys(obj: Any) -> Any:
    """Recursively strip any raw-row / sample-value keys from untrusted metadata dicts."""
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            ks = str(k)
            if ks in FORBIDDEN_LLM_PAYLOAD_KEYS or ks.lower() in _FORBIDDEN_KEY_LOWER:
                continue
            cleaned[ks] = _strip_forbidden_keys(v)
        return cleaned
    if isinstance(obj, list):
        return [_strip_forbidden_keys(item) for item in obj]
    return obj


def _assert_no_forbidden_keys(obj: Any) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            ks = str(k)
            if ks in FORBIDDEN_LLM_PAYLOAD_KEYS or ks.lower() in _FORBIDDEN_KEY_LOWER:
                raise ValueError(f"Forbidden raw dataset key detected in critic payload: {ks!r}")
            _assert_no_forbidden_keys(v)
    elif isinstance(obj, list):
        for item in obj:
            _assert_no_forbidden_keys(item)


def build_critic_payload(
    fingerprint: DatasetFingerprint | dict[str, Any],
    report: ComplianceAuditReport | dict[str, Any],
    *,
    max_bytes: int = 24_000,
) -> dict[str, Any]:
    """Construct a bounded, strictly metadata-only Critic review payload."""
    fp_raw = (
        fingerprint.model_dump(by_alias=True, mode="json")
        if isinstance(fingerprint, DatasetFingerprint)
        else dict(fingerprint)
    )
    rep_raw = (
        report.model_dump(by_alias=True, mode="json")
        if isinstance(report, ComplianceAuditReport)
        else dict(report)
    )

    fp_safe = _strip_forbidden_keys(fp_raw)
    rep_safe = _strip_forbidden_keys(rep_raw)

    columns_meta = [
        {
            "name": col.get("name"),
            "inferredType": col.get("inferredType"),
            "nullRate": col.get("nullRate"),
            "disguisedNullCount": col.get("disguisedNullCount"),
            "distinctEstimate": col.get("distinctEstimate"),
            "piiSignals": [
                s.get("piiType") for s in (col.get("piiSignals") or []) if isinstance(s, dict)
            ],
        }
        for col in (fp_safe.get("columns") or [])
        if isinstance(col, dict)
    ]

    approved_rules = [
        {
            "id": r.get("id"),
            "op": r.get("op"),
            "column": r.get("column"),
            "enabled": r.get("enabled"),
            "category": r.get("category"),
            "rationale": str(r.get("rationale") or "")[:180],
        }
        for r in (rep_safe.get("approvedRules") or [])
        if isinstance(r, dict)
    ]

    applied_rules = [
        {
            "ruleId": r.get("ruleId"),
            "op": r.get("op"),
            "column": r.get("column"),
            "applied": r.get("applied"),
            "rowsAffected": r.get("rowsAffected"),
            "skippedReason": r.get("skippedReason"),
        }
        for r in (rep_safe.get("appliedRules") or [])
        if isinstance(r, dict)
    ]

    payload: dict[str, Any] = {
        "datasetName": rep_safe.get("datasetName"),
        "metrics": rep_safe.get("metrics") or {},
        "columns": columns_meta,
        "approvedRules": approved_rules,
        "appliedRules": applied_rules,
        "columnDiffs": rep_safe.get("columnDiffs") or [],
        "qualityGates": rep_safe.get("qualityGates") or [],
        "complianceSummary": str(rep_safe.get("complianceSummary") or "")[:800],
        "rawRowsIncluded": 0,
    }

    _assert_no_forbidden_keys(payload)

    encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    if len(encoded) > max_bytes:
        payload["appliedRules"] = payload["appliedRules"][:40]
        payload["approvedRules"] = payload["approvedRules"][:50]
        payload["columnDiffs"] = payload["columnDiffs"][:40]
        payload["columns"] = payload["columns"][:60]

    return payload


def _build_critic_prompt(payload: dict[str, Any], *, audit_only: bool) -> str:
    mode_note = (
        "AUDIT-ONLY FINAL REVIEW: You MUST return empty arrays for disable_rule_ids and add_rules. "
        "Confirm whether the final dataset state is approved or list any remaining caveats in notes/document_only."
        if audit_only
        else "POST-CLEANING REVIEW: Inspect metadata carefully even if quality score is high."
    )
    return (
        "You are QAnalysis's deterministic post-cleaning Critic. You receive ONLY aggregated schema metadata, "
        "rule execution counts, and quality gates (ZERO raw dataset rows).\n\n"
        f"{mode_note}\n\n"
        "Check for:\n"
        "1. Event/Log data loss: Did `deduplicate_by_keys` collapse non-unique rows on an attack/log/transaction table? "
        "If so, add its ruleId to `disable_rule_ids` (keep exact duplicates dropped via `drop_exact_duplicates`).\n"
        "2. Sparse signal/indicator columns & multi-table ZIP drift: Were sparse columns named alert/warning/indicator/flag/log "
        "or cross-table columns from a multi-file upload mistakenly dropped by `drop_column` even though they contain real non-null values "
        "(nullRate < 0.999)? If so, disable those `drop_column` ruleIds.\n"
        "3. No-fabrication rule: NEVER invent values for genuinely unrecoverable columns (e.g. proxy_information missing 50%+); "
        "put them in `document_only` instead.\n"
        "4. Strict privacy: NEVER suggest disabling `mask_pii` rules.\n\n"
        "Return strict JSON matching:\n"
        '{"approved": bool, "issues_found": [str], "disable_rule_ids": [str], '
        '"add_rules": [dict], "document_only": [str], "notes": str}\n\n'
        f"Metadata Payload:\n{json.dumps(payload, separators=(',', ':'))}"
    )


def _strip_json_code_fence(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def _sanitize_error_detail(raw: str, api_key: str) -> str:
    cleaned = " ".join((raw or "").split())
    if api_key.strip():
        cleaned = cleaned.replace(api_key.strip(), "[REDACTED]")
    return cleaned[:160]


def _extract_http_error_message(resp: httpx.Response, api_key: str) -> str:
    try:
        err_json = resp.json()
        msg = err_json.get("error", {}).get("message") or str(err_json)
    except Exception:
        msg = resp.text or f"HTTP {resp.status_code}"
    return _sanitize_error_detail(str(msg), api_key)


def request_gemini_critic_detailed(
    payload: dict[str, Any],
    *,
    llm_provider: str,
    api_key: str,
    model: str = _DEFAULT_GEMINI_MODEL,
    timeout_sec: float = 20.0,
    audit_only: bool = False,
) -> tuple[
    CriticVerdict | None,
    Literal["ok", "skipped_no_key", "skipped_rate_limited", "skipped_error"],
    str | None,
    str | None,
]:
    """Call Gemini REST API with ordered model fallback & safe diagnostics; returns (verdict, status, used_model, note)."""
    if llm_provider.strip().lower() != "gemini" or not api_key.strip():
        return None, "skipped_no_key", None, None

    _assert_no_forbidden_keys(payload)
    requested_model = model.strip() or _DEFAULT_GEMINI_MODEL
    candidate_models = [requested_model]
    for fallback_model in _GEMINI_FALLBACK_MODELS:
        if fallback_model not in candidate_models:
            candidate_models.append(fallback_model)

    body = {
        "contents": [{"parts": [{"text": _build_critic_prompt(payload, audit_only=audit_only)}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "maxOutputTokens": 4096,
        },
    }
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key.strip(),
    }

    last_note: str | None = None
    try:
        with httpx.Client(timeout=timeout_sec) as client:
            for candidate_model in candidate_models:
                url = _GEMINI_ENDPOINT_TMPL.format(model=candidate_model)
                resp = client.post(url, json=body, headers=headers)
                if resp.status_code in (502, 503, 504):
                    time.sleep(0.8)
                    resp = client.post(url, json=body, headers=headers)
                if resp.status_code == 429:
                    logger.warning("Gemini critic rate limited (HTTP 429) on %s; falling back.", candidate_model)
                    return None, "skipped_rate_limited", candidate_model, (
                        f"Gemini critic rate limited (HTTP 429 on {candidate_model}); deterministic result preserved."
                    )
                if resp.status_code in (400, 404):
                    detail = _extract_http_error_message(resp, api_key)
                    is_model_lookup_err = resp.status_code == 404 or any(
                        tok in detail.lower() for tok in ("not found", "not supported", "unknown model")
                    )
                    last_note = f"Gemini critic HTTP {resp.status_code} ({candidate_model}): {detail}"
                    if is_model_lookup_err and candidate_model != candidate_models[-1]:
                        logger.warning(
                            "Gemini model %s unavailable (HTTP %d); trying fallback model.",
                            candidate_model,
                            resp.status_code,
                        )
                        continue
                    logger.warning("%s", last_note)
                    return None, "skipped_error", candidate_model, f"{last_note}; deterministic result preserved."
                if resp.status_code >= 400:
                    detail = _extract_http_error_message(resp, api_key)
                    last_note = f"Gemini critic HTTP {resp.status_code} ({candidate_model}): {detail}"
                    logger.warning("%s", last_note)
                    return None, "skipped_error", candidate_model, f"{last_note}; deterministic result preserved."

                data = resp.json()
                text = (
                    data.get("candidates", [{}])[0]
                    .get("content", {})
                    .get("parts", [{}])[0]
                    .get("text", "")
                )
                verdict = CriticVerdict.model_validate_json(_strip_json_code_fence(text))
                if audit_only:
                    verdict = verdict.model_copy(update={"disable_rule_ids": [], "add_rules": []})
                fallback_note = (
                    f"Fallback model {candidate_model} succeeded after {requested_model} failed."
                    if candidate_model != requested_model
                    else None
                )
                return verdict, "ok", candidate_model, fallback_note
    except httpx.TimeoutException:
        logger.warning("Gemini critic request timed out; falling back cleanly.")
        return None, "skipped_rate_limited", requested_model, (
            f"Gemini critic timed out ({requested_model}); deterministic result preserved."
        )
    except Exception as exc:
        logger.warning("Gemini critic failed (%s); falling back cleanly.", type(exc).__name__)
        return None, "skipped_error", requested_model, (
            f"Gemini critic failed ({type(exc).__name__} on {requested_model}); deterministic result preserved."
        )

    return None, "skipped_error", requested_model, last_note or (
        "Gemini critic unavailable; deterministic cleaning result preserved."
    )


def request_gemini_critic(
    payload: dict[str, Any],
    *,
    llm_provider: str,
    api_key: str,
    model: str = _DEFAULT_GEMINI_MODEL,
    timeout_sec: float = 20.0,
    audit_only: bool = False,
) -> tuple[CriticVerdict | None, Literal["ok", "skipped_no_key", "skipped_rate_limited", "skipped_error"]]:
    """Call Gemini REST API with strictly metadata-only payload and return parsed verdict."""
    verdict, status, _used_model, _note = request_gemini_critic_detailed(
        payload,
        llm_provider=llm_provider,
        api_key=api_key,
        model=model,
        timeout_sec=timeout_sec,
        audit_only=audit_only,
    )
    return verdict, status


def skipped_critic_summary(
    *,
    llm_provider: str,
    model: str | None,
    status: Literal["skipped_no_key", "skipped_rate_limited", "skipped_error"] = "skipped_no_key",
    iterations: int = 0,
    issues_found: list[str] | None = None,
    applied_patches: list[str] | None = None,
    rejected_patches: list[str] | None = None,
    document_only: list[str] | None = None,
    notes: str | None = None,
) -> CriticSummary:
    """Create a validated CriticSummary when Gemini review is skipped or rate-limited."""
    prov: Literal["gemini", "none"] = "gemini" if llm_provider.strip().lower() == "gemini" else "none"
    default_notes = {
        "skipped_no_key": "LLM critic skipped (deterministic-only mode; GEMINI_API_KEY not active).",
        "skipped_rate_limited": "Gemini critic skipped due to rate limit/timeout; deterministic result preserved.",
        "skipped_error": "Gemini critic unavailable; deterministic cleaning result preserved.",
    }[status]
    return CriticSummary(
        status=status,
        provider=prov,
        model=model if prov == "gemini" else None,
        iterations=iterations,
        issues_found=(issues_found or [])[:30],
        applied_patches=(applied_patches or [])[:30],
        rejected_patches=(rejected_patches or [])[:30],
        document_only=(document_only or [])[:30],
        notes=(notes or default_notes)[:1000],
        raw_rows_sent_to_llm=0,
    )


def _column_null_rates_for_recipe(
    fingerprint: DatasetFingerprint,
    recipe: CleaningRecipe,
) -> dict[str, float]:
    """Map both raw and renamed column names to Pass 1 null rates for policy gating."""
    rates = {col.name: float(col.null_rate) for col in fingerprint.columns}
    for rule in recipe.rules:
        if rule.op == "rename_column" and rule.enabled and rule.column in rates:
            rates[rule.new_name] = rates[rule.column]
    return rates


def _merge_unique(first: list[str], second: list[str], limit: int = 30) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in [*first, *second]:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
            if len(out) >= limit:
                break
    return out


def run_execute_with_critic(
    settings: EngineSettings,
    storage: StorageBackend,
    *,
    job_id: str,
    dataset_name: str,
    files: list[InputManifestFile],
    recipe: CleaningRecipe,
    fingerprint: DatasetFingerprint,
    planner_source: RecipeSource = "deterministic_fallback",
    strict_privacy: bool = False,
    llm_model: str | None = None,
    llm_prompt_tokens: int = 0,
    llm_completion_tokens: int = 0,
    output_prefix: str | None = None,
    artifact_prefix: str | None = None,
    local_output_dir: Path | None = None,
    progress_cb: Any = None,
):
    """Run Pass 3-5 cleaning with bounded metadata-only Gemini Critic loop (max 2 iterations)."""
    from qengine.executor import run_execute_job

    seen_hashes = {compute_recipe_sha256(recipe)}
    col_null_rates = _column_null_rates_for_recipe(fingerprint, recipe)
    prior_state: dict[str, Any] = {
        "issues": [],
        "applied": [],
        "rejected": [],
        "document_only": [],
        "notes": "",
    }

    def iter1_hook(
        draft_report: ComplianceAuditReport,
        fp: DatasetFingerprint,
        plan: CompiledPlan,
    ) -> tuple[CriticSummary | None, bool, CleaningRecipe | None]:
        payload = build_critic_payload(
            fp, draft_report, max_bytes=settings.fingerprint_max_bytes
        )
        verdict, api_status, used_model, detail_note = request_gemini_critic_detailed(
            payload,
            llm_provider=settings.llm_provider,
            api_key=settings.gemini_api_key,
            model=settings.gemini_model,
            audit_only=False,
        )
        active_model = used_model or settings.gemini_model
        if api_status != "ok" or verdict is None:
            iters = 0 if api_status == "skipped_no_key" else 1
            return (
                skipped_critic_summary(
                    llm_provider=settings.llm_provider,
                    model=active_model,
                    status=api_status if api_status != "ok" else "skipped_error",
                    iterations=iters,
                    notes=detail_note,
                ),
                False,
                None,
            )

        has_patches = bool(verdict.disable_rule_ids or verdict.add_rules)
        if verdict.approved and not has_patches:
            note_text = verdict.notes or "Post-cleaning Gemini Critic verified the output with no revisions needed."
            if detail_note:
                note_text = f"{note_text} ({detail_note})"
            return (
                CriticSummary(
                    status="approved",
                    provider="gemini",
                    model=active_model,
                    iterations=1,
                    issues_found=verdict.issues_found[:30],
                    applied_patches=[],
                    rejected_patches=[],
                    document_only=verdict.document_only[:30],
                    notes=note_text[:1000],
                    raw_rows_sent_to_llm=0,
                ),
                False,
                None,
            )

        try:
            patched_plan = compile_recipe(
                plan.recipe,
                list(plan.initial_columns),
                pii_salt=secrets.token_hex(16),
                disable_rule_ids=verdict.disable_rule_ids,
                add_rules=verdict.add_rules,
                strict_privacy=strict_privacy,
                column_null_rates=col_null_rates,
            )
            applied_patches = list(patched_plan.applied_patches)
            rejected_patches = list(patched_plan.rejected_patches)
            next_recipe = patched_plan.recipe
        except UnsafeRecipeError as exc:
            applied_patches = []
            rejected_patches = [f"Compiler rejected proposed patch bundle: {exc}"]
            next_recipe = plan.recipe

        next_hash = compute_recipe_sha256(next_recipe)
        if not applied_patches or next_hash in seen_hashes:
            status_final: Literal["approved", "max_iterations_reached"] = (
                "approved" if verdict.approved else "max_iterations_reached"
            )
            return (
                CriticSummary(
                    status=status_final,
                    provider="gemini",
                    model=active_model,
                    iterations=1,
                    issues_found=verdict.issues_found[:30],
                    applied_patches=[],
                    rejected_patches=rejected_patches[:30],
                    document_only=verdict.document_only[:30],
                    notes=(
                        verdict.notes
                        or "Critic proposed no new valid recipe changes; preserved cleaned output."
                    )[:1000],
                    raw_rows_sent_to_llm=0,
                ),
                False,
                None,
            )

        seen_hashes.add(next_hash)
        prior_state["issues"] = list(verdict.issues_found)
        prior_state["applied"] = applied_patches
        prior_state["rejected"] = rejected_patches
        prior_state["document_only"] = list(verdict.document_only)
        prior_state["notes"] = verdict.notes
        prior_state["model"] = active_model
        return None, True, next_recipe

    res1 = run_execute_job(
        settings,
        storage,
        job_id=job_id,
        dataset_name=dataset_name,
        files=files,
        recipe=recipe,
        fingerprint=fingerprint,
        planner_source=planner_source,
        llm_model=llm_model,
        llm_prompt_tokens=llm_prompt_tokens,
        llm_completion_tokens=llm_completion_tokens,
        output_prefix=output_prefix,
        artifact_prefix=artifact_prefix,
        local_output_dir=local_output_dir,
        progress_cb=progress_cb,
        post_duckdb_critic_fn=iter1_hook,
    )

    if not res1.rerun_requested or res1.next_recipe is None:
        return res1

    if progress_cb:
        progress_cb(
            12,
            "cleaning",
            f"Gemini Critic applied {len(prior_state['applied'])} patch(es); re-running cleaning from raw input (2/{MAX_CRITIC_ITERATIONS})",
        )

    def iter2_audit_only_hook(
        draft_report: ComplianceAuditReport,
        fp: DatasetFingerprint,
        plan: CompiledPlan,
    ) -> tuple[CriticSummary | None, bool, CleaningRecipe | None]:
        del plan
        payload = build_critic_payload(
            fp, draft_report, max_bytes=settings.fingerprint_max_bytes
        )
        verdict2, api_status2, used_model2, _detail2 = request_gemini_critic_detailed(
            payload,
            llm_provider=settings.llm_provider,
            api_key=settings.gemini_api_key,
            model=prior_state.get("model") or settings.gemini_model,
            audit_only=True,
        )
        active_model2 = used_model2 or prior_state.get("model") or settings.gemini_model
        if api_status2 == "ok" and verdict2 is not None:
            final_status: Literal["revised", "max_iterations_reached"] = (
                "revised" if verdict2.approved else "max_iterations_reached"
            )
            issues = _merge_unique(prior_state["issues"], verdict2.issues_found)
            doc_only = _merge_unique(prior_state["document_only"], verdict2.document_only)
            final_notes = verdict2.notes or prior_state["notes"] or "Revised recipe verified by Gemini Critic."
        else:
            final_status = "revised"
            issues = prior_state["issues"]
            doc_only = prior_state["document_only"]
            final_notes = (
                f"{prior_state['notes']} (Final audit-only review {api_status2}; applied patches kept.)".strip()
            )
        return (
            CriticSummary(
                status=final_status,
                provider="gemini",
                model=active_model2,
                iterations=MAX_CRITIC_ITERATIONS,
                issues_found=issues[:30],
                applied_patches=prior_state["applied"][:30],
                rejected_patches=prior_state["rejected"][:30],
                document_only=doc_only[:30],
                notes=final_notes[:1000],
                raw_rows_sent_to_llm=0,
            ),
            False,
            None,
        )

    return run_execute_job(
        settings,
        storage,
        job_id=job_id,
        dataset_name=dataset_name,
        files=files,
        recipe=res1.next_recipe,
        fingerprint=fingerprint,
        planner_source=planner_source,
        llm_model=llm_model,
        llm_prompt_tokens=llm_prompt_tokens,
        llm_completion_tokens=llm_completion_tokens,
        output_prefix=output_prefix,
        artifact_prefix=artifact_prefix,
        local_output_dir=local_output_dir,
        progress_cb=progress_cb,
        post_duckdb_critic_fn=iter2_audit_only_hook,
    )

