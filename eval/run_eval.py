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


def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("--name", default="baseline")
    p.add_argument("--model", default=None, help="Groq model id (default: the app's default)")
    p.add_argument("--rules", choices=["on", "off"], default="on")
    p.add_argument("--samples", choices=["masked", "raw"], default="masked")
    p.add_argument("--tables", nargs="*", help="only these tables")
    p.add_argument("--set", choices=["golden", "holdout"], default="golden",
                   help="holdout = tables never used to tune prompts")
    return p.parse_args()


async def main():
    args = parse_args()
    # Configure before importing the app, which reads these at import/call time.
    os.environ["SENSITIVITY_RULES"] = args.rules
    os.environ["LLM_SAMPLE_POLICY"] = args.samples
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

    predictions, started = {}, time.perf_counter()
    with usage.track() as u:
        for table in tables:
            parsed = parse_csv((data / f"{table}.csv").read_bytes(), f"{table}.csv")
            t0 = time.perf_counter()
            meta = await agent.generate_column_metadata(parsed["columns"])
            if any("per day" in (m.get("generation_error") or "") for m in meta):
                sys.exit("Daily provider quota exhausted; nothing saved. Re-run after the quota resets.")
            for m in meta:
                predictions[(table, m["column_name"])] = m
            print(f"  {table:16} {len(meta):3} columns  {time.perf_counter() - t0:5.1f}s", flush=True)

    result = score(labels, predictions)
    result["config"] = {"name": args.name, "model": agent.MODEL, "rules": args.rules, "samples": args.samples,
                        "set": args.set, "tables": tables}
    result["usage"] = u.as_dict()
    keep = ("data_type_tag", "sensitivity_tag", "sensitivity_level", "classified_by", "chain", "verified")
    result["predictions"] = [{"table": t, "column": c, **{k: m.get(k) for k in keep}}
                             for (t, c), m in predictions.items()]
    result["wall_seconds"] = round(time.perf_counter() - started, 1)

    out = EVAL / "results" / f"{args.name}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(result, indent=1), encoding="utf-8")

    print(f"\n{args.name}: model={agent.MODEL} rules={args.rules} samples={args.samples}")
    for k in ["high_recall", "high_precision", "tag_accuracy", "level_accuracy", "type_accuracy",
              "under_classified", "over_classified", "failed_columns"]:
        print(f"  {k:17} {result[k]}")
    print(f"  tokens            {u.input_tokens} in / {u.output_tokens} out, {u.calls} calls, {u.retries} retries")
    print(f"  wall time         {result['wall_seconds']}s")
    print("  per tag           " + ", ".join(f"{t} F1={v['f1']}" for t, v in result["per_tag"].items()))
    for e in result["errors"]:
        print(f"  miss [{e['kind']:5}] {e['column']:32} expected {e['expected']:22} got {e['predicted']}")
    print(f"\nSaved {out}")


if __name__ == "__main__":
    asyncio.run(main())
