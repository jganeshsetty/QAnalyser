"""Regex & column-name PII detection and parameterized DuckDB masking builders.

SECURITY INVARIANT: This module NEVER returns matched literal PII strings.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from qengine.models import PiiMaskStrategy, PiiType

# All regexes are strictly RE2-compatible (no lookahead/lookbehind/backreferences)
# so they execute identically in DuckDB `regexp_matches` and Python verification tests.
PII_PATTERNS: dict[PiiType, str] = {
    "email": r"(?i:\b[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}\b)",
    "phone": (
        r"(?:^|[^\w])(?:\+[1-9]\d{0,2}[\s.\-]?(?:\(\d{1,4}\)[\s.\-]?|\d{1,4}[\s.\-])"
        r"\d{2,4}[\s.\-]?\d{3,4}(?:[\s.\-]?\d{2,4})?"
        r"|\(?[2-9]\d{2}\)?[\s.\-]\d{3}[\s.\-]\d{4})(?:$|[^\w])"
    ),
    "ssn": r"(?:^|[^\d])\d{3}-\d{2}-\d{4}(?:$|[^\d])",
    "credit_card": (
        # Reject decimal prefixes/suffixes (e.g. GPS coordinates 40.1089100000000012).
        r"(?:^|[^\d.])(?:4\d{3}|5[1-5]\d{2}|222[1-9]|22[3-9]\d|2[3-6]\d{2}|27[01]\d|2720|6011|65\d{2})"
        r"[\s\-]?\d{4}[\s\-]?\d{4}[\s\-]?\d{4}(?:$|[^\d.])"
        r"|(?:^|[^\d.])3[47]\d{2}[\s\-]?\d{6}[\s\-]?\d{5}(?:$|[^\d.])"
    ),
    "ip_address": (
        r"(?:^|[^\d.])(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}"
        r"(?:25[0-5]|2[0-4]\d|1?\d?\d)(?:$|[^\d.])"
    ),
    "date_of_birth": r"^\s*(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{4})\s*$",
    "api_key": (
        r"(?:sk-[A-Za-z0-9_\-]{16,}"
        r"|(?:pk|sk)_(?:live|test)_[A-Za-z0-9]{16,}"
        r"|AKIA[0-9A-Z]{16}"
        r"|ghp_[A-Za-z0-9]{20,}"
        r"|xox[baprs]-[A-Za-z0-9\-]{10,}"
        r"|AIza[0-9A-Za-z\-_]{25,}"
        r"|(?i:(?:api[_-]?key|secret|access[_-]?token)[=:\s]+[A-Za-z0-9_\-]{20,}))"
    ),
}

def is_valid_luhn(digits: str) -> bool:
    """Validate payment-card Luhn checksum (13-19 ASCII digits)."""
    if not digits.isdigit() or not (13 <= len(digits) <= 19):
        return False
    total = 0
    for idx, ch in enumerate(reversed(digits)):
        d = ord(ch) - 48
        if idx % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def duckdb_luhn_sql_expr(str_expr: str) -> str:
    """Pure-SQL vectorized DuckDB Luhn checksum check (0 raw PII leaves DuckDB)."""
    d = f"regexp_replace({str_expr}, '[^0-9]', '', 'g')"
    terms: list[str] = []
    for pos in range(1, 20):
        digit = f"CAST(substring({d}, length({d}) - {pos - 1}, 1) AS INTEGER)"
        weighted = f"(CASE WHEN {digit} * 2 > 9 THEN {digit} * 2 - 9 ELSE {digit} * 2 END)" if (pos % 2 == 0) else digit
        terms.append(f"(CASE WHEN length({d}) >= {pos} THEN {weighted} ELSE 0 END)")
    return f"(length({d}) BETWEEN 13 AND 19 AND ({' + '.join(terms)}) % 10 = 0)"


# Tokenized column-name heuristics (exact token or compound phrase match avoids
# false positives like 'shipping' matching 'ip' or 'business' matching 'sin').
_COLUMN_NAME_TOKENS: dict[PiiType, frozenset[str]] = {
    "email": frozenset({"email", "mail", "emailaddress"}),
    "phone": frozenset({"phone", "mobile", "telephone", "tel", "cell", "cellphone", "phonenumber"}),
    "ssn": frozenset({"ssn", "sin", "nationalid", "taxid", "tin", "socialsecurity"}),
    "credit_card": frozenset({"card", "creditcard", "cc", "ccnum", "cardnumber", "pan", "iban"}),
    "ip_address": frozenset({"ip", "ipv4", "ipv6", "ipaddr", "ipaddress", "clientip", "remoteip"}),
    "date_of_birth": frozenset({"dob", "birth", "birthday", "birthdate", "dateofbirth"}),
    "api_key": frozenset({"apikey", "secret", "token", "accesstoken", "authkey", "clientsecret"}),
}

_COLUMN_NAME_PHRASES: dict[PiiType, tuple[str, ...]] = {
    "email": ("e_mail", "email_addr", "email_address"),
    "phone": ("phone_num", "phone_number", "mobile_num", "cell_phone"),
    "ssn": ("national_id", "social_security", "tax_id"),
    "credit_card": ("credit_card", "cc_num", "card_num", "card_number"),
    "ip_address": ("ip_addr", "ip_address", "client_ip", "remote_ip", "src_ip"),
    "date_of_birth": ("date_of_birth", "birth_date", "dob_date"),
    "api_key": ("api_key", "secret_key", "access_token", "auth_token", "private_key"),
}


def detect_column_name_pii_types(column_name: str) -> set[PiiType]:
    """Return PII types hinted by column name alone using token-safe heuristics."""
    lower = column_name.strip().lower()
    normalized_snake = re.sub(r"[^a-z0-9]+", "_", lower).strip("_")
    tokens = {t for t in normalized_snake.split("_") if t}

    hits: set[PiiType] = set()
    for pii_type, token_set in _COLUMN_NAME_TOKENS.items():
        if tokens & token_set:
            hits.add(pii_type)
            continue
        for phrase in _COLUMN_NAME_PHRASES[pii_type]:
            if phrase in normalized_snake:
                hits.add(pii_type)
                break
    return hits


_CODE_IDENTIFIER_TOKENS = frozenset({"zip", "zipcode", "postal", "postalcode", "postcode", "pincode"})


def is_sensitive_identifier_column(column_name: str) -> bool:
    """True if column name suggests non-numeric identifier/PII/postal code (avoid losing leading zeros)."""
    hints = detect_column_name_pii_types(column_name)
    if hints:
        return True
    norm = re.sub(r"[^a-z0-9]+", "_", column_name.strip().lower()).strip("_")
    tokens = set(norm.split("_"))
    return bool(tokens & _CODE_IDENTIFIER_TOKENS)


@dataclass(frozen=True)
class MaskExpression:
    """Parameterized SQL masking expression plus sanitized display text."""

    sql_expr: str
    params: list[Any]
    display_expr: str


def build_mask_sql_expr(
    quoted_col: str,
    pii_type: PiiType,
    strategy: PiiMaskStrategy,
    salt: str,
) -> MaskExpression:
    """Build a parameterized DuckDB SQL expression that masks raw PII without leaking salt."""
    as_str = f"CAST({quoted_col} AS VARCHAR)"
    trimmed = f"trim({as_str})"

    if strategy == "nullify":
        return MaskExpression(
            sql_expr="CAST(NULL AS VARCHAR)",
            params=[],
            display_expr="CAST(NULL AS VARCHAR)",
        )

    if strategy == "redact_static":
        label = f"[REDACTED_{pii_type.upper()}]"
        return MaskExpression(
            sql_expr=f"CASE WHEN {quoted_col} IS NULL THEN NULL ELSE ? END",
            params=[label],
            display_expr=f"CASE WHEN {quoted_col} IS NULL THEN NULL ELSE '{label}' END",
        )

    if strategy == "hash_sha256_salted":
        return MaskExpression(
            sql_expr=(
                f"CASE WHEN {quoted_col} IS NULL OR {trimmed} = '' THEN NULL "
                f"ELSE sha256(concat(?, ':', {trimmed})) END"
            ),
            params=[salt],
            display_expr=(
                f"CASE WHEN {quoted_col} IS NULL OR {trimmed} = '' THEN NULL "
                f"ELSE sha256(concat('<SALT_SECRET>', ':', {trimmed})) END"
            ),
        )

    # mask_partial: preserves only low-entropy non-identifying format hint
    if pii_type == "email":
        expr = (
            f"CASE WHEN {quoted_col} IS NULL THEN NULL "
            f"WHEN strpos({as_str}, '@') > 1 THEN concat('***@', lower(trim(split_part({as_str}, '@', 2)))) "
            f"ELSE '[REDACTED_EMAIL]' END"
        )
    elif pii_type == "phone":
        digits = f"regexp_replace({as_str}, '[^0-9]', '', 'g')"
        expr = (
            f"CASE WHEN {quoted_col} IS NULL THEN NULL "
            f"WHEN length({digits}) >= 4 THEN concat('***-***-', right({digits}, 4)) "
            f"ELSE '[REDACTED_PHONE]' END"
        )
    elif pii_type == "ssn":
        digits = f"regexp_replace({as_str}, '[^0-9]', '', 'g')"
        expr = (
            f"CASE WHEN {quoted_col} IS NULL THEN NULL "
            f"WHEN length({digits}) >= 4 THEN concat('***-**-', right({digits}, 4)) "
            f"ELSE '[REDACTED_SSN]' END"
        )
    elif pii_type == "credit_card":
        digits = f"regexp_replace({as_str}, '[^0-9]', '', 'g')"
        expr = (
            f"CASE WHEN {quoted_col} IS NULL THEN NULL "
            f"WHEN length({digits}) >= 4 THEN concat('****-****-****-', right({digits}, 4)) "
            f"ELSE '[REDACTED_CREDIT_CARD]' END"
        )
    elif pii_type == "ip_address":
        expr = (
            f"CASE WHEN {quoted_col} IS NULL THEN NULL "
            f"WHEN strpos({as_str}, '.') > 0 THEN concat(split_part({trimmed}, '.', 1), '.***.***.***') "
            f"ELSE '[REDACTED_IP_ADDRESS]' END"
        )
    elif pii_type == "date_of_birth":
        expr = (
            f"CASE WHEN {quoted_col} IS NULL THEN NULL "
            f"WHEN regexp_matches({trimmed}, '^[0-9]{{4}}') THEN concat(left({trimmed}, 4), '-**-**') "
            f"ELSE '[REDACTED_DATE_OF_BIRTH]' END"
        )
    else:  # api_key
        expr = (
            f"CASE WHEN {quoted_col} IS NULL THEN NULL "
            f"WHEN length({trimmed}) >= 6 THEN concat(left({trimmed}, 3), '****REDACTED****') "
            f"ELSE '[REDACTED_API_KEY]' END"
        )

    return MaskExpression(sql_expr=expr, params=[], display_expr=expr)
