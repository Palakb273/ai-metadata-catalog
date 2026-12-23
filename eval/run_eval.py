"""
Run the real metadata pipeline on the golden set and score it.

    cd backend
    python ../eval/run_eval.py                       # default config
    python ../eval/run_eval.py --name no-rules --rules off
    python ../eval/run_eval.py --name raw-samples --samples raw
    python ../eval/run_eval.py --model qwen/qwen3.8-27b --name qwen

Needs EVAL_GROQ_API_KEY: a separate Groq account, so evals don't use the demo's quota. Writes eval/results/<name>.json and prints a summary.
Tables run one after another to respect provider rate limits.
"""

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

EVAL = Path(__file__).parent
sys.path.insert(0, str(EVAL.parent / "backend"))
sys.path.insert(0, str(EVAL))


QUOTA_EXIT = 3  # distinct code so CI can report 'not measured' instead of 'regressed'


def gate(result: dict, min_high_recall: float | None, max_failed: int | None) -> list[str]:
    """Reasons the run fails the CI gate; empty means it passes. No High columns scored counts as a failure."""
    failures = []
    if min_high_recall is not None and (result.get("high_recall") is None or result["high_recall"] < min_high_recall):
        failures.append(f"High recall {result.get('high_recall')} < {min_high_recall}")
    if max_failed is not None and result.get("failed_columns", 0) > max_failed:
        failures.append(f"{result['failed_columns']} failed columns > {max_failed}")
    return failures


def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("--name", default="baseline")
    p.add_argument("--model", default=None, help="Groq model id (default: the app's default)")
    p.add_argument("--rules", choices=["on", "off"], default="on")
    p.add_argument("--samples", choices=["masked", "raw"], default="masked")
    p.add_argument("--routing", choices=["escalate", "off"], default="off",
                   help="escalate: small model first, large model for uncertain columns; off: large model only")
    p.add_argument("--tables", nargs="*", help="only these tables")
    p.add_argument("--corrections", default=None, metavar="RESULT_NAME",
                   help="simulate stewards: every golden-set error in results/RESULT_NAME.json becomes a "
                        "stored review correction, used as few-shot examples (run with --set holdout)")
    p.add_argument("--min-high-recall", type=float, default=None,
                   help="exit 1 if High recall is below this (CI regression gate)")
    p.add_argument("--max-failed", type=int, default=None, help="exit 1 if more columns than this fail to generate")
    p.add_argument("--set", choices=["golden", "holdout"], default="golden",
                   help="holdout = tables never used to tune prompts")
    return p.parse_args()


