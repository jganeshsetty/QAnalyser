"""Pass 4: Deterministic SHA-256 cryptographic lineage & ComplianceAuditReport builder."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from qengine.models import (
    AppliedRuleAudit,
    AuditMetrics,
    CleaningRecipe,
    ComplianceAuditReport,
    CriticSummary,
    ExecutionMetadata,
    InputManifestFile,
    LineageMetadata,
    OutputArtifactFile,
    QualityGateResult,
    RecipeSource,
    StoragePolicy,
)

STREAM_CHUNK_BYTES = 4 * 1024 * 1024  # 4 MiB constant-memory streaming hash


def canonical_json_bytes(obj: Any) -> bytes:
    """Serialize any JSON structure deterministically (sorted keys, compact separators, UTF-8)."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file_streaming(path: Path) -> str:
    """Compute SHA-256 digest of a file in constant 4 MiB RAM chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(STREAM_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def compute_input_manifest_sha256(files: list[InputManifestFile]) -> str:
    """Deterministic SHA-256 over sorted input file manifest metadata."""
    entries = []
    for f in sorted(files, key=lambda item: item.relative_path):
        entry: dict[str, Any] = {
            "fileFormat": f.file_format,
            "relativePath": f.relative_path,
            "sizeBytes": int(f.size_bytes),
        }
        if f.client_sha256:
            entry["clientSha256"] = f.client_sha256
        entries.append(entry)
    return sha256_bytes(canonical_json_bytes(entries))


def compute_recipe_sha256(recipe: CleaningRecipe) -> str:
    """Deterministic SHA-256 over canonical serialized CleaningRecipe."""
    payload = recipe.model_dump(by_alias=True, mode="json")
    return sha256_bytes(canonical_json_bytes(payload))


def compute_output_sha256(output_files: list[OutputArtifactFile]) -> str:
    """Deterministic SHA-256 over sorted output Parquet manifest entries."""
    entries = [
        {
            "fileName": f.file_name,
            "sha256": f.sha256,
            "sizeBytes": int(f.size_bytes),
        }
        for f in sorted(output_files, key=lambda item: item.file_name)
    ]
    return sha256_bytes(canonical_json_bytes(entries))


def compute_lineage_chain_sha256(
    input_manifest_sha256: str,
    recipe_sha256: str,
    output_sha256: str,
) -> str:
    """Bind input manifest, approved recipe, and output artifact hashes into one chain digest."""
    chain = f"{input_manifest_sha256}|{recipe_sha256}|{output_sha256}".encode("utf-8")
    return sha256_bytes(chain)


def build_compliance_summary(
    *,
    dataset_name: str,
    metrics: AuditMetrics,
    quality_gates: list[QualityGateResult],
    planner_source: RecipeSource,
) -> str:
    """Produce a concise plain-English compliance summary using 0 LLM tokens."""
    passed_gates = sum(1 for g in quality_gates if g.passed)
    total_gates = len(quality_gates)
    delta_sign = "+" if metrics.quality_delta >= 0 else ""
    summary = (
        f"Dataset '{dataset_name}' ({metrics.files_input} input file(s), {metrics.rows_input:,} rows) "
        f"was unified and cleaned out-of-core using DuckDB and exported as Zstd-compressed Parquet "
        f"({metrics.rows_output:,} rows, {metrics.bytes_output_parquet:,} bytes, "
        f"{metrics.compression_ratio:.2f}x ratio). "
        f"Quality score moved from {metrics.quality_score_before:.1f} to {metrics.quality_score_after:.1f} "
        f"({delta_sign}{metrics.quality_delta:.1f} pts), with {metrics.rows_deduplicated:,} duplicate row(s) removed "
        f"and {metrics.pii_values_masked:,} PII value(s) masked across {metrics.pii_fields_detected} detected PII column(s). "
        f"Verification gates passed: {passed_gates}/{total_gates}. "
        f"Planner source: {planner_source}; zero raw dataset rows were sent to any LLM."
    )
    return summary[:1200]


def build_audit_report(
    *,
    job_id: str,
    dataset_name: str,
    files: list[InputManifestFile],
    recipe: CleaningRecipe,
    output_files: list[OutputArtifactFile],
    applied_rules: list[AppliedRuleAudit],
    quality_gates: list[QualityGateResult],
    metrics: AuditMetrics,
    engine_version: str,
    duckdb_version: str,
    memory_limit: str,
    out_of_core_spill_used: bool,
    duration_ms: int,
    planner_source: RecipeSource,
    llm_model: str | None = None,
    llm_prompt_tokens: int = 0,
    llm_completion_tokens: int = 0,
    critic_summary: CriticSummary | None = None,
    auto_delete_hours: int = 24,
) -> ComplianceAuditReport:
    """Assemble and strictly validate the ComplianceAuditReport with SHA-256 lineage chain."""
    del auto_delete_hours  # StoragePolicy contract strictly fixes autoDeleteHours to 24.
    now = datetime.now(timezone.utc)
    expires = now + timedelta(hours=24)
    generated_at = now.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    expires_at = expires.isoformat(timespec="milliseconds").replace("+00:00", "Z")

    input_sha = compute_input_manifest_sha256(files)
    recipe_sha = compute_recipe_sha256(recipe)
    output_sha = compute_output_sha256(output_files)
    chain_sha = compute_lineage_chain_sha256(input_sha, recipe_sha, output_sha)

    summary = build_compliance_summary(
        dataset_name=dataset_name,
        metrics=metrics,
        quality_gates=quality_gates,
        planner_source=planner_source,
    )

    report = ComplianceAuditReport(
        schema_version="1.0",
        job_id=job_id,
        dataset_name=dataset_name,
        generated_at=generated_at,
        expires_at=expires_at,
        lineage=LineageMetadata(
            algorithm="SHA-256",
            input_manifest_sha256=input_sha,
            recipe_sha256=recipe_sha,
            output_sha256=output_sha,
            lineage_chain_sha256=chain_sha,
        ),
        execution=ExecutionMetadata(
            engine_version=engine_version,
            duckdb_version=duckdb_version,
            memory_limit=memory_limit,
            out_of_core_spill_used=out_of_core_spill_used,
            duration_ms=max(0, int(duration_ms)),
            planner_source=planner_source,
            llm_model=llm_model,
            llm_prompt_tokens=max(0, int(llm_prompt_tokens)),
            llm_completion_tokens=max(0, int(llm_completion_tokens)),
            raw_rows_sent_to_llm=0,
        ),
        metrics=metrics,
        quality_gates=quality_gates,
        applied_rules=applied_rules,
        approved_rules=list(recipe.rules),
        output_files=output_files,
        compliance_summary=summary,
        critic_summary=critic_summary,
        storage_policy=StoragePolicy(
            storage_class="Standard",
            auto_delete_hours=24,
            egress_cost_usd=0,
        ),
    )
    return ComplianceAuditReport.model_validate(report.model_dump(by_alias=True, mode="json"))
