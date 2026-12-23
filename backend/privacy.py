"""
Privacy controls for what leaves the server.

1. Masking: sample values are reduced to their *shape* before they are sent
   to the LLM provider: "Riya Sharma" -> "Aaaa Aaaaaa", "4111 1111 1111 1111"
   -> "9999 9999 9999 9999", "riya@gmail.com" -> "aaaa@gmail.com". The model
   still sees formats, lengths and email domains, which is what it needs to
   classify, but never the actual personal values.

   Exceptions, sent raw: numbers that can't identify anyone (amounts,
   counts) and low-cardinality categories (status, blood group), whose
   values carry meaning but not identity.

2. Rule overrides: when deterministic detectors are confident (most values
   are valid emails, Aadhaar numbers, Luhn-valid cards...), their verdict
   sets a floor the model's classification can't go below.
"""

import os
import re

# ── Masking ────────────────────────────────────────────────────────────────────

_EMAIL = re.compile(r"([\w.+-]+)@([\w-]+\.[\w.-]+)")
CATEGORY_MAX_DISTINCT = 20
CATEGORY_MAX_UNIQUE_RATIO = 0.5
LONG_NUMBER_DIGITS = 9  # phone numbers, IDs and accounts stored as integers


def masking_enabled() -> bool:
    return os.getenv("LLM_SAMPLE_POLICY", "masked").lower() != "raw"


def shape(value: str) -> str:
    """Replace letters with A/a and digits with 9, keeping punctuation and email domains."""
    def mask(s: str) -> str:
        return "".join("A" if c.isupper() else "a" if c.isalpha() else "9" if c.isdigit() else c for c in s)
    out, last = [], 0
    for m in _EMAIL.finditer(value):
        out.append(mask(value[last:m.start()]))
        out.append(f"{mask(m.group(1))}@{m.group(2)}")
        last = m.end()
    out.append(mask(value[last:]))
    return "".join(out)


def _is_category(profile: dict) -> bool:
    return (profile.get("distinct_count", 10**9) <= CATEGORY_MAX_DISTINCT
            and profile.get("unique_ratio", 1.0) <= CATEGORY_MAX_UNIQUE_RATIO
            and not profile.get("pattern_matches"))


def digit_counts(col: dict) -> list[int]:
    """Distinct digit counts of the real sample values (e.g. [12] for Aadhaar written as 9999 9999 9999).
    Models miscount digits in masked shapes that contain separators; a count reveals nothing personal."""
    counts = set()
    for v in col.get("sample_values", []):
        if isinstance(v, bool):
            continue
        n = sum(ch.isdigit() for ch in str(v))
        if n >= 4:
            counts.add(n)
    return sorted(counts)


def safe_samples(col: dict) -> list:
    """Sample values as they may be shown to the LLM provider."""
    samples = col.get("sample_values", [])
    if not masking_enabled():
        return samples
    profile = col.get("profile", {})
    out = []
    for v in samples:
        if isinstance(v, bool):
            out.append(v)
        elif isinstance(v, (int, float)):
            digits = len(str(abs(int(v)))) if v == v else 0  # v == v filters NaN
            out.append(shape(str(v)) if digits >= LONG_NUMBER_DIGITS else v)
        elif _is_category(profile):
            out.append(v)
        else:
            out.append(shape(str(v)))
    return out


# ── Rule overrides ─────────────────────────────────────────────────────────────

RULE_MIN_RATIO = 0.8
# pattern -> (sensitivity_tag, sensitivity_level)
RULES = {
    "email": ("PII", "High"),
    "phone": ("PII", "High"),
    "aadhaar": ("PII", "High"),
    "pan": ("PII", "High"),
    "credit_card": ("Financial", "High"),
    "ipv4": ("PII", "Medium"),
}
LEVEL_RANK = {"Low": 0, "Medium": 1, "High": 2}


def rules_enabled() -> bool:
    """SENSITIVITY_RULES=off disables the floor (used for ablation in evals)."""
    return os.getenv("SENSITIVITY_RULES", "on").lower() != "off"


def rule_verdict(profile: dict) -> tuple[str, str, str] | None:
    """(tag, level, pattern) from the most severe confident pattern, or None."""
    best = None
    for pattern, ratio in (profile.get("pattern_matches") or {}).items():
        if ratio >= RULE_MIN_RATIO and pattern in RULES:
            tag, level = RULES[pattern]
            if best is None or LEVEL_RANK[level] > LEVEL_RANK[best[1]]:
                best = (tag, level, pattern)
    return best


def apply_rules(profile: dict, meta: dict) -> dict:
    """Raise the model's classification to the rule's floor; record who decided."""
    verdict = rule_verdict(profile) if rules_enabled() else None
    meta["classified_by"] = "model"
    if verdict is None:
        return meta
    tag, level, pattern = verdict
    if LEVEL_RANK[meta["sensitivity_level"]] < LEVEL_RANK[level] or meta["sensitivity_tag"] in ("Public", "Internal"):
        meta["sensitivity_tag"], meta["sensitivity_level"] = tag, level
        meta["classified_by"] = f"rule:{pattern}"
    else:
        meta["classified_by"] = f"model+rule:{pattern}"  # model already agreed
    return meta
