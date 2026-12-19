"""Deterministic stand-ins for the LLM and the embedding model."""

import hashlib
import re

import numpy as np

from pipeline import Classification, Description, Verdict


def fake_embed(texts: list[str]) -> np.ndarray:
    """Hashed bag-of-words: texts sharing words get similar vectors."""
    out = np.zeros((len(texts), 128), dtype=np.float32)
    for i, t in enumerate(texts):
        for w in re.findall(r"[a-z0-9]+", t.lower()):
            out[i, int(hashlib.md5(w.encode()).hexdigest(), 16) % 128] += 1
    return out


class FakeChain:
    """Records every structured call; rejects the first description if told to."""

    def __init__(self, reject_first=False, fail_on=None):
        self.calls = []
        self.reject_first = reject_first
        self.fail_on = fail_on
        self._rejected = False

    async def __call__(self, schema, system, user):
        self.calls.append((schema.__name__, user))
        if self.fail_on and self.fail_on in user and schema is Classification:
            raise RuntimeError("provider error")
        if schema is Classification:
            pii = "email" in user
            return Classification(
                data_type_tag="Text" if pii else "Numeric",
                sensitivity_tag="PII" if pii else "Internal",
                sensitivity_level="High" if pii else "Low",
                reasoning="pattern evidence" if pii else "numeric values",
            )
        if schema is Description:
            fixed = "Reviewer feedback" in user
            return Description(description="Corrected description." if fixed else "Draft description.")
        if schema is Verdict:
            if self.reject_first and not self._rejected:
                self._rejected = True
                return Verdict(ok=False, issues="too vague")
            return Verdict(ok=True)
        raise AssertionError(schema)
