"""
Column profiling — the first step of the metadata chain.

Computes cheap, deterministic facts about a column (null rate, distinct
count, ranges, string lengths) and checks sample values against known
PII patterns. These facts are passed to the LLM as evidence, so the model
reasons over measurements instead of guessing from five sample values.
"""

import re
import pandas as pd

SAMPLE_LIMIT = 1000  # rows profiled per column; enough for stable stats


def _luhn_ok(digits: str) -> bool:
    """Luhn checksum — filters random 16-digit numbers out of 'card number' hits."""
    total, parity = 0, len(digits) % 2
    for i, ch in enumerate(digits):
        d = int(ch)
        if i % 2 == parity:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _is_card(value: str) -> bool:
    digits = re.sub(r"[ -]", "", value)
    return digits.isdigit() and 13 <= len(digits) <= 19 and _luhn_ok(digits)


_PHONE_CHARS = re.compile(r"^\+?[\d\s().-]+$")
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def _is_phone(value: str) -> bool:
    """10-15 actual digits (not characters), and not a date like 2025-01-14."""
    if not _PHONE_CHARS.match(value) or _ISO_DATE.match(value):
        return False
    digits = sum(c.isdigit() for c in value)
    if value.isdigit():
        # A bare digit run is usually an account/order/reference number. Only
        # accept shapes a phone actually has: 10 digits, 0 + 10, or 91 + 10.
        return digits == 10 or (digits == 11 and value[0] == "0") or (digits == 12 and value.startswith("91"))
    return 10 <= digits <= 15


# name -> predicate over a single string value
PATTERNS = {
    "email": re.compile(r"^[\w.+-]+@[\w-]+\.[\w.-]+$").match,
    "phone": _is_phone,
    "aadhaar": re.compile(r"^[2-9]\d{3}\s?\d{4}\s?\d{4}$").match,
    "pan": re.compile(r"^[A-Z]{5}\d{4}[A-Z]$").match,
    "ipv4": re.compile(r"^(\d{1,3}\.){3}\d{1,3}$").match,
    "url": re.compile(r"^https?://", re.I).match,
    "credit_card": _is_card,
}

MATCH_THRESHOLD = 0.6  # share of non-null values that must match to report a pattern


def detect_patterns(values: list[str]) -> dict[str, float]:
    """Return {pattern_name: match_ratio} for patterns that match most values."""
    values = [v.strip() for v in values if v and v.strip()]
    if not values:
        return {}
    hits = {}
    for name, test in PATTERNS.items():
        ratio = sum(1 for v in values if test(v)) / len(values)
        if ratio >= MATCH_THRESHOLD:
            hits[name] = round(ratio, 2)
    # A 12-digit Aadhaar-like number is also a valid phone-ish string; keep the specific one.
    if "aadhaar" in hits:
        hits.pop("phone", None)
    if "credit_card" in hits:
        hits.pop("phone", None)
    return hits


def profile_series(series: pd.Series) -> dict:
    """Compute a JSON-safe profile for one DataFrame column."""
    s = series.head(SAMPLE_LIMIT)
    n = len(s)
    non_null = s.dropna()
    profile = {
        "rows_profiled": n,
        "null_pct": round(100 * (1 - len(non_null) / n), 1) if n else 0.0,
        "distinct_count": int(non_null.nunique()),
        "unique_ratio": round(non_null.nunique() / len(non_null), 2) if len(non_null) else 0.0,
    }
    if pd.api.types.is_numeric_dtype(s) and not pd.api.types.is_bool_dtype(s) and len(non_null):
        profile["min"] = float(non_null.min())
        profile["max"] = float(non_null.max())
    else:
        as_str = non_null.astype(str)
        if len(as_str):
            lengths = as_str.str.len()
            profile["avg_length"] = round(float(lengths.mean()), 1)
            profile["max_length"] = int(lengths.max())
        profile["pattern_matches"] = detect_patterns(as_str.head(200).tolist())
    return profile
