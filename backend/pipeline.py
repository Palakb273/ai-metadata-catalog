"""
Metadata generation chain.

Columns are processed in batches (one table, up to BATCH_SIZE columns).
Each step handles the whole batch in one LLM call, and each step's output
is the next step's input:

    profile ──► classify ──► describe ──► verify ──(rejected)──► repair
   (parser)    (LLM call 1) (LLM call 2) (LLM call 3)           (call 4, only rejected columns)

  * classify sees each column's profile + regex pattern evidence,
  * describe sees the classifications and the whole table,
  * verify checks every description against the evidence,
  * repair rewrites only the descriptions the reviewer rejected.

Why batches: a per-column chain costs 3-4 calls per column. On a provider
limit of ~10 requests/minute that is minutes per table; batching makes it
~4 calls per table regardless of width, and gives the model the whole
table as context.

Every step returns a typed Pydantic object (structured output via tool
calling). Columns the model skips in a batch get a flagged fallback.
"""

import asyncio
import json
import logging
import os
from typing import Awaitable, Callable, Literal, Type, TypeVar

from pydantic import BaseModel, Field

from privacy import LEVEL_RANK, apply_rules, digit_counts, rule_verdict, safe_samples

log = logging.getLogger(__name__)

BATCH_SIZE = 15
MAX_CONCURRENT_BATCHES = 2

# ── Step output schemas ────────────────────────────────────────────────────────

DataTypeTag = Literal["Numeric", "Categorical", "DateTime", "Boolean", "Text", "ID"]
SensitivityTag = Literal["PII", "Financial", "Health", "Internal", "Public"]
SensitivityLevel = Literal["High", "Medium", "Low"]


class ColumnClassification(BaseModel):
    column_name: str
    data_type_tag: DataTypeTag
    sensitivity_tag: SensitivityTag
    sensitivity_level: SensitivityLevel
    reasoning: str = Field(description="One sentence citing the evidence used")
    confidence: Literal["high", "medium", "low"] = Field(
        default="high", description="How sure you are of the sensitivity tag and level")


class Classifications(BaseModel):
    items: list[ColumnClassification]


class ColumnDescription(BaseModel):
    column_name: str
    description: str = Field(description="1-2 sentence business description of the column")


class Descriptions(BaseModel):
    items: list[ColumnDescription]


class ColumnVerdict(BaseModel):
    column_name: str
    ok: bool = Field(description="True if the description is accurate and consistent with the evidence")
    issues: str = Field(default="", description="What is wrong, if anything")


class Verdicts(BaseModel):
    items: list[ColumnVerdict]


T = TypeVar("T", bound=BaseModel)
# A structured LLM call: (output schema, system prompt, user prompt, tier=) -> instance of schema.
# tier is "large" or "small"; the caller maps it to a concrete model.
StructuredCall = Callable[..., Awaitable[T]]


def routing_mode() -> str:
    """off: large model for every step. escalate: small model first, large model for uncertain columns."""
    # Default off until the eval shows routing keeps High recall; see eval/README.md.
    return os.getenv("ROUTING", "off").lower()


def needs_escalation(c: "ColumnClassification", col: dict) -> str | None:
    """Why a small-model classification should be re-checked by the large model, or None."""
    if c.confidence != "high":
        return f"{c.confidence} confidence"
    verdict = rule_verdict(col.get("profile", {}))
    if verdict and LEVEL_RANK[c.sensitivity_level] < LEVEL_RANK[verdict[1]]:
        return f"below {verdict[2]} detector"
    return None

# ── Prompts ────────────────────────────────────────────────────────────────────

