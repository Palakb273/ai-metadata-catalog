"""Deterministic stand-ins for the LLM and the embedding model."""

import hashlib
import json
import re

import numpy as np

from pipeline import (ColumnClassification, ColumnDescription, ColumnVerdict,
                      Classifications, Descriptions, Verdicts)


def fake_embed(texts: list[str]) -> np.ndarray:
    """Hashed bag-of-words: texts sharing words get similar vectors."""
    out = np.zeros((len(texts), 128), dtype=np.float32)
    for i, t in enumerate(texts):
        for w in re.findall(r"[a-z0-9]+", t.lower()):
            out[i, int(hashlib.md5(w.encode()).hexdigest(), 16) % 128] += 1
    return out


def _names(user: str) -> list[str]:
    """Column names from the evidence JSON at the start of a prompt."""
    return re.findall(r'"column_name": "([^"]+)"', user.split("\n\n")[0])


class FakeChain:
    """
    Records every structured call.
    reject: column names the reviewer rejects once. drop: names the model "forgets".
    fail_tables: tables whose classify call raises.
    """

    def __init__(self, reject=(), drop=(), fail_tables=()):
        self.calls = []
        self.reject, self.drop, self.fail_tables = set(reject), set(drop), set(fail_tables)

    async def __call__(self, schema, system, user):
        self.calls.append((schema.__name__, user))
        names = [n for n in _names(user) if n not in self.drop]
        if schema is Classifications:
            if any(f"Table: {t}\n" in user for t in self.fail_tables):
                raise RuntimeError("provider error")
            return Classifications(items=[ColumnClassification(
                column_name=n,
                data_type_tag="Text" if "email" in n else "Numeric",
                sensitivity_tag="PII" if "email" in n else "Internal",
                sensitivity_level="High" if "email" in n else "Low",
                reasoning="pattern evidence") for n in names])
        if schema is Descriptions:
            if "reviewer rejected" in user:
                rejected = json.loads(user.split("Rewrite ONLY these columns:\n")[1])
                return Descriptions(items=[ColumnDescription(column_name=n, description="Corrected description.")
                                           for n in rejected])
            return Descriptions(items=[ColumnDescription(column_name=n, description=f"Draft {n}.") for n in names])
        if schema is Verdicts:
            return Verdicts(items=[ColumnVerdict(column_name=n, ok=n not in self.reject,
                                                 issues="too vague" if n in self.reject else "") for n in names])
        raise AssertionError(schema)
