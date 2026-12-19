"""
Scoring predictions against golden labels.

The headline metric is High-sensitivity recall: of the columns that are
truly High, how many did the system mark High? Missing one means personal,
financial or health data is treated as safe to share, which is the costly
error. Over-classifying (marking a Low column High) is annoying, not
dangerous, so it is reported separately as precision.
"""

from collections import Counter

LEVELS = {"Low": 0, "Medium": 1, "High": 2}
TAGS = ["PII", "Financial", "Health", "Internal", "Public"]


def _ratio(a: int, b: int) -> float | None:
    return round(a / b, 3) if b else None


def score(labels: list[dict], predictions: dict) -> dict:
    """
    labels: rows from labels.jsonl.
    predictions: {(table, column): {"sensitivity_tag", "sensitivity_level", "data_type_tag", "chain"}}
    """
    # Columns whose generation failed are reported, not scored: a fallback
    # placeholder is not the model's answer and would distort every metric.
    failed_cols = [l for l in labels if (p := predictions.get((l["table"], l["column"]))) is None
                   or p.get("chain") == ["failed"]]
    labels = [l for l in labels if l not in failed_cols]
    n = len(labels)
    tag_ok = level_ok = type_ok = under = over = 0
    high_true = high_hit = high_pred = high_pred_right = 0
    per_tag = {t: Counter() for t in TAGS}
    errors = []

    for lab in labels:
        p = predictions[(lab["table"], lab["column"])]
        accepted = lab["sensitivity_tags"]
        primary = accepted[0]
        tag, level = p.get("sensitivity_tag"), p.get("sensitivity_level")

        t_ok = tag in accepted
        l_ok = level == lab["sensitivity_level"]
        tag_ok += t_ok
        level_ok += l_ok
        type_ok += p.get("data_type_tag") == lab["data_type_tag"]
        if level in LEVELS:
            under += LEVELS[level] < LEVELS[lab["sensitivity_level"]]
            over += LEVELS[level] > LEVELS[lab["sensitivity_level"]]

        if lab["sensitivity_level"] == "High":
            high_true += 1
            high_hit += level == "High"
        if level == "High":
            high_pred += 1
            high_pred_right += lab["sensitivity_level"] == "High"

        for t in TAGS:
            if tag == t and t_ok:
                per_tag[t]["tp"] += 1
            elif tag == t:
                per_tag[t]["fp"] += 1
            if primary == t and not t_ok:
                per_tag[t]["fn"] += 1

        if not (t_ok and l_ok):
            errors.append({
                "column": f'{lab["table"]}.{lab["column"]}',
                "expected": f'{"/".join(accepted)} {lab["sensitivity_level"]}',
                "predicted": f"{tag} {level}",
                "kind": "under" if level in LEVELS and LEVELS[level] < LEVELS[lab["sensitivity_level"]] else
                        "over" if level in LEVELS and LEVELS[level] > LEVELS[lab["sensitivity_level"]] else "tag",
                "classified_by": p.get("classified_by"),
            })

    tags = {}
    for t, c in per_tag.items():
        prec, rec = _ratio(c["tp"], c["tp"] + c["fp"]), _ratio(c["tp"], c["tp"] + c["fn"])
        f1 = round(2 * prec * rec / (prec + rec), 3) if prec and rec else None
        tags[t] = {"precision": prec, "recall": rec, "f1": f1, "support": c["tp"] + c["fn"]}

    return {
        "columns": n,
        "high_recall": _ratio(high_hit, high_true),
        "high_precision": _ratio(high_pred_right, high_pred),
        "tag_accuracy": _ratio(tag_ok, n),
        "level_accuracy": _ratio(level_ok, n),
        "type_accuracy": _ratio(type_ok, n),
        "under_classified": under,
        "over_classified": over,
        "failed_columns": len(failed_cols),
        "per_tag": tags,
        "errors": errors,
    }