CLASSIFY_SYSTEM = """You classify database columns for a data catalog. Return one item per input column, same column_name.
Sample values are masked to their shape (A/a = letters, 9 = digits; email domains kept; spaces and dashes are
separators, not digits; digits_per_value, when present, is the real digit count) to protect personal data.
Use the evidence: column name, declared/inferred type, profile statistics, regex pattern matches and samples.

Sensitivity tag:
- PII: identifies a person or is a personal attribute: name, email, phone, government ID (Aadhaar, PAN, passport),
  date of birth, address, pincode/postcode, city of residence, gender, IP address.
- Financial: money and payment instruments: card, bank account, IFSC, UPI ID, salary, transaction amounts.
- Health: medical facts about a person: diagnosis, medication, blood group, allergies, test results.
- Internal: business data not about a specific person: surrogate keys, status codes, business timestamps, SKUs, flags.
- Public: facts published anyway: product names, public categories, list prices, country names.
Regex pattern matches (email, phone, aadhaar, pan, credit_card, ipv4) are strong evidence of PII or Financial data.

Sensitivity level:
- High: alone can identify a person, move money, or reveal health status. All Health data about a person is High.
  Direct identifiers, government IDs, card and bank account numbers, salaries are High.
- Medium: sensitive mainly in combination (pincode, city, gender, IP address), or confidential business data
  (transaction amounts, costs, free-text notes that may mention people, bank branch codes).
- Low: harmless alone: surrogate keys and IDs, status flags, categories, business event timestamps, public values.
Do not raise a level "to be safe": Internal keys, statuses and timestamps are Low.

Confidence: "high" only when the name and evidence clearly fit one tag and level. Use "medium" or "low" when the name
is vague (ref_no, code, value, notes), the samples could be personal or not, or two levels are plausible."""

DESCRIBE_SYSTEM = """You write data catalog descriptions. Return one item per column, same column_name.
Sample values are masked to their shape (A/a = letters, 9 = digits; spaces and dashes are separators).
Use digits_per_value for lengths ("12-digit"). Never quote samples as real examples.
For each, write 1-2 plain sentences saying what the column represents in business terms and anything a data user
must know (format, units, sensitivity). Use the classifications and the rest of the table as context.
Do not invent facts not supported by the evidence."""

VERIFY_SYSTEM = """You review data catalog entries. Return one verdict per column, same column_name.
Mark ok=false only if the description contradicts the evidence, invents facts (units, formats, meanings not supported),
is vague boilerplate, or ignores a High sensitivity classification. Otherwise ok=true."""


def _evidence(cols: list[dict]) -> str:
    items = []
    for c in cols:
        item = {
            "column_name": c["column_name"],
            "inferred_type": c.get("inferred_type"),
            "profile": c.get("profile", {}),
            "sample_values": [str(v)[:80] for v in safe_samples(c)][:5],  # masked: no raw PII to the provider
        }
        if digits := digit_counts(c):
            item["digits_per_value"] = digits
        items.append(item)
    return json.dumps(items, indent=1)


def _by_name(items: list[BaseModel]) -> dict:
    return {i.column_name: i for i in items}


# ── Chain over one batch ───────────────────────────────────────────────────────

async def run_batch_chain(cols: list[dict], call: StructuredCall, few_shot: str = "") -> list[dict]:
    """
    Run classify → describe → verify (→ repair) for one batch of columns from the same table.
    few_shot: past reviewer decisions on similar columns, appended to the classify prompt.
    """
    table = cols[0].get("table") or "dataset"
    evidence = _evidence(cols)
    names = [c["column_name"] for c in cols]

    routed = routing_mode() == "escalate"
    cls = _by_name((await call(Classifications, CLASSIFY_SYSTEM, f"Table: {table}\nColumns:\n{evidence}{few_shot}",
                               tier="small" if routed else "large")).items)
    classified_with = {n: "small" if routed else "large" for n in cls}
    escalated = {}

    if routed:
        by_name = {c["column_name"]: c for c in cols}
        escalated = {n: why for n in names if n in cls and (why := needs_escalation(cls[n], by_name[n]))}
        escalated.update({n: "omitted by small model" for n in names if n not in cls})
        if escalated:
            subset = [by_name[n] for n in names if n in escalated]
            second = _by_name((await call(
                Classifications, CLASSIFY_SYSTEM,
                f"Table: {table}\nColumns:\n{_evidence(subset)}\n\nOther columns in the table: {', '.join(names)}"
                f"{few_shot}",
                tier="large")).items)
            for n in escalated:
                if n in second:
                    cls[n], classified_with[n] = second[n], "large"

    cls_json = json.dumps([cls[n].model_dump() for n in names if n in cls])
    describe_prompt = f"Table: {table}\nColumns:\n{evidence}\n\nClassifications:\n{cls_json}"
    desc = _by_name((await call(Descriptions, DESCRIBE_SYSTEM, describe_prompt, tier="small" if routed else "large")).items)

    drafts = json.dumps({n: desc[n].description for n in names if n in desc})
    verdicts = _by_name((await call(
        Verdicts, VERIFY_SYSTEM,
        f"Evidence:\n{evidence}\n\nClassifications:\n{cls_json}\n\nDescriptions:\n{drafts}",
        tier="small" if routed else "large",
    )).items)

    rejected = [n for n in names if n in verdicts and not verdicts[n].ok and n in desc]
    if rejected:
        feedback = json.dumps({n: {"draft": desc[n].description, "issues": verdicts[n].issues} for n in rejected})
        fixed = _by_name((await call(
            Descriptions, DESCRIBE_SYSTEM,
            f"{describe_prompt}\n\nA reviewer rejected these drafts. Rewrite ONLY these columns:\n{feedback}",
            tier="small" if routed else "large",
        )).items)
        desc.update({n: fixed[n] for n in rejected if n in fixed})

    results = []
    for c in cols:
        n = c["column_name"]
        if n not in cls or n not in desc:
            results.append(_fallback(c, "model omitted this column"))
            continue
        v = verdicts.get(n)
        chain = ["classify", "describe", "verify"] + (["repair"] if n in rejected else [])
        results.append(apply_rules(c.get("profile", {}), {
            "description": desc[n].description,
            "data_type_tag": cls[n].data_type_tag,
            "sensitivity_tag": cls[n].sensitivity_tag,
            "sensitivity_level": cls[n].sensitivity_level,
            "classification_reasoning": cls[n].reasoning,
            "verified": bool(v and v.ok),
            "chain": chain,
            "classified_with": classified_with.get(n, "large"),
            "guided_by_reviews": few_shot.count("\n- "),  # past steward decisions in the classify prompt
            "escalation_reason": escalated.get(n),
        }))
    return results


