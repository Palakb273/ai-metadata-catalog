"""
Human review loop.

1. Queue: a saved catalog's columns ordered by how likely they are to be
   wrong, so a data steward spends time where it matters.
2. Decisions: a steward approves a column or corrects its tags, level and
   description. The catalog is updated, the model's original answer is kept
   for audit, and the decision is stored as an example.
3. Few-shot: when a new catalog is classified, the most similar past
   decisions of the same user are added to the classify prompt. Examples
   never cross users.
"""

from datetime import datetime, timezone
from typing import Literal, Optional

import numpy as np
from pydantic import BaseModel

import rag
from pipeline import DataTypeTag, SensitivityLevel, SensitivityTag
from privacy import safe_samples

EXAMPLES_PER_BATCH = 3
# Calibrated on hand-made pairs with bge-small: same-kind columns scored 0.83-0.90,
# different kinds 0.72-0.78. At 0.6 every correction leaked into unrelated tables
# and lowered held-out High recall (eval/README.md, "Review corrections").
MIN_SIMILARITY = 0.82


class ReviewRequest(BaseModel):
    column_name: str
    action: Literal["approve", "edit"]
    data_type_tag: Optional[DataTypeTag] = None
    sensitivity_tag: Optional[SensitivityTag] = None
    sensitivity_level: Optional[SensitivityLevel] = None
    description: Optional[str] = None


# ── Queue ──────────────────────────────────────────────────────────────────────

def queue_priority(col: dict) -> tuple[int, str]:
    """(rank, reason): lower rank = review first."""
    if col.get("review", {}).get("status") in ("approved", "edited"):
        return 9, "already reviewed"
    if col.get("chain") == ["failed"]:
        return 0, "generation failed"
    if col.get("verified") is False:
        return 1, "reviewer step rejected the description"
    if col.get("escalation_reason"):
        return 2, f"model was unsure ({col['escalation_reason']})"
    if str(col.get("classified_by", "")).startswith("rule:"):
        return 3, "detector overrode the model"
    if col.get("sensitivity_level") == "High":
        return 4, "high sensitivity"
    return 5, "routine check"


def review_queue(metadata: list[dict]) -> list[dict]:
    items = []
    for col in metadata:
        rank, reason = queue_priority(col)
        items.append({"column_name": col["column_name"], "priority": rank, "reason": reason,
                      "sensitivity_tag": col.get("sensitivity_tag"),
                      "sensitivity_level": col.get("sensitivity_level"),
                      "description": col.get("description")})
    return sorted(items, key=lambda i: i["priority"])


# ── Decisions ──────────────────────────────────────────────────────────────────

FIELDS = ("data_type_tag", "sensitivity_tag", "sensitivity_level", "description")


def apply_review(col: dict, req: ReviewRequest) -> dict:
    """Return the column with the steward's decision applied and the model's answer kept."""
    original = col.get("review", {}).get("original") or {f: col.get(f) for f in FIELDS}
    updated = dict(col)
    changed = []
    if req.action == "edit":
        for f in FIELDS:
            value = getattr(req, f)
            if value is not None and value != col.get(f):
                updated[f] = value
                changed.append(f)
    updated["review"] = {
        "status": "edited" if changed else "approved",
        "changed": changed,
        "reviewed_at": datetime.now(timezone.utc).isoformat(),
        "original": original,
    }
    return updated


def example_text(col: dict) -> str:
    """What makes two columns 'the same kind': name, table, type and masked sample shapes."""
    samples = ", ".join(str(s) for s in safe_samples(col)[:3])
    return f"{col.get('table') or ''} {col['column_name']} ({col.get('inferred_type')}): {samples}"


def make_example(user_id: str, col: dict) -> dict:
    return {
        "user_id": user_id,
        "text": example_text(col),
        "column_name": col["column_name"],
        "decision": {f: col.get(f) for f in ("data_type_tag", "sensitivity_tag", "sensitivity_level")},
        "created_at": datetime.now(timezone.utc).isoformat(),
    }


# ── Few-shot retrieval ─────────────────────────────────────────────────────────

def similar_examples(examples: list[dict], cols: list[dict], embed=None,
                     k: int = EXAMPLES_PER_BATCH) -> list[dict]:
    """The k past decisions most similar to any column in this batch."""
    if not examples or not cols:
        return []
    embed = embed or rag.default_embedder
    ex_vecs = rag._normalise(embed([e["text"] for e in examples]))
    col_vecs = rag._normalise(embed([example_text(c) for c in cols]))
    best = (col_vecs @ ex_vecs.T).max(axis=0)  # each example's best match in the batch
    order = [i for i in np.argsort(-best) if best[i] >= MIN_SIMILARITY][:k]
    return [{"column": examples[i]["column_name"], **examples[i]["decision"],
             "similarity": round(float(best[i]), 2)} for i in order]


def few_shot_block(examples: list[dict]) -> str:
    if not examples:
        return ""
    lines = "\n".join(f"- {e['column']}: {e['sensitivity_tag']} / {e['sensitivity_level']} ({e['data_type_tag']})"
                      for e in examples)
    return ("\n\nDecisions this team's data stewards made on similar columns before. "
            f"Follow them when a column is genuinely the same kind:\n{lines}")
