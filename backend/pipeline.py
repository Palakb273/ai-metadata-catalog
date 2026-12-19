"""
Metadata generation chain.

For every column:

    profile ──► classify ──► describe ──► verify ──(fails)──► describe again with feedback
   (parser)     (LLM #1)     (LLM #2)     (LLM #3)            (one repair attempt)

Each step returns a typed Pydantic object (structured output via tool
calling), and each step's output is the next step's input:
  * classify sees the profile + regex pattern evidence,
  * describe sees the classification and the table's other columns,
  * verify checks the description against the samples and profile.

Columns run concurrently, bounded by a semaphore so we don't hit the
provider's rate limit.
"""

import asyncio
import json
import logging
from typing import Awaitable, Callable, Literal, Type, TypeVar

from pydantic import BaseModel, Field

log = logging.getLogger(__name__)

MAX_CONCURRENCY = 4

# ── Step output schemas ────────────────────────────────────────────────────────

DataTypeTag = Literal["Numeric", "Categorical", "DateTime", "Boolean", "Text", "ID"]
SensitivityTag = Literal["PII", "Financial", "Health", "Internal", "Public"]
SensitivityLevel = Literal["High", "Medium", "Low"]


class Classification(BaseModel):
    data_type_tag: DataTypeTag
    sensitivity_tag: SensitivityTag
    sensitivity_level: SensitivityLevel
    reasoning: str = Field(description="One sentence citing the evidence used")


class Description(BaseModel):
    description: str = Field(description="1-2 sentence business description of the column")


class Verdict(BaseModel):
    ok: bool = Field(description="True if the description is accurate and consistent with the evidence")
    issues: str = Field(default="", description="What is wrong, if anything")


T = TypeVar("T", bound=BaseModel)
# A structured LLM call: (output schema, system prompt, user prompt) -> instance of schema
StructuredCall = Callable[[Type[T], str, str], Awaitable[T]]

# ── Prompts ────────────────────────────────────────────────────────────────────

CLASSIFY_SYSTEM = """You classify database columns for a data catalog.
Use the evidence: column name, declared/inferred type, profile statistics, regex pattern matches and samples.
Rules:
- Regex pattern matches (email, phone, aadhaar, pan, credit_card, ipv4) are strong evidence of PII or Financial data.
- Card numbers, account numbers, salaries and amounts are Financial. Diagnoses, medications, blood groups are Health.
- Personal identifiers about a person (name, email, phone, address, government ID, DOB) are PII.
- Surrogate keys (id, *_id) with high unique_ratio are data_type_tag ID and usually Internal.
- sensitivity_level High = could identify or harm a person or leak money; Medium = internal business data; Low = public."""

DESCRIBE_SYSTEM = """You write data catalog descriptions.
Write 1-2 plain sentences saying what the column represents in business terms and anything a data user must know
(format, units, sensitivity). Use the classification and the table context. Do not invent facts not supported by the evidence."""

VERIFY_SYSTEM = """You are a reviewer checking a data catalog entry.
Mark ok=false only if the description contradicts the evidence, invents facts (units, formats, meanings not supported),
is vague boilerplate, or ignores a High sensitivity classification. Otherwise ok=true."""


def _evidence(col: dict) -> str:
    return json.dumps({
        "column_name": col["column_name"],
        "table": col.get("table"),
        "inferred_type": col.get("inferred_type"),
        "profile": col.get("profile", {}),
        "sample_values": [str(v)[:80] for v in col.get("sample_values", [])][:5],
    }, indent=1)


# ── Chain ──────────────────────────────────────────────────────────────────────

async def run_column_chain(col: dict, siblings: list[str], call: StructuredCall) -> dict:
    """Run classify → describe → verify (→ repair) for one column."""
    evidence = _evidence(col)
    trace: list[str] = []

    cls = await call(Classification, CLASSIFY_SYSTEM, f"Column evidence:\n{evidence}")
    trace.append("classify")

    describe_prompt = (
        f"Column evidence:\n{evidence}\n\n"
        f"Classification: {cls.model_dump_json()}\n\n"
        f"Other columns in the same table: {', '.join(siblings[:40]) or 'none'}"
    )
    desc = await call(Description, DESCRIBE_SYSTEM, describe_prompt)
    trace.append("describe")

    verdict = await call(
        Verdict, VERIFY_SYSTEM,
        f"Evidence:\n{evidence}\n\nClassification: {cls.model_dump_json()}\n\nDescription: {desc.description}",
    )
    trace.append("verify")

    if not verdict.ok:
        desc = await call(
            Description, DESCRIBE_SYSTEM,
            f"{describe_prompt}\n\nA reviewer rejected this draft: \"{desc.description}\"\n"
            f"Reviewer feedback: {verdict.issues}\nWrite a corrected description.",
        )
        trace.append("repair")

    return {
        "description": desc.description,
        "data_type_tag": cls.data_type_tag,
        "sensitivity_tag": cls.sensitivity_tag,
        "sensitivity_level": cls.sensitivity_level,
        "classification_reasoning": cls.reasoning,
        "verified": verdict.ok,
        "chain": trace,
    }


def _fallback(col: dict, error: Exception) -> dict:
    """Used only when the chain itself errors; flagged so the UI and logs can show it."""
    log.warning("chain failed for %s: %s", col.get("column_name"), error)
    return {
        "description": f"Column '{col['column_name']}' of type {col.get('inferred_type')}. (Generation failed; needs review.)",
        "data_type_tag": "Text",
        "sensitivity_tag": "Internal",
        "sensitivity_level": "Medium",
        "classification_reasoning": "",
        "verified": False,
        "chain": ["failed"],
        "generation_error": type(error).__name__,
    }


async def generate_catalog(columns: list[dict], call: StructuredCall) -> list[dict]:
    """Run the chain for every column concurrently; output order matches input order."""
    sem = asyncio.Semaphore(MAX_CONCURRENCY)

    def siblings_of(col: dict) -> list[str]:
        return [c["column_name"] for c in columns
                if c is not col and c.get("table") == col.get("table")]

    async def one(col: dict) -> dict:
        async with sem:
            try:
                meta = await run_column_chain(col, siblings_of(col), call)
            except Exception as e:  # one bad column must not fail the whole catalog
                meta = _fallback(col, e)
        return {
            "column_name": col["column_name"],
            "table": col.get("table"),
            "inferred_type": col.get("inferred_type"),
            "sample_values": col.get("sample_values", []),
            "profile": col.get("profile", {}),
            **meta,
        }

    return await asyncio.gather(*(one(c) for c in columns))
