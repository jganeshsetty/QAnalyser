"""Pydantic v2 wire models mirroring packages/contracts verbatim (camelCase JSON, strict extra=forbid)."""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def to_camel(snake: str) -> str:
    """Convert snake_case field names to camelCase matching TypeScript Zod contracts."""
    parts = snake.split("_")
    return parts[0] + "".join(p[:1].upper() + p[1:] for p in parts[1:])


def utc_now_iso() -> str:
    """Return RFC3339 UTC timestamp with Z suffix compatible with Zod z.string().datetime()."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


_ISO_DATETIME_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$"
)
_HEX64_RE = re.compile(r"^[a-f0-9]{64}$")
_SAFE_COL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\- /]{0,127}$")
_RULE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]+$")


def validate_safe_column_name(value: str) -> str:
    """Strictly validate a column identifier against SQL injection and control chars."""
    if not isinstance(value, str) or not value or len(value) > 128:
        raise ValueError("Unsafe column identifier length")
    if "\n" in value or "\r" in value or not _SAFE_COL_RE.fullmatch(value):
        raise ValueError(f"Unsafe column identifier: {value!r}")
    if "--" in value or "/*" in value or "*/" in value or ";" in value:
        raise ValueError(f"SQL comment or terminator forbidden in column identifier: {value!r}")
    return value


def _validate_iso_datetime(value: str) -> str:
    if not isinstance(value, str) or not _ISO_DATETIME_RE.fullmatch(value):
        raise ValueError(f"Invalid ISO-8601 datetime string: {value!r}")
    datetime.fromisoformat(value.replace("Z", "+00:00"))
    return value


def _validate_finite_opt(value: float | None) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not math.isfinite(float(value)):
        raise ValueError("Numeric statistic must be finite or null")
    return float(value)


class StrictCamelModel(BaseModel):
    """Base contract model: camelCase aliases, forbids unknown keys."""

    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
        alias_generator=to_camel,
    )


# ---------------------------------------------------------------------------
# Enumerations mirroring packages/contracts/src/{jobs,fingerprint,recipe}.ts
# ---------------------------------------------------------------------------

SupportedFileFormat = Literal["csv", "tsv", "parquet", "jsonl", "json"]

EventLevel = Literal["info", "warning", "error", "metric"]

PiiType = Literal[
    "email",
    "phone",
    "ssn",
    "credit_card",
    "ip_address",
    "date_of_birth",
    "api_key",
]

DisguisedNullToken = Literal[
    "",
    " ",
    "N/A",
    "n/a",
    "NA",
    "na",
    "NULL",
    "null",
    "Null",
    "None",
    "none",
    "NaN",
    "nan",
    "-",
    "--",
    "?",
    "unknown",
    "UNKNOWN",
    "TBD",
    "nil",
]

DISGUISED_NULL_TOKENS: tuple[DisguisedNullToken, ...] = (
    "",
    " ",
    "N/A",
    "n/a",
    "NA",
    "na",
    "NULL",
    "null",
    "Null",
    "None",
    "none",
    "NaN",
    "nan",
    "-",
    "--",
    "?",
    "unknown",
    "UNKNOWN",
    "TBD",
    "nil",
)

AllowedCastType = Literal[
    "DOUBLE",
    "BIGINT",
    "BOOLEAN",
    "DATE",
    "TIMESTAMP",
    "VARCHAR",
]

AllowedDateFormat = Literal[
    "%Y-%m-%d",
    "%m/%d/%Y",
    "%d/%m/%Y",
    "%Y/%m/%d",
    "%d-%m-%Y",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M:%SZ",
]

PiiMaskStrategy = Literal[
    "hash_sha256_salted",
    "redact_static",
    "mask_partial",
    "nullify",
]

RecipeSource = Literal[
    "llm_groq",
    "llm_gemini",
    "llm_openai_compatible",
    "deterministic_fallback",
    "user_edited",
]

WHITELISTED_CLEANING_OPS: frozenset[str] = frozenset(
    {
        "trim_whitespace",
        "normalize_disguised_nulls",
        "cast_type",
        "standardize_case",
        "normalize_date_format",
        "impute_missing",
        "clip_outliers_iqr",
        "filter_outlier_iqr",
        "drop_exact_duplicates",
        "deduplicate_by_keys",
        "mask_pii",
        "drop_column",
        "rename_column",
    }
)

FORBIDDEN_LLM_PAYLOAD_KEYS: frozenset[str] = frozenset(
    {
        "rawRows",
        "raw_rows",
        "sampleRows",
        "sample_rows",
        "sampleValues",
        "sample_values",
        "examples",
        "records",
        "cells",
        "matchedValues",
        "matched_values",
        "piiValues",
        "pii_values",
        "topValues",
        "top_values",
    }
)

SafeColumnName = Annotated[str, Field(min_length=1, max_length=128)]


# ---------------------------------------------------------------------------
# Pass 1: DatasetFingerprint (metadata-only; ZERO raw rows / PII literals)
# ---------------------------------------------------------------------------


class PiiSignal(StrictCamelModel):
    pii_type: PiiType
    match_count: int = Field(ge=0)
    match_rate: float = Field(ge=0.0, le=1.0)
    confidence: Literal["low", "medium", "high"]
    detected_by: Literal["regex", "column_name", "regex_and_name"]


class DisguisedNullCount(StrictCamelModel):
    token: DisguisedNullToken
    count: int = Field(ge=0)


class NumericStats(StrictCamelModel):
    min: float | None = None
    p01: float | None = None
    p25: float | None = None
    p50: float | None = None
    p75: float | None = None
    p99: float | None = None
    max: float | None = None
    mean: float | None = None
    stddev: float | None = None
    skewness: float | None = None
    iqr_outlier_count: int = Field(ge=0)
    iqr_outlier_rate: float = Field(ge=0.0, le=1.0)

    @field_validator(
        "min", "p01", "p25", "p50", "p75", "p99", "max", "mean", "stddev", "skewness"
    )
    @classmethod
    def _ensure_finite(cls, v: float | None) -> float | None:
        return _validate_finite_opt(v)


class ColumnProfile(StrictCamelModel):
    name: str = Field(min_length=1, max_length=128)
    inferred_type: str = Field(min_length=1, max_length=64)
    suggested_type: str | None = Field(default=None, min_length=1, max_length=64)
    present_in_files: int = Field(gt=0)
    total_files: int = Field(gt=0)
    null_count: int = Field(ge=0)
    null_rate: float = Field(ge=0.0, le=1.0)
    disguised_null_count: int = Field(ge=0)
    disguised_null_tokens: list[DisguisedNullCount] = Field(max_length=12)
    approx_distinct: int = Field(ge=0)
    cardinality_ratio: float = Field(ge=0.0, le=1.0)
    whitespace_issue_count: int = Field(ge=0)
    mixed_case_likelihood: bool
    min_length: int | None = Field(default=None, ge=0)
    max_length: int | None = Field(default=None, ge=0)
    numeric_stats: NumericStats | None = None
    pii_signals: list[PiiSignal] = Field(max_length=7)
    risk_level: Literal["low", "medium", "high", "critical"]
    risk_reasons: list[str] = Field(max_length=6)

    @field_validator("risk_reasons")
    @classmethod
    def _cap_reasons(cls, reasons: list[str]) -> list[str]:
        return [r[:160] for r in reasons]


class SchemaDriftEvent(StrictCamelModel):
    kind: Literal["missing_column", "extra_column", "type_mismatch"]
    column: str = Field(min_length=1, max_length=128)
    affected_files_count: int = Field(gt=0)
    observed_types: list[str] = Field(max_length=8)
    sample_file_labels: list[str] = Field(max_length=5)
    severity: Literal["info", "warning", "high"]
    description: str = Field(max_length=240)


class FileSummaryStats(StrictCamelModel):
    file_id: str = Field(min_length=1)
    relative_path: str = Field(min_length=1, max_length=512)
    format: SupportedFileFormat
    size_bytes: int = Field(ge=0)
    row_count: int = Field(ge=0)
    column_count: int = Field(ge=0)
    columns: list[str] = Field(max_length=256)


class PrivacyGuarantee(StrictCamelModel):
    contains_raw_rows: Literal[False] = False
    contains_sample_values: Literal[False] = False
    contains_pii_literals: Literal[False] = False


class DatasetFingerprint(StrictCamelModel):
    schema_version: Literal["1.0"] = "1.0"
    job_id: str = Field(min_length=1)
    generated_at: str
    unified_row_count: int = Field(ge=0)
    unified_column_count: int = Field(ge=0)
    total_files: int = Field(gt=0)
    total_bytes: int = Field(ge=0)
    exact_duplicate_row_count: int = Field(ge=0)
    exact_duplicate_rate: float = Field(ge=0.0, le=1.0)
    quality_score_before: float = Field(ge=0.0, le=100.0)
    anomalies_count: int = Field(ge=0)
    pii_column_count: int = Field(ge=0)
    total_pii_matches: int = Field(ge=0)
    schema_drift: list[SchemaDriftEvent] = Field(max_length=64)
    file_summaries: list[FileSummaryStats] = Field(max_length=200)
    columns: list[ColumnProfile] = Field(max_length=256)
    privacy_guarantee: PrivacyGuarantee = Field(default_factory=PrivacyGuarantee)

    @field_validator("generated_at")
    @classmethod
    def _valid_dt(cls, v: str) -> str:
        return _validate_iso_datetime(v)


# ---------------------------------------------------------------------------
# Pass 2 / Pass 3: CleaningRecipe & EXACT 13 Whitelisted Rules
# ---------------------------------------------------------------------------


class _RuleMeta(StrictCamelModel):
    id: str = Field(min_length=1, max_length=64)
    enabled: bool = True
    rationale: str = Field(min_length=4, max_length=320)
    severity: Literal["low", "medium", "high", "critical"] = "medium"
    estimated_rows_affected: int | None = Field(default=None, ge=0)
    category: Literal["hygiene", "schema", "outliers", "deduplication", "privacy"]

    @field_validator("id")
    @classmethod
    def _valid_id(cls, v: str) -> str:
        if not _RULE_ID_RE.fullmatch(v):
            raise ValueError(f"Invalid rule id: {v!r}")
        return v


class TrimWhitespaceRule(_RuleMeta):
    op: Literal["trim_whitespace"] = "trim_whitespace"
    column: SafeColumnName

    @field_validator("column")
    @classmethod
    def _safe_col(cls, v: str) -> str:
        return validate_safe_column_name(v)


class NormalizeDisguisedNullsRule(_RuleMeta):
    op: Literal["normalize_disguised_nulls"] = "normalize_disguised_nulls"
    column: SafeColumnName
    tokens: list[DisguisedNullToken] = Field(min_length=1, max_length=20)

    @field_validator("column")
    @classmethod
    def _safe_col(cls, v: str) -> str:
        return validate_safe_column_name(v)


class CastTypeRule(_RuleMeta):
    op: Literal["cast_type"] = "cast_type"
    column: SafeColumnName
    target_type: AllowedCastType

    @field_validator("column")
    @classmethod
    def _safe_col(cls, v: str) -> str:
        return validate_safe_column_name(v)


class StandardizeCaseRule(_RuleMeta):
    op: Literal["standardize_case"] = "standardize_case"
    column: SafeColumnName
    case_mode: Literal["lower", "upper", "title"]

    @field_validator("column")
    @classmethod
    def _safe_col(cls, v: str) -> str:
        return validate_safe_column_name(v)


class NormalizeDateFormatRule(_RuleMeta):
    op: Literal["normalize_date_format"] = "normalize_date_format"
    column: SafeColumnName
    input_formats: list[AllowedDateFormat] = Field(min_length=1, max_length=6)

    @field_validator("column")
    @classmethod
    def _safe_col(cls, v: str) -> str:
        return validate_safe_column_name(v)


class ImputeMissingRule(_RuleMeta):
    op: Literal["impute_missing"] = "impute_missing"
    column: SafeColumnName
    strategy: Literal["median", "mean", "constant", "drop_row"]
    constant_value: str | float | int | bool | None = None

    @field_validator("column")
    @classmethod
    def _safe_col(cls, v: str) -> str:
        return validate_safe_column_name(v)

    @field_validator("constant_value")
    @classmethod
    def _valid_constant(cls, v: str | float | int | bool | None):
        if v is None:
            return None
        if isinstance(v, str) and len(v) > 64:
            raise ValueError("constantValue string exceeds 64 characters")
        if isinstance(v, float) and not math.isfinite(v):
            raise ValueError("constantValue float must be finite")
        return v

    @model_validator(mode="after")
    def _require_constant_when_strategy_constant(self) -> ImputeMissingRule:
        if self.strategy == "constant" and self.constant_value is None:
            raise ValueError("constantValue is required when strategy='constant'")
        return self


class ClipOutliersIqrRule(_RuleMeta):
    op: Literal["clip_outliers_iqr"] = "clip_outliers_iqr"
    column: SafeColumnName
    multiplier: float = Field(default=1.5, ge=1.5, le=5.0)

    @field_validator("column")
    @classmethod
    def _safe_col(cls, v: str) -> str:
        return validate_safe_column_name(v)

    @field_validator("multiplier")
    @classmethod
    def _finite_mult(cls, v: float) -> float:
        if isinstance(v, bool) or not math.isfinite(v):
            raise ValueError("IQR multiplier must be a finite number")
        return float(v)


class FilterOutlierIqrRule(_RuleMeta):
    op: Literal["filter_outlier_iqr"] = "filter_outlier_iqr"
    column: SafeColumnName
    multiplier: float = Field(default=3.0, ge=1.5, le=5.0)

    @field_validator("column")
    @classmethod
    def _safe_col(cls, v: str) -> str:
        return validate_safe_column_name(v)

    @field_validator("multiplier")
    @classmethod
    def _finite_mult(cls, v: float) -> float:
        if isinstance(v, bool) or not math.isfinite(v):
            raise ValueError("IQR multiplier must be a finite number")
        return float(v)


class DropExactDuplicatesRule(_RuleMeta):
    op: Literal["drop_exact_duplicates"] = "drop_exact_duplicates"
    columns: list[SafeColumnName] = Field(default_factory=list, max_length=64)

    @field_validator("columns")
    @classmethod
    def _safe_cols(cls, cols: list[str]) -> list[str]:
        return [validate_safe_column_name(c) for c in cols]


class DeduplicateByKeysRule(_RuleMeta):
    op: Literal["deduplicate_by_keys"] = "deduplicate_by_keys"
    keys: list[SafeColumnName] = Field(min_length=1, max_length=16)
    order_by: SafeColumnName | None = None
    keep: Literal["first", "last"] = "first"

    @field_validator("keys")
    @classmethod
    def _safe_keys(cls, keys: list[str]) -> list[str]:
        return [validate_safe_column_name(k) for k in keys]

    @field_validator("order_by")
    @classmethod
    def _safe_order_by(cls, v: str | None) -> str | None:
        return None if v is None else validate_safe_column_name(v)


class MaskPiiRule(_RuleMeta):
    op: Literal["mask_pii"] = "mask_pii"
    column: SafeColumnName
    pii_type: PiiType
    strategy: PiiMaskStrategy

    @field_validator("column")
    @classmethod
    def _safe_col(cls, v: str) -> str:
        return validate_safe_column_name(v)


class DropColumnRule(_RuleMeta):
    op: Literal["drop_column"] = "drop_column"
    column: SafeColumnName

    @field_validator("column")
    @classmethod
    def _safe_col(cls, v: str) -> str:
        return validate_safe_column_name(v)


class RenameColumnRule(_RuleMeta):
    op: Literal["rename_column"] = "rename_column"
    column: SafeColumnName
    new_name: SafeColumnName

    @field_validator("column", "new_name")
    @classmethod
    def _safe_col(cls, v: str) -> str:
        return validate_safe_column_name(v)


CleaningRule = Annotated[
    Union[
        TrimWhitespaceRule,
        NormalizeDisguisedNullsRule,
        CastTypeRule,
        StandardizeCaseRule,
        NormalizeDateFormatRule,
        ImputeMissingRule,
        ClipOutliersIqrRule,
        FilterOutlierIqrRule,
        DropExactDuplicatesRule,
        DeduplicateByKeysRule,
        MaskPiiRule,
        DropColumnRule,
        RenameColumnRule,
    ],
    Field(discriminator="op"),
]


class SafetyGuarantee(StrictCamelModel):
    contains_raw_sql: Literal[False] = False
    whitelisted_ops_only: Literal[True] = True


class CleaningRecipe(StrictCamelModel):
    schema_version: Literal["1.0"] = "1.0"
    job_id: str = Field(min_length=1)
    summary: str = Field(min_length=4, max_length=600)
    rules: list[CleaningRule] = Field(max_length=120)
    output_compression: Literal["zstd"] = "zstd"
    output_format: Literal["parquet"] = "parquet"
    safety_guarantee: SafetyGuarantee = Field(default_factory=SafetyGuarantee)


# ---------------------------------------------------------------------------
# Pass 4: ComplianceAuditReport & Lineage
# ---------------------------------------------------------------------------


class QualityGateResult(StrictCamelModel):
    gate_name: str = Field(min_length=1, max_length=80)
    passed: bool
    before_value: str = Field(max_length=80)
    after_value: str = Field(max_length=80)
    detail: str = Field(max_length=240)


class OutputArtifactFile(StrictCamelModel):
    object_key: str = Field(min_length=1)
    file_name: str = Field(min_length=1)
    size_bytes: int = Field(ge=0)
    row_count: int = Field(ge=0)
    sha256: str
    compression: Literal["zstd"] = "zstd"

    @field_validator("sha256")
    @classmethod
    def _valid_hex(cls, v: str) -> str:
        if not _HEX64_RE.fullmatch(v):
            raise ValueError("sha256 must be 64 lowercase hex characters")
        return v


class AppliedRuleAudit(StrictCamelModel):
    rule_id: str = Field(min_length=1)
    op: str = Field(min_length=1)
    column: str | None = None
    category: str = Field(min_length=1)
    rationale: str = Field(min_length=1)
    applied: bool
    skipped_reason: str | None = None
    rows_affected: int = Field(ge=0)


class LineageMetadata(StrictCamelModel):
    algorithm: Literal["SHA-256"] = "SHA-256"
    input_manifest_sha256: str
    recipe_sha256: str
    output_sha256: str
    lineage_chain_sha256: str

    @field_validator(
        "input_manifest_sha256",
        "recipe_sha256",
        "output_sha256",
        "lineage_chain_sha256",
    )
    @classmethod
    def _valid_hex(cls, v: str) -> str:
        if not _HEX64_RE.fullmatch(v):
            raise ValueError("Lineage digest must be 64 lowercase hex characters")
        return v


class ExecutionMetadata(StrictCamelModel):
    engine_version: str = Field(min_length=1)
    duckdb_version: str = Field(min_length=1)
    memory_limit: str = Field(min_length=1)
    out_of_core_spill_used: bool
    duration_ms: int = Field(ge=0)
    planner_source: RecipeSource
    llm_model: str | None = None
    llm_prompt_tokens: int = Field(ge=0)
    llm_completion_tokens: int = Field(ge=0)
    raw_rows_sent_to_llm: Literal[0] = 0


class AuditMetrics(StrictCamelModel):
    files_input: int = Field(gt=0)
    bytes_input: int = Field(ge=0)
    bytes_output_parquet: int = Field(ge=0)
    compression_ratio: float = Field(ge=0.0)
    rows_input: int = Field(ge=0)
    rows_output: int = Field(ge=0)
    rows_deduplicated: int = Field(ge=0)
    anomalies_caught: int = Field(ge=0)
    pii_fields_detected: int = Field(ge=0)
    pii_values_masked: int = Field(ge=0)
    quality_score_before: float = Field(ge=0.0, le=100.0)
    quality_score_after: float = Field(ge=0.0, le=100.0)
    quality_delta: float


class StoragePolicy(StrictCamelModel):
    storage_class: Literal["Standard"] = "Standard"
    auto_delete_hours: Literal[24] = 24
    egress_cost_usd: Literal[0] = 0


class ComplianceAuditReport(StrictCamelModel):
    schema_version: Literal["1.0"] = "1.0"
    job_id: str = Field(min_length=1)
    dataset_name: str = Field(min_length=1)
    generated_at: str
    expires_at: str
    lineage: LineageMetadata
    execution: ExecutionMetadata
    metrics: AuditMetrics
    quality_gates: list[QualityGateResult]
    applied_rules: list[AppliedRuleAudit]
    approved_rules: list[CleaningRule]
    output_files: list[OutputArtifactFile]
    compliance_summary: str = Field(min_length=4, max_length=1200)
    storage_policy: StoragePolicy = Field(default_factory=StoragePolicy)

    @field_validator("generated_at", "expires_at")
    @classmethod
    def _valid_dt(cls, v: str) -> str:
        return _validate_iso_datetime(v)


# ---------------------------------------------------------------------------
# Worker Request & Callback Payloads (Edge <-> Engine)
# ---------------------------------------------------------------------------


class InputManifestFile(StrictCamelModel):
    file_id: str = Field(min_length=1)
    relative_path: str = Field(min_length=1, max_length=512)
    file_name: str | None = Field(default=None, max_length=255)
    file_format: SupportedFileFormat
    size_bytes: int = Field(ge=0)
    object_key: str = Field(min_length=1)
    etag: str | None = Field(default=None, max_length=256)
    client_sha256: str | None = None

    @field_validator("client_sha256")
    @classmethod
    def _valid_sha(cls, v: str | None) -> str | None:
        if v is None:
            return None
        if not _HEX64_RE.fullmatch(v):
            raise ValueError("clientSha256 must be 64 lowercase hex characters")
        return v


class ProfileJobRequest(StrictCamelModel):
    job_id: str = Field(min_length=1)
    dataset_name: str = Field(default="Dataset", min_length=1, max_length=160)
    mode: Literal["auto_apply", "review_rules"] | None = None
    storage_mode: Literal["r2", "local", "local_dev"] | None = None
    bucket_name: str | None = None
    input_prefix: str | None = None
    output_prefix: str | None = None
    artifact_prefix: str | None = None
    input_manifest_sha256: str | None = None
    files: list[InputManifestFile] = Field(min_length=1, max_length=200)
    callback_base_url: str | None = None
    run_sync: bool = False


class ExecuteJobRequest(StrictCamelModel):
    job_id: str = Field(min_length=1)
    dataset_name: str = Field(default="Dataset", min_length=1, max_length=160)
    storage_mode: Literal["r2", "local", "local_dev"] | None = None
    bucket_name: str | None = None
    input_prefix: str | None = None
    input_manifest_sha256: str | None = None
    recipe_sha256: str | None = None
    files: list[InputManifestFile] = Field(min_length=1, max_length=200)
    recipe: CleaningRecipe
    output_prefix: str | None = None
    artifact_prefix: str | None = None
    fingerprint: DatasetFingerprint | None = None
    planner_source: RecipeSource = "deterministic_fallback"
    llm_model: str | None = None
    llm_prompt_tokens: int = Field(default=0, ge=0)
    llm_completion_tokens: int = Field(default=0, ge=0)
    callback_base_url: str | None = None
    run_sync: bool = False


class RunSyncJobRequest(StrictCamelModel):
    job_id: str = Field(min_length=1)
    dataset_name: str = Field(default="Dataset", min_length=1, max_length=160)
    files: list[InputManifestFile] = Field(min_length=1, max_length=200)
    recipe: CleaningRecipe | None = None
    output_prefix: str | None = None
    artifact_prefix: str | None = None


class WorkerProgressCallback(StrictCamelModel):
    job_id: str = Field(min_length=1)
    status: (
        Literal["profiling", "planning", "awaiting_review", "cleaning", "verifying"]
        | None
    ) = None
    stage_progress: int = Field(ge=0, le=100)
    stage: str = Field(min_length=1, max_length=64)
    level: EventLevel = "info"
    message: str = Field(min_length=1, max_length=600)
    metrics: dict[str, int | float | str | bool] | None = None


class WorkerFingerprintCallback(StrictCamelModel):
    job_id: str = Field(min_length=1)
    fingerprint: DatasetFingerprint


class WorkerCompleteCallback(StrictCamelModel):
    job_id: str = Field(min_length=1)
    audit: ComplianceAuditReport
    report_object_key: str = Field(min_length=1)


class WorkerFailCallback(StrictCamelModel):
    job_id: str = Field(min_length=1)
    error_code: str = Field(min_length=1, max_length=64)
    error_message: str = Field(min_length=1, max_length=1000)
