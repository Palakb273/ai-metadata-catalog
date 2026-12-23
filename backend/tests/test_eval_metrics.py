import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "eval"))

import usage
from metrics import score

LABELS = [
    {"table": "t", "column": "email", "data_type_tag": "Text", "sensitivity_tags": ["PII"], "sensitivity_level": "High"},
    {"table": "t", "column": "pan", "data_type_tag": "ID", "sensitivity_tags": ["PII", "Financial"], "sensitivity_level": "High"},
    {"table": "t", "column": "status", "data_type_tag": "Categorical", "sensitivity_tags": ["Internal"], "sensitivity_level": "Low"},
    {"table": "t", "column": "salary", "data_type_tag": "Numeric", "sensitivity_tags": ["Financial"], "sensitivity_level": "High"},
]


def p(tag, level, dtype="Text", chain=("classify",)):
    return {"sensitivity_tag": tag, "sensitivity_level": level, "data_type_tag": dtype, "chain": list(chain)}


def test_score_counts_high_recall_alternatives_and_errors():
    preds = {
        ("t", "email"): p("PII", "High"),
        ("t", "pan"): p("Financial", "High", "ID"),          # alternative tag accepted
        ("t", "status"): p("Internal", "High", "Categorical"),  # over-classified
        ("t", "salary"): p("Financial", "Medium", "Numeric"),    # under-classified: the dangerous miss
    }
    r = score(LABELS, preds)
    assert r["high_recall"] == round(2 / 3, 3)
    assert r["high_precision"] == round(2 / 3, 3)
    assert r["tag_accuracy"] == 1.0
    assert (r["under_classified"], r["over_classified"]) == (1, 1)
    assert {e["column"]: e["kind"] for e in r["errors"]} == {"t.status": "over", "t.salary": "under"}


def test_missing_and_failed_predictions_count_as_failures():
    preds = {("t", "email"): p("Internal", "Medium", chain=("failed",)), ("t", "status"): p("Internal", "Low")}
    r = score(LABELS, preds)
    assert r["failed_columns"] == 3          # email failed; pan and salary missing
    assert r["columns"] == 1 and r["level_accuracy"] == 1.0  # placeholders aren't scored


def test_usage_tracking_is_scoped_to_the_block():
    usage.record("x", 10, 5, 0.1)  # outside a block: ignored
    with usage.track() as u:
        usage.record("Classifications", 100, 40, 0.5)
        usage.record("Descriptions", 80, 60, 0.7)
        usage.record_retry()
    assert (u.calls, u.input_tokens, u.output_tokens, u.retries) == (2, 180, 100, 1)
    assert u.by_step["Descriptions"]["output_tokens"] == 60


def test_ci_gate():
    from run_eval import gate
    ok = {"high_recall": 1.0, "failed_columns": 0}
    assert gate(ok, 1.0, 0) == []
    assert gate({"high_recall": 0.9, "failed_columns": 0}, 1.0, 0) == ["High recall 0.9 < 1.0"]
    assert gate({"high_recall": 1.0, "failed_columns": 2}, 1.0, 0) == ["2 failed columns > 0"]
    assert gate({"high_recall": None, "failed_columns": 0}, 1.0, None)  # nothing scored is not a pass
    assert gate({"high_recall": 0.5, "failed_columns": 9}, None, None) == []  # no thresholds, no gate
