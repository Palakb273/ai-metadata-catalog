"""
Per-request LLM usage tracking: calls, tokens and latency.

A contextvar holds the collector for the current request, so concurrent
requests (and concurrent batches inside one request) are counted correctly
without passing a tracker through every function.
"""

import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field

_current: ContextVar["Usage | None"] = ContextVar("llm_usage", default=None)


@dataclass
class Usage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    llm_seconds: float = 0.0
    retries: int = 0
    by_step: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        d = asdict(self)
        d["llm_seconds"] = round(self.llm_seconds, 2)
        return d


@contextmanager
def track():
    usage = Usage()
    token = _current.set(usage)
    try:
        yield usage
    finally:
        _current.reset(token)


def record(step: str, input_tokens: int, output_tokens: int, seconds: float) -> None:
    u = _current.get()
    if u is None:
        return
    u.calls += 1
    u.input_tokens += input_tokens
    u.output_tokens += output_tokens
    u.llm_seconds += seconds
    s = u.by_step.setdefault(step, {"calls": 0, "input_tokens": 0, "output_tokens": 0})
    s["calls"] += 1
    s["input_tokens"] += input_tokens
    s["output_tokens"] += output_tokens


def record_retry() -> None:
    u = _current.get()
    if u is not None:
        u.retries += 1