def _fallback(col: dict, reason: str) -> dict:
    """Used when generation fails for a column; flagged so the UI and logs can show it."""
    log.warning("chain failed for %s: %s", col.get("column_name"), reason)
    return {
        "description": f"Column '{col['column_name']}' of type {col.get('inferred_type')}. (Generation failed; needs review.)",
        "data_type_tag": "Text",
        "sensitivity_tag": "Internal",
        "sensitivity_level": "Medium",
        "classification_reasoning": "",
        "verified": False,
        "chain": ["failed"],
        "generation_error": reason[:200],
    }


def make_batches(columns: list[dict], size: int = BATCH_SIZE) -> list[list[dict]]:
    """Group columns by table, then chunk each table."""
    tables: dict = {}
    for c in columns:
        tables.setdefault(c.get("table"), []).append(c)
    return [cols[i:i + size] for cols in tables.values() for i in range(0, len(cols), size)]


async def generate_catalog(columns: list[dict], call: StructuredCall,
                           few_shot_for: Callable[[list[dict]], str] | None = None) -> list[dict]:
    """
    Run the chain over all batches; output order matches input order.
    few_shot_for(batch) returns past-decision context for that batch (optional).
    """
    sem = asyncio.Semaphore(MAX_CONCURRENT_BATCHES)

    async def attempt(batch: list[dict]) -> list[dict]:
        try:
            return await run_batch_chain(batch, call, few_shot_for(batch) if few_shot_for else "")
        except Exception as e:  # one failed batch must not fail the whole catalog
            reason = f"{type(e).__name__}: {e}"
            # Malformed output on a big batch often succeeds on a smaller one, so
            # bisect down to single columns. A daily quota error can't be fixed by
            # retrying, so don't spend more requests on it.
            if len(batch) > 1 and "per day" not in reason:
                log.info("batch of %d failed (%s); splitting", len(batch), type(e).__name__)
                mid = len(batch) // 2
                return await attempt(batch[:mid]) + await attempt(batch[mid:])
            return [_fallback(c, reason) for c in batch]

    async def one(batch: list[dict]) -> list[dict]:
        async with sem:
            return await attempt(batch)

    meta_by_id = {}
    batches = make_batches(columns)
    for batch, metas in zip(batches, await asyncio.gather(*(one(b) for b in batches))):
        for col, meta in zip(batch, metas):
            meta_by_id[id(col)] = meta

    return [{
        "column_name": c["column_name"],
        "table": c.get("table"),
        "inferred_type": c.get("inferred_type"),
        "sample_values": c.get("sample_values", []),
        "profile": c.get("profile", {}),
        **meta_by_id[id(c)],
    } for c in columns]