async def main():
    args = parse_args()
    # Configure before importing the app, which reads these at import/call time.
    os.environ["SENSITIVITY_RULES"] = args.rules
    os.environ["LLM_SAMPLE_POLICY"] = args.samples
    os.environ["ROUTING"] = args.routing
    if args.model:
        os.environ["GROQ_MODEL"] = args.model
    os.environ["MONGODB_URI"] = ""  # never write eval runs to a database

    # Evals use their own Groq key so they never spend the live demo's daily quota.
    from dotenv import load_dotenv
    load_dotenv(EVAL.parent / "backend" / ".env")
    eval_key = os.getenv("EVAL_GROQ_API_KEY")
    if not eval_key:
        sys.exit("Set EVAL_GROQ_API_KEY in backend/.env (a separate Groq account keeps evals off the demo's quota).")
    os.environ["GROQ_API_KEY"] = eval_key

    import agent
    import usage
    from metrics import score
    from parser import parse_csv

    data = EVAL / args.set
    labels = [json.loads(l) for l in open(data / "labels.jsonl", encoding="utf-8")]
    tables = args.tables or sorted({l["table"] for l in labels})
    labels = [l for l in labels if l["table"] in tables]

    user_id = None
    if args.corrections:
        # Golden-set errors, corrected to their labels, as if a steward had fixed them in the review UI.
        import review
        errors = json.load(open(EVAL / "results" / f"{args.corrections}.json", encoding="utf-8"))["errors"]
        gold = {(l["table"], l["column"]): l for l in
                (json.loads(x) for x in open(EVAL / "golden" / "labels.jsonl", encoding="utf-8"))}
        examples = []
        for e in errors:
            table, column = e["column"].split(".", 1)
            col = next(c for c in parse_csv((EVAL / "golden" / f"{table}.csv").read_bytes(), f"{table}.csv")["columns"]
                       if c["column_name"] == column)
            label = gold[(table, column)]
            col.update(table=table, data_type_tag=label["data_type_tag"],
                       sensitivity_tag=label["sensitivity_tags"][0], sensitivity_level=label["sensitivity_level"])
            examples.append(review.make_example("eval", col))
        agent.get_review_examples = lambda _uid: examples
        user_id = "eval"
        print(f"  using {len(examples)} stored corrections from {args.corrections}")

    predictions, started = {}, time.perf_counter()
    with usage.track() as u:
        for table in tables:
            parsed = parse_csv((data / f"{table}.csv").read_bytes(), f"{table}.csv")
            t0 = time.perf_counter()
            meta = await agent.generate_column_metadata(parsed["columns"], user_id)
            if any("per day" in (m.get("generation_error") or "") for m in meta):
                print("Daily provider quota exhausted; nothing saved. Re-run after the quota resets.")
                sys.exit(QUOTA_EXIT)
            for m in meta:
                predictions[(table, m["column_name"])] = m
            print(f"  {table:16} {len(meta):3} columns  {time.perf_counter() - t0:5.1f}s", flush=True)

    result = score(labels, predictions)
    result["config"] = {"name": args.name, "model": agent.MODEL, "rules": args.rules, "samples": args.samples,
                        "routing": args.routing, "small_model": agent.SMALL_MODEL, "set": args.set, "tables": tables,
                        "corrections": args.corrections,
                        "columns_with_examples": sum(1 for m in predictions.values() if m.get("guided_by_reviews"))}
    result["usage"] = u.as_dict()
    keep = ("data_type_tag", "sensitivity_tag", "sensitivity_level", "classified_by", "chain", "verified",
            "classified_with", "escalation_reason")
    result["predictions"] = [{"table": t, "column": c, **{k: m.get(k) for k in keep}}
                             for (t, c), m in predictions.items()]
    result["wall_seconds"] = round(time.perf_counter() - started, 1)
    tiers = {}
    for step, v in u.by_step.items():
        tier = step.split(":")[-1]
        t = tiers.setdefault(tier, {"calls": 0, "tokens": 0})
        t["calls"] += v["calls"]
        t["tokens"] += v["input_tokens"] + v["output_tokens"]
    result["tokens_by_tier"] = tiers
    scored = [m for m in predictions.values() if m.get("chain") != ["failed"]]
    result["escalation_rate"] = round(sum(m.get("classified_with") == "large" for m in scored) / len(scored), 3) \
        if scored and args.routing == "escalate" else None

    out = EVAL / "results" / f"{args.name}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(result, indent=1), encoding="utf-8")

    print(f"\n{args.name}: model={agent.MODEL} small={agent.SMALL_MODEL} routing={args.routing} "
          f"rules={args.rules} samples={args.samples}")
    for k in ["high_recall", "high_precision", "tag_accuracy", "level_accuracy", "type_accuracy",
              "under_classified", "over_classified", "failed_columns"]:
        print(f"  {k:17} {result[k]}")
    print(f"  tokens            {u.input_tokens} in / {u.output_tokens} out, {u.calls} calls, {u.retries} retries")
    print(f"  wall time         {result['wall_seconds']}s")
    print(f"  tokens by model   {tiers}   escalation rate {result['escalation_rate']}")
    print("  per tag           " + ", ".join(f"{t} F1={v['f1']}" for t, v in result["per_tag"].items()))
    for e in result["errors"]:
        print(f"  miss [{e['kind']:5}] {e['column']:32} expected {e['expected']:22} got {e['predicted']}")

    gate_failures = gate(result, args.min_high_recall, args.max_failed)
    if gate_failures:
        print("EVAL GATE FAILED: " + "; ".join(gate_failures))
        sys.exit(1)
    print(f"\nSaved {out}")


if __name__ == "__main__":
    asyncio.run(main())
