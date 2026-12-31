"""Pass 3: Safe JSON-to-DuckDB-SQL compiler enforcing strict whitelist and parameterization.

ZERO raw LLM-generated SQL is ever accepted or executed.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import TypeAdapter, ValidationError

from qengine.models import (
    WHITELISTED_CLEANING_OPS,
    AllowedCastType,
    AllowedDateFormat,
    CleaningRecipe,
    CleaningRule,
    DisguisedNullToken,
    DomainConstraint,
    validate_raw_column_name,
    validate_safe_column_name,
)
from qengine.pii import build_mask_sql_expr
from qengine.profiler import (
    DATE_PATTERNS,
    TIMESTAMP_PATTERNS,
    normalized_text_expr,
    safe_bigint_expr,
    safe_double_expr,
)

ALLOWED_CAST_TYPES: frozenset[str] = frozenset(
    {"DOUBLE", "BIGINT", "BOOLEAN", "DATE", "TIMESTAMP", "VARCHAR"}
)
ALLOWED_DATE_FORMATS: frozenset[str] = frozenset(DATE_PATTERNS + TIMESTAMP_PATTERNS)
ALLOWED_CONSTRAINTS: frozenset[str] = frozenset(
    {"non_negative", "age_0_120", "percent_0_100", "not_future_date"}
)


class UnsafeRecipeError(ValueError):
    """Raised when a recipe contains non-whitelisted ops, bad identifiers, or invalid parameters."""


def quote_ident(name: str) -> str:
    """Strictly validate and double-quote a column identifier for write/execution SQL."""
    try:
        validated = validate_safe_column_name(name)
    except ValueError as exc:
        raise UnsafeRecipeError(str(exc)) from exc
    return '"' + validated.replace('"', '""') + '"'


def quote_raw_ident(name: str) -> str:
    """Validate and double-quote a raw source header name strictly for Phase 2 rename/drop."""
    try:
        validated = validate_raw_column_name(name)
    except ValueError as exc:
        raise UnsafeRecipeError(str(exc)) from exc
    return '"' + validated.replace('"', '""') + '"'


def quote_literal(val: str) -> str:
    """Escape single quotes for display SQL literals (execution always prefers `?` params)."""
    return "'" + val.replace("'", "''") + "'"


StepKind = Literal[
    "drop_empty_rows",
    "select_transform",
    "filter_rows",
    "drop_column",
    "rename_column",
    "cluster_categories",
    "resolve_invalid",
    "clip_outliers_iqr",
    "filter_outlier_iqr",
    "flag_outliers_iqr",
    "recover_algebraic",
    "recover_functional_dep",
    "impute_dynamic",
    "dedup_exact",
    "dedup_keys",
    "scale_numeric",
    "bin_numeric",
    "encode_onehot",
]


@dataclass(frozen=True)
class CompiledStep:
    """One validated immutable transformation step in the execution plan."""

    step_index: int
    rule: CleaningRule
    kind: StepKind
    target_column: str | None
    select_expr_sql: str | None = None
    where_sql: str | None = None
    params: list[Any] = field(default_factory=list)
    display_sql: str = ""
    live_columns_before: tuple[str, ...] = ()
    live_columns_after: tuple[str, ...] = ()
    multiplier: float | None = None
    impute_strategy: str | None = None
    group_by: str | None = None
    constraint: DomainConstraint | None = None
    action: str = "nullify"
    dedup_columns: tuple[str, ...] = ()
    order_by_column: str | None = None
    keep: str = "first"
    new_name: str | None = None
    disguised_tokens: tuple[str, ...] = ()
    pii_type: str | None = None
    scale_method: str = "minmax"
    bin_count: int = 3
    bin_strategy: str = "quantile"
    max_categories: int = 8
    alg_relation: str | None = None
    alg_cols: tuple[str, ...] = ()
    alg_min_match_rate: float = 0.98
    fd_determinant: str | None = None
    fd_dependent: str | None = None
    fd_bidirectional: bool = True
    fd_min_purity: float = 1.0


@dataclass(frozen=True)
class SkippedRule:
    rule: CleaningRule
    reason: str


@dataclass(frozen=True)
class CompiledPlan:
    """Validated compilation output ready for sequential out-of-core DuckDB execution."""

    recipe: CleaningRecipe
    initial_columns: tuple[str, ...]
    final_columns: tuple[str, ...]
    steps: list[CompiledStep]
    skipped: list[SkippedRule]
    applied_patches: tuple[str, ...] = ()
    rejected_patches: tuple[str, ...] = ()


_SIGNAL_COLUMN_HINTS: tuple[str, ...] = ("alert", "warning", "indicator", "flag", "log")
_DISALLOWED_CRITIC_ADD_OPS: frozenset[str] = frozenset({"deduplicate_by_keys", "drop_column"})
_RULE_ADAPTER: TypeAdapter[CleaningRule] = TypeAdapter(CleaningRule)


def _is_signal_column(col: str) -> bool:
    low = col.lower()
    return any(h in low for h in _SIGNAL_COLUMN_HINTS)


def compute_locked_intents(
    baseline_recipe: CleaningRecipe | None,
    submitted_recipe: CleaningRecipe,
) -> list[tuple[str, str | None, str]]:
    """Compute user-locked (rule_id, column, op) intents from edits vs baseline recipe."""
    if baseline_recipe is None:
        return []
    base_by_id = {r.id: r for r in baseline_recipe.rules}
    locked: list[tuple[str, str | None, str]] = []
    seen: set[tuple[str, str | None, str]] = set()
    for rule in submitted_recipe.rules:
        col = getattr(rule, "column", None)
        base_rule = base_by_id.get(rule.id)
        changed = False
        if base_rule is None:
            changed = True
        elif base_rule.enabled != rule.enabled or base_rule.op != rule.op:
            changed = True
        elif getattr(base_rule, "column", None) != col:
            changed = True
        if changed:
            item = (rule.id, col, rule.op)
            if item not in seen:
                seen.add(item)
                locked.append(item)
    return locked


def _apply_precompile_critic_patches(
    recipe: CleaningRecipe,
    *,
    initial_columns: Sequence[str],
    disable_rule_ids: Sequence[str],
    enable_rule_ids: Sequence[str],
    add_rules: Sequence[dict[str, Any]],
    strict_privacy: bool,
    column_null_rates: dict[str, float] | None,
    locked_intents: Sequence[tuple[str, str | None, str]] | None = None,
) -> tuple[CleaningRecipe, list[str], list[str]]:
    """Apply whitelisted critic patches before compilation, recording applied & rejected patches."""
    applied_patches: list[str] = []
    rejected_patches: list[str] = []
    null_rates = column_null_rates or {}
    rules = list(recipe.rules)
    rename_pairs: dict[str, str] = {}
    reverse_rename: dict[str, str] = {}
    for r in rules:
        if getattr(r, "op", None) == "rename_column":
            rename_pairs[r.column] = r.new_name
            reverse_rename[r.new_name] = r.column

    locked_ids: set[str] = set()
    locked_col_ops: set[tuple[str, str]] = set()
    locked_global_ops: set[str] = set()
    for raw_rid, raw_col, raw_op in (locked_intents or ()):
        if raw_rid:
            locked_ids.add(str(raw_rid).strip())
        op_s = str(raw_op or "").strip()
        if raw_col:
            c_norm = str(raw_col).strip()
            locked_col_ops.add((c_norm.lower(), op_s))
            if c_norm in rename_pairs:
                locked_col_ops.add((rename_pairs[c_norm].lower(), op_s))
            if c_norm in reverse_rename:
                locked_col_ops.add((reverse_rename[c_norm].lower(), op_s))
        elif op_s:
            locked_global_ops.add(op_s)

    known_columns = set(initial_columns) | {
        getattr(r, "new_name", "") for r in rules if getattr(r, "op", None) == "rename_column"
    }
    by_id = {r.id: i for i, r in enumerate(rules)}

    for raw_id in disable_rule_ids:
        rid = str(raw_id or "").strip()
        if not rid:
            continue
        idx = by_id.get(rid)
        if idx is None:
            rejected_patches.append(f"Unknown rule ID {rid!r}")
            continue
        rule = rules[idx]
        if rid in locked_ids:
            rejected_patches.append(
                f"User lock blocked disabling {rule.op} ({rid}) on {getattr(rule, 'column', None) or 'dataset'}"
            )
            continue
        if rule.op == "mask_pii":
            rejected_patches.append(
                f"Policy blocked disabling PII rule {rid!r} on {rule.column!r}"
            )
            continue
        if strict_privacy and rule.op in {"drop_empty_rows", "drop_exact_duplicates"}:
            rejected_patches.append(
                f"Strict privacy blocked disabling structural rule {rid!r}"
            )
            continue
        if not rule.enabled:
            continue
        rules[idx] = rule.model_copy(update={"enabled": False})
        applied_patches.append(
            f"Disabled {rule.op} ({rid}) on {getattr(rule, 'column', None) or 'dataset'}"
        )

    for raw_id in enable_rule_ids:
        rid = str(raw_id or "").strip()
        if not rid:
            continue
        idx = by_id.get(rid)
        if idx is None:
            rejected_patches.append(f"Unknown rule ID in enable_rule_ids: {rid!r}")
            continue
        rule = rules[idx]
        r_col = getattr(rule, "column", None)
        if rid in locked_ids or (
            r_col and (r_col.strip().lower(), rule.op) in locked_col_ops
        ) or (not r_col and rule.op in locked_global_ops):
            rejected_patches.append(
                f"User lock blocked enabling {rule.op} ({rid}) on {r_col or 'dataset'}"
            )
            continue
        if rule.op in _DISALLOWED_CRITIC_ADD_OPS:
            rejected_patches.append(f"Policy blocked enabling destructive critic op: {rule.op!r}")
            continue
        if rule.enabled:
            continue
        rules[idx] = rule.model_copy(update={"enabled": True})
        applied_patches.append(
            f"Enabled {rule.op} ({rid}) on {r_col or 'dataset'}"
        )

    dropped_cols: set[str] = set()
    rename_map: dict[str, str] = {}
    planned_types: dict[str, str] = {}
    for r in rules:
        if not r.enabled:
            continue
        if r.op == "drop_column":
            dropped_cols.add(r.column)
            if r.column in rename_map:
                dropped_cols.add(rename_map[r.column])
        elif r.op == "rename_column":
            rename_map[r.column] = r.new_name
        elif r.op == "cast_type":
            planned_types[r.column] = str(r.target_type).upper()

    existing_ids = {r.id for r in rules}
    added_rules: list[CleaningRule] = []
    for pos, raw_rule in enumerate(add_rules):
        if not isinstance(raw_rule, dict):
            rejected_patches.append(f"Malformed add_rule entry at index {pos}")
            continue
        if "sql" in raw_rule or "rawSql" in raw_rule or "raw_sql" in raw_rule:
            rejected_patches.append("Policy blocked raw SQL field in critic add_rules")
            continue
        op = raw_rule.get("op")
        if op not in WHITELISTED_CLEANING_OPS:
            rejected_patches.append(f"Non-whitelisted op in critic add_rules: {op!r}")
            continue
        if op in _DISALLOWED_CRITIC_ADD_OPS:
            rejected_patches.append(f"Policy blocked destructive critic op: {op!r}")
            continue

        col_name = str(raw_rule.get("column") or "")
        # Normalize pre-rename raw column names onto post-rename column names when inserting late rules.
        if col_name and col_name in rename_map:
            col_name = rename_map[col_name]
        if (
            col_name and (col_name.strip().lower(), str(op)) in locked_col_ops
        ) or (not col_name and str(op) in locked_global_ops):
            rejected_patches.append(
                f"User lock blocked adding {op!r} on {col_name or 'dataset'}"
            )
            continue
        if col_name and col_name not in known_columns:
            rejected_patches.append(
                f"Schema validation rejected unknown column {col_name!r} in add_rule"
            )
            continue
        if col_name and col_name in dropped_cols:
            rejected_patches.append(
                f"Schema validation rejected add_rule on dropped column {col_name!r}"
            )
            continue
        col_null = null_rates.get(col_name, 0.0)
        if col_name and col_null >= 0.999:
            rejected_patches.append(
                f"Policy blocked restoring or modifying 100%-empty column {col_name!r}"
            )
            continue

        if op == "impute_missing":
            strategy = raw_rule.get("strategy")
            fill_raw = raw_rule.get("constantValue") if "constantValue" in raw_rule else raw_rule.get("constant_value")
            fill_val = str(fill_raw or "").lower()
            is_sig = _is_signal_column(col_name)
            col_dtype = planned_types.get(col_name, "VARCHAR")
            if strategy == "constant" and col_dtype in ("BIGINT", "DOUBLE", "DATE", "TIMESTAMP"):
                if not isinstance(fill_raw, (int, float)) or isinstance(fill_raw, bool):
                    rejected_patches.append(
                        f"Type guard blocked non-numeric constant fill {fill_raw!r} on typed {col_dtype} column {col_name!r}"
                    )
                    continue
            if col_null >= 0.5 and not (is_sig and strategy == "constant" and fill_val in {"none", "unknown", "false", "0"}):
                rejected_patches.append(
                    f"No-fabrication policy blocked imputation on high-null column {col_name!r} ({col_null:.0%} null)"
                )
                continue
            if strict_privacy and not (strategy == "constant" and fill_val in {"none", "unknown", "false", "0"}):
                rejected_patches.append(
                    f"Strict privacy blocked statistical imputation ({strategy}) on {col_name!r}"
                )
                continue

        candidate_dict = dict(raw_rule)
        if col_name and "column" in candidate_dict:
            candidate_dict["column"] = col_name
        candidate_dict.pop("ruleId", None)
        candidate_dict.pop("rule_id", None)
        candidate_dict.pop("impact", None)
        if not candidate_dict.get("id"):
            candidate_dict["id"] = f"critic_{op}_{len(rules) + len(added_rules) + 1}"
        base_rid = str(candidate_dict["id"])
        if base_rid in existing_ids:
            candidate_dict["id"] = f"{base_rid}_c{len(rules) + len(added_rules) + 1}"
        candidate_dict.setdefault("enabled", True)
        candidate_dict.setdefault("category", "hygiene")
        candidate_dict.setdefault("severity", "medium")
        candidate_dict.setdefault("rationale", "Post-cleaning Gemini critic refinement.")
        try:
            validated = _RULE_ADAPTER.validate_python(candidate_dict)
        except ValidationError as exc:
            rejected_patches.append(f"Schema validation rejected add_rule {op!r}: {exc.errors()[0].get('msg', 'invalid')}")
            continue
        existing_ids.add(validated.id)
        added_rules.append(validated)
        applied_patches.append(
            f"Added {validated.op} on {getattr(validated, 'column', None) or 'dataset'}"
        )

    if added_rules:
        late_ops = {"drop_exact_duplicates", "deduplicate_by_keys", "scale_numeric", "bin_numeric", "encode_onehot"}
        insert_at = next((i for i, r in enumerate(rules) if r.op in late_ops), len(rules))
        rules = rules[:insert_at] + added_rules + rules[insert_at:]

    return recipe.model_copy(update={"rules": rules}), applied_patches, rejected_patches


def _compile_cast_expr(quoted_col: str, target_type: AllowedCastType) -> tuple[str, str]:
    if target_type not in ALLOWED_CAST_TYPES:
        raise UnsafeRecipeError(f"Disallowed cast targetType: {target_type!r}")
    as_str = normalized_text_expr(quoted_col)
    if target_type == "DOUBLE":
        expr = safe_double_expr(quoted_col)
    elif target_type == "BIGINT":
        expr = safe_bigint_expr(quoted_col)
    elif target_type == "BOOLEAN":
        expr = (
            f"CASE WHEN {quoted_col} IS NULL THEN NULL "
            f"WHEN lower({as_str}) IN ('true', 't', 'yes', 'y', '1') THEN TRUE "
            f"WHEN lower({as_str}) IN ('false', 'f', 'no', 'n', '0') THEN FALSE "
            f"ELSE TRY_CAST({as_str} AS BOOLEAN) END"
        )
    elif target_type == "DATE":
        expr = f"TRY_CAST({as_str} AS DATE)"
    elif target_type == "TIMESTAMP":
        expr = f"TRY_CAST({as_str} AS TIMESTAMP)"
    else:
        expr = f"CAST({quoted_col} AS VARCHAR)"
    return expr, expr


def _compile_date_expr(quoted_col: str, formats: list[AllowedDateFormat]) -> tuple[str, list[Any], str]:
    for fmt in formats:
        if fmt not in ALLOWED_DATE_FORMATS:
            raise UnsafeRecipeError(f"Disallowed date format: {fmt!r}")
    trimmed = normalized_text_expr(quoted_col)
    has_time = any("%H" in f for f in formats)
    out_fmt = "%Y-%m-%d %H:%M:%S" if has_time else "%Y-%m-%d"

    coalesce_parts = [f"try_strptime({trimmed}, ?)" for _ in formats]
    coalesce_parts.append(f"TRY_CAST({trimmed} AS TIMESTAMP)")
    expr = f"CASE WHEN {quoted_col} IS NULL THEN NULL ELSE strftime(COALESCE({', '.join(coalesce_parts)}), ?) END"
    params: list[Any] = [*formats, out_fmt]

    disp_parts = [f"try_strptime({trimmed}, {quote_literal(f)})" for f in formats]
    disp_parts.append(f"TRY_CAST({trimmed} AS TIMESTAMP)")
    display = f"strftime(COALESCE({', '.join(disp_parts)}), {quote_literal(out_fmt)})"
    return expr, params, display


def _compile_disguised_nulls_expr(
    quoted_col: str,
    tokens: list[DisguisedNullToken],
) -> tuple[str, list[Any], str]:
    as_str = f"CAST({quoted_col} AS VARCHAR)"
    trimmed = normalized_text_expr(quoted_col)
    lower_trimmed = f"lower({trimmed})"
    conditions: list[str] = []
    disp_conditions: list[str] = []
    params: list[Any] = []

    lower_tokens = list(dict.fromkeys(t.lower() for t in tokens if t not in ("", " ")))
    if "" in tokens:
        conditions.append(f"{as_str} = ?")
        params.append("")
        disp_conditions.append(f"{as_str} = ''")
    if " " in tokens:
        conditions.append(f"({as_str} <> '' AND {trimmed} = '')")
        disp_conditions.append(f"({as_str} <> '' AND {trimmed} = '')")
    if lower_tokens:
        placeholders = ", ".join("?" for _ in lower_tokens)
        conditions.append(f"{lower_trimmed} IN ({placeholders})")
        params.extend(lower_tokens)
        disp_lits = ", ".join(quote_literal(t) for t in lower_tokens)
        disp_conditions.append(f"{lower_trimmed} IN ({disp_lits})")

    where_null = " OR ".join(conditions)
    disp_where = " OR ".join(disp_conditions)
    sql = f"CASE WHEN {where_null} THEN NULL ELSE {quoted_col} END"
    display = f"CASE WHEN {disp_where} THEN NULL ELSE {quoted_col} END"
    return sql, params, display


def compile_recipe(
    recipe_input: CleaningRecipe | dict[str, Any],
    initial_columns: list[str],
    *,
    pii_salt: str,
    disable_rule_ids: Sequence[str] | None = None,
    enable_rule_ids: Sequence[str] | None = None,
    add_rules: Sequence[dict[str, Any]] | None = None,
    strict_privacy: bool = False,
    column_null_rates: dict[str, float] | None = None,
    locked_intents: Sequence[tuple[str, str | None, str]] | None = None,
) -> CompiledPlan:
    """Validate a CleaningRecipe and compile all enabled rules into safe parameterized steps."""
    if isinstance(recipe_input, dict):
        if "sql" in recipe_input or "rawSql" in recipe_input or "raw_sql" in recipe_input:
            raise UnsafeRecipeError("Raw SQL fields are strictly forbidden in CleaningRecipe")
        raw_rules = recipe_input.get("rules")
        if isinstance(raw_rules, list):
            for rr in raw_rules:
                if isinstance(rr, dict):
                    if "sql" in rr or "rawSql" in rr or "raw_sql" in rr:
                        raise UnsafeRecipeError("Raw SQL fields are strictly forbidden in rules")
                    op = rr.get("op")
                    if op not in WHITELISTED_CLEANING_OPS:
                        raise UnsafeRecipeError(f"Non-whitelisted cleaning op: {op!r}")

    try:
        recipe = (
            recipe_input
            if isinstance(recipe_input, CleaningRecipe)
            else CleaningRecipe.model_validate(recipe_input)
        )
    except ValidationError as exc:
        raise UnsafeRecipeError(f"Recipe failed strict schema validation: {exc}") from exc

    applied_patches: list[str] = []
    rejected_patches: list[str] = []
    if disable_rule_ids or enable_rule_ids or add_rules:
        recipe, applied_patches, rejected_patches = _apply_precompile_critic_patches(
            recipe,
            initial_columns=initial_columns,
            disable_rule_ids=disable_rule_ids or (),
            enable_rule_ids=enable_rule_ids or (),
            add_rules=add_rules or (),
            strict_privacy=strict_privacy,
            column_null_rates=column_null_rates,
            locked_intents=locked_intents,
        )

    live_cols = list(initial_columns)
    steps: list[CompiledStep] = []
    skipped: list[SkippedRule] = []

    def require_col(col: str) -> str:
        quoted = quote_ident(col)
        if col not in live_cols:
            raise UnsafeRecipeError(f"Unknown column referenced in recipe: {col!r}")
        return quoted

    def require_raw_col(col: str) -> str:
        quoted = quote_raw_ident(col)
        if col not in live_cols:
            raise UnsafeRecipeError(f"Unknown column referenced in recipe: {col!r}")
        return quoted

    for rule in recipe.rules:
        if rule.op not in WHITELISTED_CLEANING_OPS:
            raise UnsafeRecipeError(f"Non-whitelisted cleaning op: {rule.op!r}")

        if not rule.enabled:
            skipped.append(SkippedRule(rule=rule, reason="Disabled in approved recipe"))
            continue

        before_cols = tuple(live_cols)
        idx = len(steps)
        op = rule.op

        if op == "drop_empty_rows":
            steps.append(
                CompiledStep(
                    step_index=idx,
                    rule=rule,
                    kind="drop_empty_rows",
                    target_column=None,
                    display_sql="DROP ROWS WHERE ALL COLUMNS ARE NULL OR EMPTY",
                    live_columns_before=before_cols,
                    live_columns_after=before_cols,
                )
            )

        elif op == "trim_whitespace":
            qcol = require_col(rule.column)
            cleaned = normalized_text_expr(qcol)
            expr = f"CASE WHEN {qcol} IS NULL THEN NULL ELSE NULLIF({cleaned}, '') END"
            steps.append(
                CompiledStep(
                    step_index=idx,
                    rule=rule,
                    kind="select_transform",
                    target_column=rule.column,
                    select_expr_sql=expr,
                    params=[],
                    display_sql=f"SELECT NULLIF(normalize_whitespace({qcol}), '') AS {qcol}",
                    live_columns_before=before_cols,
                    live_columns_after=before_cols,
                )
            )

        elif op == "normalize_disguised_nulls":
            qcol = require_col(rule.column)
            expr, params, disp = _compile_disguised_nulls_expr(qcol, rule.tokens)
            steps.append(
                CompiledStep(
                    step_index=idx,
                    rule=rule,
                    kind="select_transform",
                    target_column=rule.column,
                    select_expr_sql=expr,
                    params=params,
                    display_sql=f"SELECT {disp} AS {qcol}",
                    live_columns_before=before_cols,
                    live_columns_after=before_cols,
                    disguised_tokens=tuple(rule.tokens),
                )
            )

        elif op == "cast_type":
            qcol = require_col(rule.column)
            expr, disp = _compile_cast_expr(qcol, rule.target_type)
            steps.append(
                CompiledStep(
                    step_index=idx,
                    rule=rule,
                    kind="select_transform",
                    target_column=rule.column,
                    select_expr_sql=expr,
                    params=[],
                    display_sql=f"SELECT {disp} AS {qcol}",
                    live_columns_before=before_cols,
                    live_columns_after=before_cols,
                )
            )

        elif op == "standardize_case":
            qcol = require_col(rule.column)
            trimmed = normalized_text_expr(qcol)
            if rule.case_mode == "lower":
                expr = f"CASE WHEN {qcol} IS NULL THEN NULL ELSE lower({trimmed}) END"
            elif rule.case_mode == "upper":
                expr = f"CASE WHEN {qcol} IS NULL THEN NULL ELSE upper({trimmed}) END"
            else:
                expr = (
                    f"CASE WHEN {qcol} IS NULL THEN NULL ELSE array_to_string("
                    f"list_transform(string_split({trimmed}, ' '), "
                    f"w -> CASE WHEN length(w) > 0 THEN concat(upper(substring(w, 1, 1)), lower(substring(w, 2))) ELSE '' END), "
                    f"' ') END"
                )
            steps.append(
                CompiledStep(
                    step_index=idx,
                    rule=rule,
                    kind="select_transform",
                    target_column=rule.column,
                    select_expr_sql=expr,
                    params=[],
                    display_sql=f"SELECT {expr} AS {qcol}",
                    live_columns_before=before_cols,
                    live_columns_after=before_cols,
                )
            )

        elif op == "cluster_categories_key_collision":
            qcol = require_col(rule.column)
            steps.append(
                CompiledStep(
                    step_index=idx,
                    rule=rule,
                    kind="cluster_categories",
                    target_column=rule.column,
                    display_sql=f"CLUSTER_KEY_COLLISION({qcol})",
                    live_columns_before=before_cols,
                    live_columns_after=before_cols,
                )
            )

        elif op == "normalize_date_format":
            qcol = require_col(rule.column)
            expr, params, disp = _compile_date_expr(qcol, rule.input_formats)
            steps.append(
                CompiledStep(
                    step_index=idx,
                    rule=rule,
                    kind="select_transform",
                    target_column=rule.column,
                    select_expr_sql=expr,
                    params=params,
                    display_sql=f"SELECT {disp} AS {qcol}",
                    live_columns_before=before_cols,
                    live_columns_after=before_cols,
                )
            )

        elif op == "impute_missing":
            qcol = require_col(rule.column)
            if rule.strategy == "drop_row":
                steps.append(
                    CompiledStep(
                        step_index=idx,
                        rule=rule,
                        kind="filter_rows",
                        target_column=rule.column,
                        where_sql=f"{qcol} IS NOT NULL",
                        params=[],
                        display_sql=f"WHERE {qcol} IS NOT NULL",
                        live_columns_before=before_cols,
                        live_columns_after=before_cols,
                    )
                )
            elif rule.strategy == "constant":
                const_val = rule.constant_value
                disp_val = quote_literal(const_val) if isinstance(const_val, str) else repr(const_val)
                expr = f"CASE WHEN {qcol} IS NULL THEN ? ELSE {qcol} END"
                steps.append(
                    CompiledStep(
                        step_index=idx,
                        rule=rule,
                        kind="select_transform",
                        target_column=rule.column,
                        select_expr_sql=expr,
                        params=[const_val],
                        display_sql=f"SELECT CASE WHEN {qcol} IS NULL THEN {disp_val} ELSE {qcol} END AS {qcol}",
                        live_columns_before=before_cols,
                        live_columns_after=before_cols,
                    )
                )
            else:
                if rule.group_by is not None:
                    require_col(rule.group_by)
                steps.append(
                    CompiledStep(
                        step_index=idx,
                        rule=rule,
                        kind="impute_dynamic",
                        target_column=rule.column,
                        impute_strategy=rule.strategy,
                        group_by=rule.group_by,
                        display_sql=f"COALESCE({qcol}, <{rule.strategy.upper()}({qcol})>)",
                        live_columns_before=before_cols,
                        live_columns_after=before_cols,
                    )
                )

        elif op == "resolve_invalid_values":
            qcol = require_col(rule.column)
            if rule.constraint not in ALLOWED_CONSTRAINTS:
                raise UnsafeRecipeError(f"Disallowed domain constraint: {rule.constraint!r}")
            steps.append(
                CompiledStep(
                    step_index=idx,
                    rule=rule,
                    kind="resolve_invalid",
                    target_column=rule.column,
                    constraint=rule.constraint,
                    action=rule.action,
                    display_sql=f"RESOLVE_INVALID({qcol}, {rule.constraint}, {rule.action})",
                    live_columns_before=before_cols,
                    live_columns_after=before_cols,
                )
            )

        elif op == "clip_outliers_iqr":
            qcol = require_col(rule.column)
            if not (1.5 <= rule.multiplier <= 5.0):
                raise UnsafeRecipeError(f"IQR multiplier out of safe range: {rule.multiplier}")
            steps.append(
                CompiledStep(
                    step_index=idx,
                    rule=rule,
                    kind="clip_outliers_iqr",
                    target_column=rule.column,
                    multiplier=float(rule.multiplier),
                    display_sql=f"CLIP_IQR({qcol}, k={rule.multiplier})",
                    live_columns_before=before_cols,
                    live_columns_after=before_cols,
                )
            )

        elif op == "filter_outlier_iqr":
            qcol = require_col(rule.column)
            if not (1.5 <= rule.multiplier <= 5.0):
                raise UnsafeRecipeError(f"IQR multiplier out of safe range: {rule.multiplier}")
            steps.append(
                CompiledStep(
                    step_index=idx,
                    rule=rule,
                    kind="filter_outlier_iqr",
                    target_column=rule.column,
                    multiplier=float(rule.multiplier),
                    display_sql=f"FILTER_IQR({qcol}, k={rule.multiplier})",
                    live_columns_before=before_cols,
                    live_columns_after=before_cols,
                )
            )

        elif op == "flag_outliers_iqr":
            qcol = require_col(rule.column)
            if not (1.5 <= rule.multiplier <= 5.0):
                raise UnsafeRecipeError(f"IQR multiplier out of safe range: {rule.multiplier}")
            steps.append(
                CompiledStep(
                    step_index=idx,
                    rule=rule,
                    kind="flag_outliers_iqr",
                    target_column=rule.column,
                    multiplier=float(rule.multiplier),
                    display_sql=f"FLAG_IQR({qcol}, k={rule.multiplier})",
                    live_columns_before=before_cols,
                    live_columns_after=before_cols,
                )
            )

        elif op == "recover_algebraic":
            qa = require_col(rule.col_a)
            qb = require_col(rule.col_b)
            qc = require_col(rule.col_c)
            if len({rule.col_a, rule.col_b, rule.col_c}) < 3:
                raise UnsafeRecipeError("recover_algebraic requires 3 distinct columns")
            sym = "*" if rule.relation == "multiply" else "+"
            steps.append(
                CompiledStep(
                    step_index=idx,
                    rule=rule,
                    kind="recover_algebraic",
                    target_column=rule.col_c,
                    alg_relation=rule.relation,
                    alg_cols=(rule.col_a, rule.col_b, rule.col_c),
                    alg_min_match_rate=float(rule.min_match_rate),
                    display_sql=f"RECOVER({qa} {sym} {qb} == {qc})",
                    live_columns_before=before_cols,
                    live_columns_after=before_cols,
                )
            )

        elif op == "recover_functional_dep":
            qx = require_col(rule.determinant)
            qy = require_col(rule.dependent)
            if rule.determinant == rule.dependent:
                raise UnsafeRecipeError("recover_functional_dep determinant and dependent must differ")
            steps.append(
                CompiledStep(
                    step_index=idx,
                    rule=rule,
                    kind="recover_functional_dep",
                    target_column=rule.dependent,
                    fd_determinant=rule.determinant,
                    fd_dependent=rule.dependent,
                    fd_bidirectional=bool(rule.bidirectional_unique),
                    fd_min_purity=float(rule.min_purity),
                    display_sql=f"RECOVER_FD({qx} -> {qy}, bidir={rule.bidirectional_unique})",
                    live_columns_before=before_cols,
                    live_columns_after=before_cols,
                )
            )

        elif op == "drop_exact_duplicates":
            for c in rule.columns:
                require_col(c)
            cols_sql = ", ".join(quote_ident(c) for c in rule.columns) if rule.columns else "*"
            disp = (
                "SELECT DISTINCT *"
                if not rule.columns
                else f"QUALIFY row_number() OVER (PARTITION BY {cols_sql}) = 1"
            )
            steps.append(
                CompiledStep(
                    step_index=idx,
                    rule=rule,
                    kind="dedup_exact",
                    target_column=None,
                    dedup_columns=tuple(rule.columns),
                    display_sql=disp,
                    live_columns_before=before_cols,
                    live_columns_after=before_cols,
                )
            )

        elif op == "deduplicate_by_keys":
            for k in rule.keys:
                require_col(k)
            if rule.order_by is not None:
                require_col(rule.order_by)
            keys_sql = ", ".join(quote_ident(k) for k in rule.keys)
            order_sql = (
                f" ORDER BY {quote_ident(rule.order_by)} {'ASC' if rule.keep == 'first' else 'DESC'} NULLS LAST"
                if rule.order_by
                else ""
            )
            steps.append(
                CompiledStep(
                    step_index=idx,
                    rule=rule,
                    kind="dedup_keys",
                    target_column=rule.keys[0],
                    dedup_columns=tuple(rule.keys),
                    order_by_column=rule.order_by,
                    keep=rule.keep,
                    display_sql=f"QUALIFY row_number() OVER (PARTITION BY {keys_sql}{order_sql}) = 1",
                    live_columns_before=before_cols,
                    live_columns_after=before_cols,
                )
            )

        elif op == "mask_pii":
            qcol = require_col(rule.column)
            mask = build_mask_sql_expr(qcol, rule.pii_type, rule.strategy, pii_salt)
            steps.append(
                CompiledStep(
                    step_index=idx,
                    rule=rule,
                    kind="select_transform",
                    target_column=rule.column,
                    select_expr_sql=mask.sql_expr,
                    params=mask.params,
                    display_sql=f"SELECT {mask.display_expr} AS {qcol}",
                    live_columns_before=before_cols,
                    live_columns_after=before_cols,
                    pii_type=rule.pii_type,
                )
            )

        elif op == "drop_column":
            qcol = require_raw_col(rule.column)
            if len(live_cols) <= 1:
                raise UnsafeRecipeError("Cannot drop the last remaining column in dataset")
            live_cols.remove(rule.column)
            steps.append(
                CompiledStep(
                    step_index=idx,
                    rule=rule,
                    kind="drop_column",
                    target_column=rule.column,
                    display_sql=f"EXCLUDE ({qcol})",
                    live_columns_before=before_cols,
                    live_columns_after=tuple(live_cols),
                )
            )

        elif op == "rename_column":
            qcol = require_raw_col(rule.column)
            qnew = quote_ident(rule.new_name)
            if rule.new_name != rule.column and rule.new_name in live_cols:
                raise UnsafeRecipeError(
                    f"Cannot rename {rule.column!r} to existing column {rule.new_name!r}"
                )
            pos = live_cols.index(rule.column)
            live_cols[pos] = rule.new_name
            steps.append(
                CompiledStep(
                    step_index=idx,
                    rule=rule,
                    kind="rename_column",
                    target_column=rule.column,
                    new_name=rule.new_name,
                    display_sql=f"{qcol} AS {qnew}",
                    live_columns_before=before_cols,
                    live_columns_after=tuple(live_cols),
                )
            )

        elif op == "scale_numeric":
            qcol = require_col(rule.column)
            derived = f"{rule.column}_scaled"
            if derived not in live_cols:
                live_cols.append(derived)
            steps.append(
                CompiledStep(
                    step_index=idx,
                    rule=rule,
                    kind="scale_numeric",
                    target_column=rule.column,
                    scale_method=rule.method,
                    display_sql=f"SCALE_{rule.method.upper()}({qcol}) AS {quote_ident(derived)}",
                    live_columns_before=before_cols,
                    live_columns_after=tuple(live_cols),
                )
            )

        elif op == "bin_numeric":
            qcol = require_col(rule.column)
            derived = f"{rule.column}_bin"
            if derived not in live_cols:
                live_cols.append(derived)
            steps.append(
                CompiledStep(
                    step_index=idx,
                    rule=rule,
                    kind="bin_numeric",
                    target_column=rule.column,
                    bin_count=int(rule.bins),
                    bin_strategy=rule.strategy,
                    display_sql=f"BIN_{rule.strategy.upper()}({qcol}, n={rule.bins}) AS {quote_ident(derived)}",
                    live_columns_before=before_cols,
                    live_columns_after=tuple(live_cols),
                )
            )

        elif op == "encode_onehot":
            qcol = require_col(rule.column)
            steps.append(
                CompiledStep(
                    step_index=idx,
                    rule=rule,
                    kind="encode_onehot",
                    target_column=rule.column,
                    max_categories=int(rule.max_categories),
                    display_sql=f"ONEHOT({qcol}, max={rule.max_categories})",
                    live_columns_before=before_cols,
                    live_columns_after=before_cols,
                )
            )

    return CompiledPlan(
        recipe=recipe,
        initial_columns=tuple(initial_columns),
        final_columns=tuple(live_cols),
        steps=steps,
        skipped=skipped,
        applied_patches=tuple(applied_patches),
        rejected_patches=tuple(rejected_patches),
    )
